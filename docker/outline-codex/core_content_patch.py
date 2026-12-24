"""Relocate known material commentary without rewriting the whole core table.

Targets come from the deterministic core validator, not a synthetic review.
This adapter neither decides facts nor approves a candidate. The caller must
run the original whole-core validator and a complete independent fact review.
"""
from __future__ import annotations

from copy import deepcopy

import validation as v


VERSION = "core-content-patch-v1"
TABLE_COLUMNS = {"events": v.EVENT_FIELDS, "characters": v.CHARACTER_FIELDS}
TARGET_KEYS = ("table", "rowId", "column")


class CoreContentPatchError(v.InvalidOutput):
    pass


def _key(target):
    return tuple(target[name] for name in TARGET_KEYS)


class CoreContentPatch:
    """Lock the complete draft; edit exactly its detected commentary cells."""

    def __init__(self, current: dict, targets: list[dict]):
        v.conform(current, v.schema("core"))
        self._before = deepcopy(current)
        self.base_sha256 = v.digest(current)
        detected = []
        self._rows = {}
        for table, fields in TABLE_COLUMNS.items():
            rows = current[table]
            if any(row["id"] <= 0 for row in rows) or len({row["id"] for row in rows}) != len(rows):
                raise CoreContentPatchError("核心说明补丁原稿序号重复或无效")
            self._rows[table] = {row["id"]: deepcopy(row) for row in rows}
            for row in rows:
                for column in fields:
                    if v.CORE_MATERIAL_COMMENTARY.search(row[column]):
                        detected.append({"table": table, "rowId": row["id"], "column": column})
        if not detected:
            raise CoreContentPatchError("核心说明补丁没有程序确认的核验说明，不能创建任意改写授权")
        if not isinstance(targets, list) or not targets:
            raise CoreContentPatchError("核心说明补丁缺少明确命中位置")
        for target in targets:
            if not isinstance(target, dict) or set(target) != set(TARGET_KEYS):
                raise CoreContentPatchError("核心说明补丁只接受table、rowId和column地址")
            table, row_id, column = _key(target)
            if (not isinstance(table, str) or table not in TABLE_COLUMNS
                    or type(row_id) is not int or row_id <= 0
                    or not isinstance(column, str) or column not in TABLE_COLUMNS[table]):
                raise CoreContentPatchError("核心说明补丁位置不是合法表、序号和真实列")
        submitted = [_key(target) for target in targets]
        if (len(submitted) != len(set(submitted))
                or set(submitted) != {_key(target) for target in detected}):
            raise CoreContentPatchError("核心说明补丁位置必须恰好覆盖全部程序命中单元格，不能重复、遗漏或扩大")
        self._targets = deepcopy(detected)

    def index(self):
        return [{**target, "current": self._rows[target["table"]][target["rowId"]][target["column"]]}
                for target in deepcopy(self._targets)]

    def schema(self):
        variants = []
        for target in self._targets:
            fields = {key: {"type": "integer" if key == "rowId" else "string", "const": value}
                      for key, value in target.items()}
            fields.update(value=deepcopy(v.TEXT), note={**v.TEXT,
                "description": "本单元格移出的材料核验说明，不能为空；不补写未知剧情。"})
            variants.append(v.obj(fields))
        return v.obj({"kind": {"const": "core_content_patch"},
                      "baseSha256": {"type": "string", "const": self.base_sha256},
                      "patches": {"type": "array", "minItems": len(variants), "maxItems": len(variants),
                                  "items": {"anyOf": variants}}})

    def instructions(self):
        return (
            "上一份完整核心稿仅有下方程序命中的材料核验说明需要移出内容栏。"
            "沿用本会话已核实的完整已审正文，只返回core_content_patch，不重新扫描、生成整表或改写正文。"
            "每个授权table、rowId、column恰好一次：value为保留有依据剧情后的该格完整值，"
            "note为该格移出的核验说明且不能为空；无法确认的性格可将traits留空，其他必要内容不能捏造。"
            "真实未决剧情（尚未完成任务、仍被关押等）属于内容，必须保留；材料未交代的疑点放note，"
            "不能补写未知身份、经历、因果或结局。未命中格、集号、行号、行序、原notes和已审正文全部锁定。"
            "程序只追加note，禁止set/delete原notes、增删核心行或返回额外字段。"
            "合并稿仍须原完整核心校验及独立事实审校；补丁不是通过证明。"
            "\n本轮baseSha256：" + self.base_sha256)

    def apply(self, patch: dict):
        """Return a detached candidate; never modify or approve the old draft."""
        v.conform(patch, self.schema())
        submitted = [_key(target) for target in patch["patches"]]
        required = {_key(target) for target in self._targets}
        if (len(submitted) != len(required) or len(set(submitted)) != len(submitted)
                or set(submitted) != required):
            raise CoreContentPatchError("核心说明补丁必须且只能提交全部授权位置，每项一次")
        for item in patch["patches"]:
            if not item["note"].strip():
                raise CoreContentPatchError("移出的核验说明必须追加到note，不能默默删除")
            if v.CORE_MATERIAL_COMMENTARY.search(item["value"]):
                raise CoreContentPatchError("修订内容仍含程序命中的材料核验说明")
        merged = deepcopy(self._before)
        rows = {table: {row["id"]: row for row in merged[table]} for table in TABLE_COLUMNS}
        patches = {_key(item): item for item in patch["patches"]}
        for target in self._targets:
            item = patches[_key(target)]
            rows[item["table"]][item["rowId"]][item["column"]] = item["value"]
            merged["notes"].append(item["note"])
        return merged
