"""Apply only explicitly reviewed core-table edits against an exact draft.

The reviewer owns the authorization; this module does not infer a location or
an operation from prose. A merged draft is only a new candidate. Callers must
send the complete candidate through the existing independent core review.
"""
from __future__ import annotations

from copy import deepcopy

import validation as v


TABLE_COLUMNS = {"events": v.EVENT_FIELDS, "characters": v.CHARACTER_FIELDS}
TARGET_KEYS = ("op", "table", "rowId", "column")
NOTE_OPS = ("append_note", "set_note", "delete_note")
ROW_OPS = ("add_row", "delete_row")


class CorePatchError(v.InvalidOutput):
    pass


def review_target_schema() -> dict:
    """Exact address vocabulary to add to a core review issue's targets."""
    variants = []
    for table, columns in TABLE_COLUMNS.items():
        variants.append(v.obj({"op": {"const": "set_cell"}, "table": {"const": table},
                               "rowId": v.INTEGER, "column": {**v.TEXT, "enum": list(columns)}}))
        variants.append(v.obj({"op": {**v.TEXT, "enum": list(ROW_OPS)}, "table": {"const": table},
                               "rowId": v.INTEGER, "column": {"const": "*"}}))
    variants.append(v.obj({"op": {**v.TEXT, "enum": list(NOTE_OPS)}, "table": {"const": "notes"},
                           "rowId": v.INTEGER, "column": {"const": "text"}}))
    return deepcopy({"anyOf": variants})


def _key(target):
    return tuple(target[name] for name in TARGET_KEYS)


