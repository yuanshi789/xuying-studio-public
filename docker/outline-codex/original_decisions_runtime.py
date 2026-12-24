"""Opt-in joint original author, retaining independent Workflow release gates.

The response journal is durable before any per-episode state is published. It
contains unreviewed model output, never factual approval. Pending/approved
checkpoints and identity invalidation tombstones always outrank journal replay.
"""
from __future__ import annotations

from copy import deepcopy
from functools import wraps
import json
from pathlib import Path

from compact_evidence import CompactIdentityEvidence, SUBTITLE_SOURCE_NOTICE, evidence_id
import media_tools as media
import name_evidence as names
from original_decisions_protocol import (ENTITY_SUBJECT_INSTRUCTIONS, PROTOCOL_VERSION,
    decode_decisions_author as decode_joint_author, decisions_author_schema as joint_author_schema)
import prebuilt_evidence as packed
import native_frame_presentation as native_presentation
import tail_evidence as tails
import validation as v


def _journal_locked(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self.w._workflow_lock:
            return method(self, *args, **kwargs)
    return locked


class _CaptureClient:
    """Save every returned wire object before ask's schema/retry machinery."""
    def __init__(self, client, capture, failed, before):
        self.client, self.capture, self.failed, self.before = client, capture, failed, before

    def __getattr__(self, name):
        return getattr(self.client, name)

    def ask(self, *args, **kwargs):
        self.before(kwargs.get("frame_limit", 0))
        try:
            value = self.client.ask(*args, **kwargs)
        except Exception:
            self.failed()
            raise
        self.capture(value)
        return value


class OriginalDecisionsRuntime:
    protocol_version = PROTOCOL_VERSION
    def __init__(self, workflow):
        self.w = workflow
        self.key = "decisions-original-responses-" + workflow.content_binding
        self.journal = None
        self.recovered = set()
        self.invalidated = set()

    def blocked(self, message):
        # Avoid a workflow/autonomous import cycle.
        from workflow import WorkflowBlocked
        return WorkflowBlocked(message)

    def checkpoint(self, key):
        saved = self.w.ctx.load_checkpoint(key)
        if saved is None and hasattr(self.w.ctx, "load_previous_checkpoint"):
            saved = self.w.ctx.load_previous_checkpoint(key)
        return saved

    def validate_sources(self, value, episodes):
        if not isinstance(value, dict) or set(value) != {str(ep) for ep in episodes}:
            raise ValueError("来源集号索引无效")
        for references in value.values():
            v.conform(references, v.arr(v.REFERENCE))
            if not references:
                raise ValueError("来源引用为空")

    def validate_episodes(self, episodes):
        if (not isinstance(episodes, list) or not 1 <= len(episodes) <= 4
                or any(type(ep) is not int or ep not in self.w.input["expectedEpisodes"] for ep in episodes)
                or sorted(set(episodes)) != episodes):
            raise ValueError("来源批次集号无效")

    @_journal_locked
    def journal_state(self):
        if self.journal is not None:
            return self.journal
        saved = self.checkpoint(self.key)
        if saved is None:
            saved = {"binding": self.w.content_binding, "records": [], "frameBudgets": {}}
        else:
            if (not isinstance(saved, dict) or saved.get("binding") != self.w.content_binding
                    or saved.get("sha256") != v.digest({k: val for k, val in saved.items() if k != "sha256"})
                    or not isinstance(saved.get("records"), list)
                    or not isinstance(saved.get("frameBudgets"), dict)):
                raise self.blocked("联合原文整响应日志绑定或SHA不匹配")
            try:
                for key, budget in saved["frameBudgets"].items():
                    if (not isinstance(budget, dict) or set(budget) != {
                            "episodes", "used", "held", "usageStatus", "sourceReferences"}
                            or type(budget.get("used")) is not int or not 0 <= budget["used"] <= 4
                            or type(budget.get("held")) is not int or not 0 <= budget["held"] <= 4 - budget["used"]
                            or budget["usageStatus"] not in {"observed", "reserved_after_interruption"}):
                        raise ValueError("补帧凭据结构无效")
                    self.validate_episodes(budget["episodes"])
                    if key != self.batch_key(budget["episodes"]):
                        raise ValueError("补帧凭据批次键不一致")
                    self.validate_sources(budget["sourceReferences"], budget["episodes"])
                required = {"binding", "jobId", "inputFingerprint", "templateSha256", "videos", "runtimeFingerprint",
                            "model", "effort", "protocolVersion", "episodes", "response", "rawSha256", "sourceReferences",
                            "state", "frameUsage", "frameUsageStatus", "invalidatedEpisodes", "sha256"}
                for record in saved["records"]:
                    if (not isinstance(record, dict) or not required.issubset(record)
                            or set(record) - required - {"decodedSha256"}
                            or record["jobId"] != self.w.request["jobId"]
                            or record["binding"] != self.w.content_binding or record["protocolVersion"] != self.protocol_version
                            or record["rawSha256"] != v.digest(record["response"])
                            or record["sha256"] != v.digest({k: val for k, val in record.items() if k != "sha256"})
                            or record["state"] not in {"captured_unreviewed", "validated_unreviewed_batch", "invalid_response"}
                            or type(record["frameUsage"]) is not int or not 0 <= record["frameUsage"] <= 4
                            or record["frameUsageStatus"] not in {"observed", "reserved_after_interruption"}):
                        raise ValueError("整响应记录结构或SHA无效")
                    self.validate_episodes(record["episodes"])
                    invalid = record["invalidatedEpisodes"]
                    if (not isinstance(invalid, list) or any(type(ep) is not int or ep not in record["episodes"] for ep in invalid)
                            or sorted(set(invalid)) != invalid):
                        raise ValueError("身份失效集号无效")
                    self.validate_sources(record["sourceReferences"], record["episodes"])
            except (ValueError, v.InvalidOutput, TypeError) as error:
                raise self.blocked("联合原文整响应记录或补帧凭据无效，不能恢复") from error
        self.journal = deepcopy(saved)
        if self.journal["records"] or self.journal["frameBudgets"]:
            self.save_journal()
        return self.journal

    @_journal_locked
    def save_journal(self):
        self.w.active()
        for record in self.journal["records"]:
            record["sha256"] = v.digest({k: val for k, val in record.items() if k != "sha256"})
        self.journal["sha256"] = v.digest({k: val for k, val in self.journal.items() if k != "sha256"})
        self.w.ctx.checkpoint(self.key, self.journal)

    @_journal_locked
    def capture(self, value, episodes, initial_frames, previous_usage, *, tool_usage=None):
        self.w.active()
        budget = self.update_budget(episodes, initial_frames, previous_usage, persist=False, tool_usage=tool_usage)
        references = budget["sourceReferences"]
        videos = [{key: row[key] for key in ("episode", "sha256", "durationSeconds")}
                  for row in self.w.manifest["videos"] if row["episode"] in episodes]
        record = {"binding": self.w.content_binding, "jobId": self.w.request["jobId"],
                  "inputFingerprint": self.w.request["inputFingerprint"],
                  "templateSha256": self.w.input["template"]["sha256"], "videos": videos,
                  "runtimeFingerprint": self.w.runtime_identity["runtimeFingerprint"],
                  "model": self.w.request["model"], "effort": self.w.request["effort"],
                  "protocolVersion": self.protocol_version, "episodes": list(episodes),
                  "response": deepcopy(value), "rawSha256": v.digest(value),
                  "sourceReferences": references, "state": "captured_unreviewed",
                  "frameUsage": budget["used"], "frameUsageStatus": budget["usageStatus"],
                  "invalidatedEpisodes": []}
        self.journal_state()["records"].append(record)
        self.save_journal()

    def batch_key(self, episodes):
        return ",".join(map(str, episodes))

    @_journal_locked
    def update_budget(self, episodes, initial_frames, previous_usage, *, persist=True, tool_usage=None):
        self.w.active()
        book = self.w.evidence()
        current = {path for path, row in book.frames.items() if row["episode"] in episodes}
        if tool_usage is None:
            tool_usage = self.w._session_frame_usage.get(self.w.AUTHOR_SESSION, 0) + getattr(self.w.client, "last_frame_usage", 0)
        if type(tool_usage) is not int or tool_usage < 0:
            raise self.blocked("联合作者真实工具补帧计数无效")
        used = previous_usage + max(len(current - initial_frames), tool_usage)
        if type(used) is not int or not 0 <= used <= 4:
            raise self.blocked("联合原文同批累计补帧超出4帧，不能重置额度")
        registry = CompactIdentityEvidence(book, episodes=episodes)
        references = {str(episode): index.decode_references([{"id": row["id"]} for row in index.index()])
                      for episode, index in registry.registries.items()}
        key = self.batch_key(episodes)
        previous = self.journal_state()["frameBudgets"].get(key, {})
        budget = {"episodes": list(episodes), "used": max(previous.get("used", 0), used), "held": 0,
                  "usageStatus": previous.get("usageStatus", "observed"), "sourceReferences": references}
        self.journal["frameBudgets"][key] = budget
        if persist:
            self.save_journal()
        return budget

    @_journal_locked
    def reserve_budget(self, episodes, allowance, previous_usage):
        self.w.active()
        key = self.batch_key(episodes)
        registry = CompactIdentityEvidence(self.w.evidence(), episodes=episodes)
        references = {str(number): index.decode_references([{"id": row["id"]} for row in index.index()])
                      for number, index in registry.registries.items()}
        existing = self.journal_state()["frameBudgets"].get(key, {})
        used = max(existing.get("used", 0), previous_usage)
        if type(allowance) is not int or not 0 <= allowance <= 4 - used:
            raise self.blocked("联合原文剩余补帧额度不一致")
        # Reserve before the tool turn. If cancellation fences the final usage
        # write, a retry conservatively spends the reservation rather than
        # silently granting four new frames. A returned/error receipt clears it.
        self.journal["frameBudgets"][key] = {
            "episodes": list(episodes), "used": used, "held": allowance,
            "usageStatus": "reserved_after_interruption" if existing.get("held", 0) else existing.get("usageStatus", "observed"),
            "sourceReferences": references}
        self.save_journal()

    @_journal_locked
    def restore_budgets(self, episode):
        for budget in self.journal_state()["frameBudgets"].values():
            if episode in budget["episodes"]:
                self.restore_sources(budget)

    def decode(self, record):
        durations = {row["episode"]: row["durationSeconds"] for row in self.w.manifest["videos"]}
        expected = [{key: row[key] for key in ("episode", "sha256", "durationSeconds")}
                    for row in self.w.manifest["videos"] if row["episode"] in record["episodes"]]
        if (record.get("videos") != expected or record.get("templateSha256") != self.w.input["template"]["sha256"]
                or record.get("runtimeFingerprint") != self.w.runtime_identity["runtimeFingerprint"]
                or record.get("model") != self.w.request["model"] or record.get("effort") != self.w.request["effort"]):
            raise self.blocked("联合原文整响应与本次视频、模板或模型不匹配")
        return self.decode_author(record["response"], record["episodes"], durations)

    def decode_author(self, response, episodes, durations):
        return decode_joint_author(response, episodes=episodes, durations=durations,
                                   evidence=self.w.evidence(), tolerance=self.w.tolerance)

    def author_schema(self):
        return joint_author_schema()

    def author_instructions(self, remaining_frames):
        return ("\n本回合联合提交关键identityBatch(kind=fact_decisions_batch)与三档bodyBatch，外层kind=original_decisions_body_batch；"
                "只列影响正文的姓名/归属/旁白/回忆/争议decisions，不输出全时轴scenes或普通场景报告。"
                "完整本集原片、ASR和帧覆盖仍须核对；每个姓名/decision引用本集真实frame/subtitle编号，references只返回{id}。"
                + ENTITY_SUBJECT_INSTRUCTIONS +
                "不得凭历史模型判断、ASR同音字、站位或反打确认姓名/主体；有本集新取得的真实原图依据，可以纠正先前unknown/unresolved。"
                "本会话旧稿及前集线索可纠错、没有当前原片事实权重；独审否定的姓名/归属不继承。"
                f"本批累计新增帧最多4张，本回合剩余{remaining_frames}张（含格式纠正），按当前工具实际返回使用。"
                "核实后直接完成本批正文并提交，由程序计数与格式校验；不用Python核字或写草稿，不提前生成核心表。") + self.w.body_contract()

    @_journal_locked
    def restore_sources(self, record):
        for episode in record["episodes"]:
            carrier = {"issues": [{"references": record["sourceReferences"][str(episode)]}], "feedback": []}
            self.w.restore_pending_evidence(carrier, episode)
            record["sourceReferences"][str(episode)] = carrier["issues"][0]["references"]

    def has_episode_state(self, episode):
        # A current tombstone masks older pending/candidate state as well.
        for key in (self.w.pending_body_key(episode), self.w.body_key(episode), self.w.candidate_key(episode)):
            if self.checkpoint(key) is not None:
                return True
        return False

    @_journal_locked
    def materialize(self, record, decoded, *, replay=False):
        self.w.active()
        if record["state"] != "validated_unreviewed_batch":
            record["state"] = "validated_unreviewed_batch"
            record["decodedSha256"] = v.digest(decoded)
            self.save_journal()
        identities = {row["episode"]: row for row in decoded["identityBatch"]["episodes"]}
        for raw in decoded["bodyBatch"]["episodes"]:
            episode = raw["episode"]
            if replay and (episode in record["invalidatedEpisodes"] or self.has_episode_state(episode)):
                continue
            self.w.active()
            if self.identity_invalidated(episode):
                # Never silently resurrect an identity invalidated by review.
                if replay:
                    continue
                raise self.blocked("本批包含已被独审否定的身份账本，不能静默确认")
            row = identities[episode]
            self.w.document(f"identity-{episode}", "source", row)
            self.w.save_identity(row)
            self.w.restored_identities[str(episode)] = row
            self.w.identity_ready.add(episode)
            current = v.body(raw, episode)
            issues = v.length_issues(current, self.w.tolerance)
            self.w.save_pending_body(current, writer_session=self.w.AUTHOR_SESSION,
                                     author_notes=raw["notes"], issues=issues)
            if not issues:
                self.w.ctx.checkpoint(self.w.candidate_key(episode), {
                    "classification": "unreviewed_body", "binding": self.w.content_binding,
                    "writerSession": self.w.AUTHOR_SESSION, "authorSession": self.w.AUTHOR_SESSION,
                    "jointResponseSha256": record["rawSha256"], "candidate": raw, "sha256": v.digest(raw)})
                with self.w._workflow_lock:
                    self.w.candidates[episode] = raw
                self.w.finish_pending_body(episode)
            self.w._publish_preview(f"第{episode}集联合阶段稿已保存，等待独立复核")

    @_journal_locked
    def recover_episode(self, episode):
        if episode in self.recovered:
            return
        self.restore_budgets(episode)
        candidates = [row for row in self.journal_state()["records"] if episode in row["episodes"]
                      and episode not in row["invalidatedEpisodes"] and row["state"] != "invalid_response"]
        for record in reversed(candidates):
            self.restore_sources(record)
            try:
                decoded = self.decode(record)
            except (v.InvalidOutput, ValueError):
                if record["state"] == "validated_unreviewed_batch":
                    raise self.blocked("已验证联合响应的证据或结构变更，不能恢复")
                record["state"] = "invalid_response"
                self.save_journal()
                continue
            self.save_journal()
            self.materialize(record, decoded, replay=True)
            self.recovered.update(record["episodes"])
            return
        self.recovered.add(episode)

    @_journal_locked
    def identity_invalidated(self, episode):
        if episode in self.invalidated:
            return True
        if any(episode in row["invalidatedEpisodes"] for row in self.journal_state()["records"]):
            self.invalidated.add(episode)
            return True
        saved = self.checkpoint(self.w.identity_key(episode))
        if isinstance(saved, dict) and saved.get("invalidated") is True:
            if (saved.get("binding") != self.w.content_binding
                    or saved.get("sha256") != v.digest({k: val for k, val in saved.items() if k != "sha256"})):
                raise self.blocked("身份失效标记SHA不匹配")
            self.invalidated.add(episode)
            return True
        return False

    @_journal_locked
    def invalidate(self, episode, issues, body_sha256):
        if not any(issue.get("code") in {"identity", "attribution"} for issue in issues):
            return
        with self.w._workflow_lock:
            affected = {episode}
            for record in self.journal_state()["records"]:
                if episode in record["episodes"]:
                    affected.update(record["episodes"])
                    record["invalidatedEpisodes"] = sorted(set(record["invalidatedEpisodes"]) | set(record["episodes"]))
            # First stop-safe persist the entire invalidation, then the useful
            # per-episode tombstones. Journal invalidation also survives a stop
            # between these writes.
            self.save_journal()
            for number in sorted(affected):
                marker = {"binding": self.w.content_binding, "invalidated": True,
                          "sourceEpisode": episode, "bodySha256": body_sha256,
                          "issues": deepcopy(issues), "reason": "独审否定身份/归属；同批账本不得作为后集已确认线索"}
                marker["sha256"] = v.digest(marker)
                self.w.ctx.checkpoint(self.w.identity_key(number), marker)
                self.invalidated.add(number)
                self.w.restored_identities.pop(str(number), None)
                self.w.identity_ready.discard(number)

    @_journal_locked
    def history(self, ledger):
        invalid = set(self.invalidated)
        for record in self.journal_state()["records"]:
            invalid.update(record["invalidatedEpisodes"])
        return {key: row for key, row in ledger.items()
                if row["episode"] not in invalid and not self.identity_invalidated(row["episode"])}

    def identities(self, episodes, ledger):
        ledger = {} if ledger is None else self.history(ledger)
        for key, row in self.history(self.w.restored_identities).items():
            ledger.setdefault(key, row)
        episode = episodes[0]
        self.recover_episode(episode)
        if (self.w.load_pending_body(episode) is not None or self.w.load_candidate(episode) is not None
                or self.w.restored.get(episode) is not None):
            self.w.prepare_media(episode)
            row = self.w.restore_identity(episode)
            if row is not None:
                ledger[str(episode)] = row
            return self.history(ledger)
        batch = self.w.next_batch(episode)
        self.write_batch(batch, ledger)
        for key, row in self.history(self.w.restored_identities).items():
            ledger.setdefault(key, row)
        return self.history(ledger)

    def source_inputs(self, episodes):
        sources, images, image_details = [], [], {}
        for episode in episodes:
            overview = self.w.prepare_media(episode)
            video = next(row for row in self.w.manifest["videos"] if row["episode"] == episode)
            evidence = self.w.identity_evidence(episode)
            for frame in evidence["frames"]:
                frame["id"] = evidence_id(frame)
            for subtitle in evidence["subtitles"]:
                for segment in subtitle["segments"]:
                    segment["id"] = evidence_id({**subtitle, "kind": "subtitle"}, segment["index"])
            images.append(overview["overview"])
            image_details[overview["overview"]] = {"kind": "overview", "episode": episode}
            if self.w.media_coverage[episode].get("tailCoverageUncertain"):
                for offset in (6, 3):
                    frame = min(overview["frames"], key=lambda row: abs(row["timeSeconds"] - max(0, video["durationSeconds"] - offset)))
                    if frame["file"] not in images:
                        images.append(frame["file"])
            images = packed.pack_images(images, overview["frames"], episode=episode, video_sha256=video["sha256"])
            image_details.update({row["file"]: {"episode": episode, "timeSeconds": row["timeSeconds"]} for row in overview["frames"]})
            image_details.update(self.w.factual_image_details(episode))
            for path in self.w.factual_image_details(episode):
                if path not in images:
                    images.append(path)
            navigation = self.w.subtitle_navigation(episode)
            if navigation is not None:
                import subtitle_strip_navigation as strips
                if self.w.native_frame_presentation_enabled:
                    images, current_frames = self.w.present_original_images(episode, navigation, images, episodes=episodes)
                    image_details.update({row["file"]: {**image_details.get(row["file"], {}), "kind": "frame", "episode": episode,
                        "id": row["evidenceId"], "sha256": row["sha256"], "timeSeconds": row["timeSeconds"]}
                        for row in current_frames})
                else:
                    for path in strips.attachments(navigation):
                        if path not in images:
                            images.append(path)
                        image_details[path] = {"kind": "derived_navigation", "episode": episode}
            sources.append({**video, "overview": overview["overview"], "evidence": evidence,
                            "coverage": self.w.media_coverage[episode],
                            "nameLocations": self.w.name_evidence.get(episode, []),
                            "tailLocations": self.w.tail_evidence.get(episode, {}).get("locations", []),
                            **({"subtitleNavigation": (native_presentation.model_index(navigation) if self.w.native_frame_presentation_enabled else strips.model_index(navigation))} if navigation is not None else {})})
        return sources, images, image_details

    def write_batch(self, episodes, ledger):
        import original_direct_author
        if original_direct_author.enabled(self.w.request):
            return original_direct_author.write_batch(self, episodes, ledger)
        self.w.client.begin_source_batch(self.w.AUTHOR_SESSION, v.digest({
            "contentBinding": self.w.content_binding, "protocolVersion": self.protocol_version, "episodes": episodes}))
        sources, images, image_details = self.source_inputs(episodes)
        template = next(doc for doc in self.w.docs if Path(doc["file"]).name == "template-structure.json")
        history = self.w.run_dir / "inputs" / "author-approved-history.json"
        approved = self.w.approved_prefix()
        media.write_json(history, {"episodes": approved})
        prefix_episodes = {row['episode'] for row in approved}
        prefix_ledger = {key: row for key, row in self.history(ledger).items() if row['episode'] in prefix_episodes}
        prior = self.w.identity_history(prefix_ledger, min(episodes))
        with self.w._workflow_lock:
            prior_budget = self.journal_state()["frameBudgets"].get(self.batch_key(episodes), {})
            previous_usage = prior_budget.get("used", 0) + prior_budget.get("held", 0)
        remaining_frames = 4 - previous_usage
        prompt = self.w.common(frame_limit=remaining_frames) + self.w.skill("video-outline-extract")
        prompt += self.author_instructions(remaining_frames)
        prompt += "\n本批次集号：" + json.dumps(episodes)
        prompt += "\n模板实际单元格：" + json.dumps(template["data"], ensure_ascii=False)
        prompt += "\n前集姓名与归属检索线索（历史模型判断，不能替代本集真实引用）：" + json.dumps(
            {key: prior[key] for key in ("names", "recentEpisodes")}, ensure_ascii=False)
        prompt += "\n已否定的身份账本集号（不继承任何确认）：" + json.dumps(sorted(self.invalidated))
        prompt += "\n最近已审前文：" + json.dumps(approved[-2:], ensure_ascii=False)
        prompt += "\n更早已审前文检索索引（仅供连续性，不能替代当前原片）：" + json.dumps(
            [{'episode': row['episode'], 'summary': row['summary'], 'pointer': f'/episodes/{index}'}
             for index, row in enumerate(approved[:-2])], ensure_ascii=False)
        prompt += "\n完整已审prefix只读文件（连续性确有疑点时按索引定点取用）：" + json.dumps(
            {"file": str(history), "sha256": media.sha256(history)}, ensure_ascii=False)
        prompt += "\n本批原始证据：" + json.dumps(sources, ensure_ascii=False) + SUBTITLE_SOURCE_NOTICE
        prompt += "\n直接提供的图片顺序：" + json.dumps(
            [{"image": index + 1, **image_details[path]} for index, path in enumerate(images)], ensure_ascii=False)
        prompt += names.INSTRUCTION
        if self.w.subtitle_strips_enabled:
            import subtitle_strip_navigation as strips
            prompt += native_presentation.PROMPT if self.w.native_frame_presentation_enabled else strips.PROMPT
        if any(self.w.tail_evidence.get(number, {}).get("locations") for number in episodes):
            prompt += tails.INSTRUCTION
        prompt += "\n按outputSchema提交本批完整候选，不使用子代理。"
        initial_frames = {path for path, row in self.w.evidence().frames.items() if row["episode"] in episodes}

        @_journal_locked
        def validate(self, value):
            # The capture wrapper saved the raw envelope before ask's schema
            # check. Decoder then verifies ALL identities and all body
            # structure before the first per-episode write.
            record = next((row for row in reversed(self.journal_state()["records"])
                           if row["episodes"] == episodes and row["rawSha256"] == v.digest(value)), None)
            if record is None:
                raise self.blocked("联合响应与已保存的原始响应SHA不一致")
            decoded = self.decode(record)
            self.materialize(record, decoded)

        wrapped = _CaptureClient(self.w.client,
                                 lambda value: self.capture(value, episodes, initial_frames, previous_usage),
                                 lambda: self.update_budget(episodes, initial_frames, previous_usage),
                                 lambda allowance: self.reserve_budget(episodes, allowance, previous_usage))
        self.w._publish_preview("联合核对身份并整理分集大纲")
        self.w.ask("联合身份作者分集" + ",".join(map(str, episodes)), prompt, self.author_schema(), lambda value: validate(self, value),
                   session=self.w.AUTHOR_SESSION, images=images, frame_limit=remaining_frames, timeout_recovery=True, client=wrapped)