class CorePatchPlan:
    """Immutable full-draft binding plus exact, reviewer-authorized writes.

    Table row IDs are the existing positive ``id`` values, never list offsets.
    Notes use one-based positions in this exact SHA-bound draft; all note edits
    apply simultaneously before deletion compacts the list. New rows append in
    row-ID order and new notes use contiguous positions after the old notes.
    """

    def __init__(self, current: dict, issues: list[dict], episodes: list[int]):
        v.conform(current, v.schema("core"))
        if (not isinstance(episodes, list) or not episodes
                or any(type(number) is not int or number <= 0 for number in episodes)
                or len(set(episodes)) != len(episodes)):
            raise CorePatchError("核心补丁缺少唯一有效的已审集号")
        if not isinstance(issues, list) or not issues:
            raise CorePatchError("核心补丁必须来自明确的独审问题")
        self._before = deepcopy(current)
        self._episodes = list(episodes)
        self.base_sha256 = v.digest(current)
        self._rows = {}
        for table in TABLE_COLUMNS:
            rows = current[table]
            if any(row["id"] <= 0 for row in rows) or len({row["id"] for row in rows}) != len(rows):
                raise CorePatchError("核心补丁原稿行号重复或无效")
            self._rows[table] = {row["id"]: deepcopy(row) for row in rows}
        self._targets = {}
        self._issue_indexes = {}
        for index, issue in enumerate(issues):
            self._authorize_issue(issue, index)
        self._validate_conflicts()

    def _authorize_issue(self, issue, index):
        if not isinstance(issue, dict) or set(issue) != set(v.ISSUE["properties"]) | {"targets"}:
            raise CorePatchError("核心补丁问题必须包含原始独审字段和显式targets")
        canonical = {key: value for key, value in issue.items() if key != "targets"}
        v.conform(canonical, v.ISSUE)
        field, code, quote = issue["field"], issue["code"], issue["quote"]
        if field not in {*TABLE_COLUMNS, "notes"} or code == "mapping" or not issue["detail"].strip():
            raise CorePatchError("核心补丁不能修订映射范围、正文或未明确的问题")
        targets = issue["targets"]
        if not isinstance(targets, list) or not targets:
            raise CorePatchError("核心问题没有显式修订位置，不能猜测或回退整表")
        primary = []
        seen = set()
        for target in targets:
            v.conform(target, review_target_schema())
            key = _key(target)
            if key in seen:
                raise CorePatchError("同一核心问题包含重复修订授权")
            seen.add(key)
            op, table, row_id, column = key
            if row_id <= 0:
                raise CorePatchError("核心补丁行号必须为正整数")
            relocation = code == "note_in_content" and field in TABLE_COLUMNS and op == "append_note"
            if table != field and not relocation:
                raise CorePatchError("核心补丁目标超出独审问题所属表")
            if not relocation:
                primary.append(target)
            if table in TABLE_COLUMNS:
                rows = self._rows[table]
                if op == "add_row":
                    if row_id in rows or code != "missing":
                        raise CorePatchError("新增核心行必须由missing问题明确授权且不能覆盖已有行号")
                elif row_id not in rows:
                    raise CorePatchError("核心补丁指定了不存在的行号")
                if op == "delete_row" and code == "missing":
                    raise CorePatchError("遗漏问题不能授权删除已有核心行")
            else:
                if op == "append_note":
                    if row_id <= len(self._before["notes"]) or (not relocation and code != "missing"):
                        raise CorePatchError("追加备注必须由遗漏或移出内容说明明确授权且不能覆盖已有备注")
                elif row_id > len(self._before["notes"]):
                    raise CorePatchError("核心补丁指定了不存在的备注")
            self._targets.setdefault(key, deepcopy(target))
            self._issue_indexes.setdefault(key, []).append(index)
        if not primary:
            raise CorePatchError("移出内容说明还必须明确授权原内容位置的修订")
        # Quotes must locate the actual authorized cell/row, not merely some
        # other cell somewhere in the same table. Missing entries may be empty.
        if not quote and code != "missing":
            raise CorePatchError("核心补丁非遗漏问题必须逐字定位授权内容")
        for target in primary:
            op, table, row_id, column = _key(target)
            if op in {"add_row", "append_note"}:
                if quote:
                    raise CorePatchError("新增条目应由空引文的遗漏问题授权")
                continue
            if not quote:
                raise CorePatchError("已有核心单元格或行的修订必须逐字定位，不能用空引文猜地址")
            old = self._old_value(target)
            matched = any(quote in value for key, value in old.items() if key != "id") if op == "delete_row" else quote in old
            if quote and not matched:
                raise CorePatchError("核心问题引文不属于授权单元格或行")

    def _validate_conflicts(self):
        targets = list(self._targets.values())
        for target in targets:
            op, table, row_id, _ = _key(target)
            same_row = [other for other in targets if other["table"] == table and other["rowId"] == row_id]
            if (op in ROW_OPS or table == "notes") and len(same_row) != 1:
                raise CorePatchError("核心补丁同一行的新增、删除或备注操作与其他授权冲突")
        appended = sorted(target["rowId"] for target in targets if target["op"] == "append_note")
        expected = list(range(len(self._before["notes"]) + 1, len(self._before["notes"]) + len(appended) + 1))
        if appended != expected:
            raise CorePatchError("新增备注位置必须从原备注末尾连续追加")

    def _old_value(self, target):
        op, table, row_id, column = _key(target)
        if op in {"add_row", "append_note"}:
            return None
        if table == "notes":
            return self._before["notes"][row_id - 1]
        row = self._rows[table][row_id]
        return row if op == "delete_row" else row[column]

    def index(self) -> list[dict]:
        return [{**deepcopy(target), "current": deepcopy(self._old_value(target)),
                 "issueIndexes": list(self._issue_indexes[key])} for key, target in self._targets.items()]

    def schema(self) -> dict:
        variants = []
        for target in self._targets.values():
            fields = {key: {"type": "integer" if key == "rowId" else "string", "const": value}
                      for key, value in target.items()}
            if target["op"] == "add_row":
                fields["value"] = deepcopy(v.schema("core")["properties"][target["table"]]["items"])
                fields["value"]["properties"]["id"] = {**v.INTEGER, "const": target["rowId"]}
            elif target["op"] not in {"delete_row", "delete_note"}:
                fields["value"] = v.TEXT
            variants.append(v.obj(fields))
        return deepcopy(v.obj({"kind": {"const": "core_patch"}, "baseSha256": {"type": "string", "const": self.base_sha256},
                               "patches": {"type": "array", "minItems": len(variants), "maxItems": len(variants),
                                           "items": {"anyOf": variants}}}))

    def apply(self, patch: dict, *, current: dict) -> dict:
        """Merge transactionally, preserving every cell outside the allowlist."""
        if v.digest(current) != self.base_sha256 or current != self._before:
            raise CorePatchError("核心补丁原稿已改变，不能应用过期补丁")
        v.conform(patch, self.schema())
        submitted = [_key(target) for target in patch["patches"]]
        if len(submitted) != len(self._targets) or len(set(submitted)) != len(submitted) or set(submitted) != set(self._targets):
            raise CorePatchError("核心补丁必须且只能覆盖全部授权位置，每项一次")
        merged = deepcopy(self._before)
        rows = {table: {row["id"]: row for row in merged[table]} for table in TABLE_COLUMNS}
        notes = {index + 1: value for index, value in enumerate(merged["notes"])}
        added = {table: [] for table in TABLE_COLUMNS}
        for target in patch["patches"]:
            op, table, row_id, column = _key(target)
            if op == "set_cell":
                rows[table][row_id][column] = target["value"]
            elif op == "add_row":
                rows[table][row_id] = deepcopy(target["value"])
                added[table].append(row_id)
            elif op == "delete_row":
                del rows[table][row_id]
            elif op == "delete_note":
                del notes[row_id]
            else:
                if not target["value"].strip():
                    raise CorePatchError("修订或追加的备注不能为空")
                notes[row_id] = target["value"]
        for table in TABLE_COLUMNS:
            order = [row["id"] for row in self._before[table]] + sorted(added[table])
            merged[table] = [rows[table][row_id] for row_id in order if row_id in rows[table]]
        merged["notes"] = [notes[row_id] for row_id in sorted(notes)]
        v.core(merged, self._episodes)
        if merged == self._before:
            raise CorePatchError("核心补丁没有实质修订")
        return merged
