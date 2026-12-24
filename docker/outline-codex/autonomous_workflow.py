"""Continuous original-outline author; independent release gates stay in Workflow."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path

import media_tools as media
import name_evidence as names
import prebuilt_evidence as packed
import tail_evidence as tails
import validation as v
from compact_evidence import CompactIdentityEvidence, SUBTITLE_SOURCE_NOTICE, evidence_id, identity_batch_schema
from workflow import Workflow, WorkflowBlocked
from original_joint_runtime import OriginalJointRuntime


class AutonomousWorkflow(Workflow):
    AUTHOR_SESSION = "original-author-continuous"
    AUTHOR_BATCH_SIZE_ENV = "OUTLINE_CODEX_AUTHOR_BATCH_SIZE"
    AUTHOR_BATCH_SECONDS_ENV = "OUTLINE_CODEX_AUTHOR_BATCH_SECONDS"
    DEFAULT_AUTHOR_BATCH_SIZE = 2
    MAX_AUTHOR_BATCH_SIZE = 4
    DEFAULT_AUTHOR_BATCH_SECONDS = 300
    MIN_AUTHOR_BATCH_SECONDS = 120
    MAX_AUTHOR_BATCH_SECONDS = 600
    compact_reviews = True

    # The identity ledger is a bounded, mechanical prepass.  It receives all
    # source-bound evidence it needs from ``identity_evidence`` and the input
    # images attached to the turn.  Do not prepend the full author skill or the
    # generic tool guide here: doing so invites Codex to inspect runner source
    # files (and repeatedly rediscover the JSON contract) before returning a
    # ledger.  On a real full-season run that exploratory detour was the main
    # cause of a single identity batch consuming several minutes.
    IDENTITY_BATCH_INSTRUCTIONS = (
        "你是原文大纲流水线的身份账本核对器。"
        "本回合只返回outputSchema要求的identity_ledger_batch，绝不写分集大纲、核心表、人物小传或过程报告。"
        "消息中已给出本批每集的字幕索引、证据索引、覆盖诊断和前集姓名线索；本回合图片已经作为图像输入提供。"
        "不要调用shell、Python、rg、sed、cat、ffmpeg或其他用于探索源码/目录的工具，"
        "不要读取技能、validation.py、workflow.py、其他文件或其他会话；不要写临时文件。"
        "只有在消息证据和已提供图片仍留下具体身份疑点时，才可按预算调用media_tools的定点frame或transcribe，"
        "并用view_image查看该次返回的原图；禁止逐秒扫描、重复查看或为格式/JSON寻找文件。"
        "只依据本消息和已提供图片核对姓名、发话主体、旁白/内心活动、present/flashback时序。"
        "字幕索引可用于定位和逐字引用，图片用于核对画面中的姓名与归属；不清楚就写unknown/unresolved，"
        "不能凭站位、镜头反打或泛称猜测人物。每集scenes按相邻且同mode/speakers合并，"
        "从0覆盖到该集时长，通常不超过12段；每段和每个已确认姓名至少引用一项本集真实frame或subtitle证据。"
        "严格按本批输入集号及顺序完整返回JSON；无需把字数凑到任何整数。"
    )

    def __init__(self, context, client):
        super().__init__(context, client)
        if self.kind != "original":
            raise ValueError("连续作者仅处理原文大纲，替换任务使用独立流程")
        self.content_binding = v.digest({"base": self.content_binding,
                                         "authorCodeSha256": media.sha256(Path(__file__)),
                                         "runtimeFingerprint": self.runtime_identity["runtimeFingerprint"]})
        self.candidates = {}
        self.restored = {}
        self.media_ready = {}
        self.identity_ready = set()
        self.restored_identities = {}
        enabled = self.request.get("originalJointAuthor", False)
        if type(enabled) is not bool:
            raise ValueError("originalJointAuthor必须是布尔值")
        self.joint_runtime = None
        if enabled:
            self.content_binding = v.digest({"base": self.content_binding, "originalJointAuthor": True})
        strips_enabled = self.request.get("originalSubtitleStripNavigation", False)
        if type(strips_enabled) is not bool or strips_enabled and not (enabled or self.request.get("originalFactDecisions") is True):
            raise ValueError("originalSubtitleStripNavigation须为布尔值且依赖一种原文联合作者")
        self.subtitle_strips_enabled = strips_enabled
        if strips_enabled:
            from subtitle_strip_navigation import PROFILE
            self.content_binding = v.digest({"base": self.content_binding, "subtitleNavigation": PROFILE})
        if enabled:
            self.joint_runtime = OriginalJointRuntime(self)

    def subtitle_navigation(self, episode):
        if not self.subtitle_strips_enabled:
            return None
        import subtitle_strip_navigation as strips
        with self._document_lock:
            documents = [row for row in self.docs if row.get("kind") == "subtitle" and row.get("episode") == episode]
        # Model-side local ASR additions are real source files even if they
        # have not been materialized in self.docs; include the complete set.
        by_file = {row["file"]: row for row in documents}
        for row in media.collect_subtitles(self.run_dir, self.manifest):
            if row["episode"] == episode:
                prior = by_file.get(row["file"])
                if prior is not None and (prior["sha256"] != row["sha256"] or prior["data"] != row["data"]):
                    raise WorkflowBlocked("字幕裁片导航原ASR同路径来源不一致")
                by_file[row["file"]] = row
        try:
            return strips.prepare(self.manifest, episode, list(by_file.values()), self.active)
        except (ValueError, OSError) as error:
            raise WorkflowBlocked("字幕裁片导航未完整核验：" + str(error)) from error

    def restore_body(self, episode):
        if self.joint_runtime is not None:
            self.joint_runtime.recover_episode(episode)
        body = super().restore_body(episode)
        self.restored[episode] = body
        pending = self.pending_bodies.get(episode)
        if self.joint_runtime is not None and pending:
            self.joint_runtime.invalidate(episode, pending["issues"] + pending["feedback"],
                                          v.digest(pending["body"]))
        # Completed episodes skip identities() in Workflow.run(). Carry their
        # source-checked ledgers too, or a second retry loses prior name hints.
        # This only validates/copies referenced immutable evidence; it does
        # not transcribe, prefetch media or make a model request.
        identity = self.restore_identity(episode)
        if identity is not None:
            self.restored_identities[str(episode)] = identity
        pending = self.pending_bodies.get(episode)
        if pending:
            # Restore every staged episode before resuming the first one. A
            # later episode must survive another revision's early stop too.
            self._replace_approved(pending["body"])
        elif body is None:
            # Carry all batch candidates forward even if an earlier episode
            # exhausts this revision's repair budget before reaching them.
            self.load_candidate(episode)
        return body

    def identities(self, episodes, ledger=None):
        """Build a compact identity ledger once per author batch.

        The old speed shortcut returned an empty ledger and left the author to
        infer speakers and flashbacks from ASR/OCR cues.  That saved one turn
        per episode but directly caused names such as “男子/女孩” and wrong
        rebuttal attribution.  A single structured pass over the same bounded
        evidence preserves the speed win while restoring the identity gate.
        """
        if self.joint_runtime is not None:
            return self.joint_runtime.identities(episodes, ledger)
        ledger = {} if ledger is None else ledger
        for key, row in self.restored_identities.items():
            ledger.setdefault(key, row)
        requested = sorted(dict.fromkeys(int(episode) for episode in episodes))
        if (len(requested) == 1
                and self.load_candidate(requested[0]) is None
                and self.load_pending_body(requested[0]) is None):
            # run() calls this hook one episode at a time. Align the identity
            # pass with the author batch so short episodes share one context.
            # A later member of an already-written batch needs only its own
            # ledger. Expanding again at episode 2 shifts [1,2] into [2,3],
            # delaying review of 2 and splitting the next identity batch into
            # separate calls for 3 and 4. Resumed pending bodies likewise must
            # not prepare unrelated future episodes before their review.
            requested = self.next_batch(requested[0])
        for episode in requested:
            if str(episode) not in ledger:
                restored = self.restore_identity(episode)
                if restored is not None:
                    ledger[str(episode)] = restored
        missing = [episode for episode in requested if str(episode) not in ledger]
        for episode in requested:
            self.prepare_media(episode)
        if not missing:
            self.identity_ready.update(requested)
            return ledger

        durations = {item["episode"]: item["durationSeconds"] for item in self.manifest.get("videos", [])}
        sources, images = [], []
        name_images = {}
        for episode in missing:
            overview = self.media_ready[episode]
            video = next(item for item in self.manifest["videos"] if item["episode"] == episode)
            evidence = self.identity_evidence(episode)
            # Keep the same bounded source text/images. The model selects a
            # source ID instead of retyping paths, pointers, SHA and quotes.
            for frame in evidence["frames"]:
                frame["id"] = evidence_id(frame)
            for subtitle in evidence["subtitles"]:
                for segment in subtitle["segments"]:
                    segment["id"] = evidence_id({**subtitle, "kind": "subtitle"}, segment["index"])
            sources.append({"episode": episode, "durationSeconds": video["durationSeconds"],
                            "evidence": evidence,
                            "coverage": self.media_coverage.get(episode, {}),
                            "nameLocations": self.name_evidence.get(episode, []),
                            "tailLocations": self.tail_evidence.get(episode, {}).get("locations", [])})
            images.append(overview["overview"])
            name_images.update(self.factual_image_details(episode))
        for path in name_images:
            if path not in images:
                images.append(path)
        image_map = {path: {"episode": episode, "kind": "overview"}
                     for path, episode in ((self.media_ready[e]["overview"], e) for e in missing)}
        image_map.update(name_images)
        image_index = [{"image": number + 1, **image_map[path]}
                       for number, path in enumerate(images)]
        registry = CompactIdentityEvidence(self.evidence(), episodes=missing)

        prompt = self.IDENTITY_BATCH_INSTRUCTIONS
        prompt += ("\n本阶段只建立本批人物、发话主体、旁白与回忆时序账本，不写分集大纲、核心事件或人物小传。"
                   "一次覆盖下列全部集数；每集scenes必须覆盖从0到片尾，不能把相邻集或其他视频的角色、事件搬入当前集。"
                   "优先使用标明来源的字幕索引和输入图片；只有明确身份疑点才补充原尺寸帧，整批最多新增4帧。"
                   "无法确认时标记unknown/unresolved，不能用画面站位猜发话者。最终直接按identity_ledger_batch返回。")
        prompt += SUBTITLE_SOURCE_NOTICE
        prompt += "\n本批集号：" + json.dumps(missing)
        prior_identity = self.identity_history(ledger, min(missing))
        prompt += ("\n前集身份账本姓名与最近归属线索（confirmed也是历史模型判断，仍可能误认；"
                   "仅供同人检索，不能作为本集身份或剧情证据。当前原图优先，仍须本集真实引用；"
                   "不能因ASR出现一个名字就标为confirmed，不得将unresolved升级为confirmed）：")
        prompt += json.dumps({key: prior_identity[key] for key in ("names", "recentEpisodes")}, ensure_ascii=False)
        prompt += "\n本批原视频证据索引：" + json.dumps(sources, ensure_ascii=False)
        prompt += "\n直接提供的图片顺序：" + json.dumps(image_index, ensure_ascii=False)
        prompt += ("\nreferences只返回{id}，从本集索引选择实际支持该姓名或归属的证据编号；"
                   "程序严格恢复原路径、SHA、集号、时间、pointer和所选原字幕段完整引文，再按原身份契约逐项验证。"
                   "不要输出quote或重抄元数据，不得猜编号或使用相邻集编号。"
                   "补帧使用工具返回的evidenceId；补充字幕编号为subtitle:集号:实际字幕文件SHA256前16位:原segments数组索引（从0开始）。"
                   "unknown/unresolved及每项判断的证据要求保持不变。")
        prompt += names.INSTRUCTION
        if any(self.tail_evidence.get(number, {}).get("locations") for number in missing):
            prompt += tails.INSTRUCTION
        prompt += ("\n最终限制：不要逐秒扫片、不要重复读取同一字幕或图片、不要写临时账本文件；"
                   "只把已经核实的姓名、发话主体、present/flashback/narration归属写入结果。")

        def validate_batch(value):
            book = self.evidence()
            registry.refresh(book)
            checked = v.identity_batch(registry.decode_batch(value), missing, durations, book)
            return checked

        wire = self.ask("批量身份核对" + ",".join(map(str, missing)), prompt, identity_batch_schema(),
                          validate_batch, session=f"identity-batch-{missing[0]}",
                          images=images, frame_limit=4, timeout_recovery=True)
        # ask persists the original wire response; only the validated,
        # reconstructed ledger is made available to the author.
        answer = validate_batch(wire)
        for row in answer["episodes"]:
            ledger[str(row["episode"])] = row
            self.document(f"identity-{row['episode']}", "source", row)
            self.save_identity(row)
        self.identity_ready.update(missing)
        return ledger

    def identity_key(self, episode):
        return "verified-identity-" + v.digest({"binding": self.content_binding, "episode": episode})

    def save_identity(self, row):
        # This is a source-bound intermediate ledger, never a body approval.
        # Persist independently from ask(): its model cache includes revision,
        # prompt paths and invocation order, which cannot survive a retry.
        saved = {"binding": self.content_binding, "ledger": deepcopy(row)}
        saved["sha256"] = v.digest(saved)
        self.ctx.checkpoint(self.identity_key(row["episode"]), saved)

    def restore_identity(self, episode):
        if self.joint_runtime is not None and self.joint_runtime.identity_invalidated(episode):
            return None
        key = self.identity_key(episode)
        saved = self.ctx.load_checkpoint(key)
        if saved is None and hasattr(self.ctx, "load_previous_checkpoint"):
            saved = self.ctx.load_previous_checkpoint(key)
        if saved is None:
            return None
        if (not isinstance(saved, dict) or saved.get("binding") != self.content_binding
                or saved.get("sha256") != v.digest({k: val for k, val in saved.items() if k != "sha256"})):
            raise WorkflowBlocked("身份账本检查点不匹配，不能复用")
        row = deepcopy(saved.get("ledger"))
        try:
            v.conform(row, v.schema("identity"))
        except v.InvalidOutput as error:
            raise WorkflowBlocked("身份账本检查点结构无效，不能复用") from error
        duration = next(item["durationSeconds"] for item in self.manifest["videos"]
                        if item["episode"] == episode)
        # Reuse the existing immutable source relocation path. It checks the
        # current video SHA, every historical reference and copied file bytes;
        # no model assertion is promoted from unknown to confirmed here.
        carrier = {"issues": [{"references": item["references"]}
                               for section in ("names", "scenes") for item in row[section]], "feedback": []}
        self.restore_pending_evidence(carrier, episode)
        v.identity(row, episode, duration, self.evidence())
        self.document(f"identity-{episode}", "source", row)
        self.save_identity(row)
        return row

    def prepare_media(self, episode):
        if episode in self.media_ready:
            return self.media_ready[episode]
        self.active()
        media.clear_frame_budget(self.run_dir)
        overview = media.initial_overview(self.manifest, episode, self.active)
        prepared = media.prefetch_subtitles(self.manifest, episode, self.active, asr_timeout=90)
        with self._document_lock:
            for evidence in prepared["evidence"]:
                self.docs = [item for item in self.docs if item["file"] != evidence["file"]] + [evidence]
        self.media_coverage[episode] = prepared["coverage"]
        self.name_evidence[episode] = names.prepare(self.manifest, episode, prepared["evidence"], self.active)
        tail_check = tails.prepare(self.manifest, episode, prepared["evidence"], prepared["coverage"], self.active)
        if tail_check["status"] == "incomplete":
            raise WorkflowBlocked(f"第{episode}集未覆盖尾段补证尚未完成：{tail_check['reason']}")
        self.tail_evidence[episode] = tail_check
        self.media_ready[episode] = overview
        return overview

    def candidate_key(self, episode):
        return "candidate-body-" + v.digest({"binding": self.content_binding, "episode": episode})

    def load_candidate(self, episode):
        with self._workflow_lock:
            return self._load_candidate(episode)

    def _load_candidate(self, episode):
        if episode in self.candidates:
            return self.candidates[episode]
        key = self.candidate_key(episode)
        saved = self.ctx.load_checkpoint(key)
        if saved is None and hasattr(self.ctx, "load_previous_checkpoint"):
            saved = self.ctx.load_previous_checkpoint(key)
        if saved is None:
            return None
        if (not isinstance(saved, dict) or saved.get("classification") != "unreviewed_body"
                or saved.get("binding") != self.content_binding
                or saved.get("writerSession") != self.AUTHOR_SESSION
                or saved.get("sha256") != v.digest(saved.get("candidate"))):
            raise WorkflowBlocked("候选检查点与原视频或执行版本不匹配，不能复用")
        raw = saved["candidate"]
        v.body(raw, episode)
        if v.length_issues(raw, self.tolerance):
            raise WorkflowBlocked("候选检查点字数不符合本次要求")
        self.ctx.checkpoint(key, saved)
        self.candidates[episode] = raw
        return raw

    def next_batch(self, episode):
        selected = sorted(self.input["expectedEpisodes"])
        batch = [episode]
        position = selected.index(episode)
        raw_size = os.environ.get(self.AUTHOR_BATCH_SIZE_ENV, str(self.DEFAULT_AUTHOR_BATCH_SIZE)).strip()
        try:
            batch_size = int(raw_size)
        except ValueError:
            raise WorkflowBlocked(f"{self.AUTHOR_BATCH_SIZE_ENV}必须是2至{self.MAX_AUTHOR_BATCH_SIZE}的整数") from None
        if not self.DEFAULT_AUTHOR_BATCH_SIZE <= batch_size <= self.MAX_AUTHOR_BATCH_SIZE:
            raise WorkflowBlocked(f"{self.AUTHOR_BATCH_SIZE_ENV}必须是2至{self.MAX_AUTHOR_BATCH_SIZE}的整数")
        raw_seconds = os.environ.get(self.AUTHOR_BATCH_SECONDS_ENV,
                                     str(self.DEFAULT_AUTHOR_BATCH_SECONDS)).strip()
        try:
            batch_seconds = int(raw_seconds)
        except ValueError:
            raise WorkflowBlocked(
                f"{self.AUTHOR_BATCH_SECONDS_ENV}必须是{self.MIN_AUTHOR_BATCH_SECONDS}至"
                f"{self.MAX_AUTHOR_BATCH_SECONDS}的整数"
            ) from None
        if not self.MIN_AUTHOR_BATCH_SECONDS <= batch_seconds <= self.MAX_AUTHOR_BATCH_SECONDS:
            raise WorkflowBlocked(
                f"{self.AUTHOR_BATCH_SECONDS_ENV}必须是{self.MIN_AUTHOR_BATCH_SECONDS}至"
                f"{self.MAX_AUTHOR_BATCH_SECONDS}的整数"
            )
        durations = {item["episode"]: item.get("durationSeconds", 0)
                     for item in self.manifest.get("videos", [])}
        total_seconds = durations.get(episode, 0)
        for offset in range(1, batch_size):
            following_position = position + offset
            if following_position >= len(selected):
                break
            following = selected[following_position]
            if (following != episode + offset or self.restored.get(following) is not None
                    or self.load_pending_body(following) is not None
                    or self.load_candidate(following) is not None):
                break
            duration = durations.get(following, 0)
            # A model turn receives the complete subtitle index and native
            # navigation images for every episode in the batch. Keep large
            # episodes out of the same turn so a single author call does not
            # grow into a long tool/reasoning loop. The current episode is
            # always retained even if it alone exceeds the configured cap.
            if len(batch) > 0 and total_seconds + duration > batch_seconds:
                break
            batch.append(following)
            total_seconds += duration
        return batch

    def write_batch(self, episodes, ledger=None):
        if self.joint_runtime is not None:
            return self.joint_runtime.write_batch(episodes, ledger or {})
        ledger = ledger or {}
        sources, images, name_images = [], [], {}
        for episode in episodes:
            overview = self.prepare_media(episode)
            video = next(item for item in self.manifest["videos"] if item["episode"] == episode)
            images.append(overview["overview"])
            if self.media_coverage[episode].get("tailCoverageUncertain"):
                for offset in (6, 3):
                    frame = min(overview["frames"], key=lambda item: abs(item["timeSeconds"] - max(0, video["durationSeconds"] - offset)))
                    if frame["file"] not in images:
                        images.append(frame["file"])
            # Opt-in experiment only: append existing, SHA-bound overview
            # frames so the first turn need not call imageView for each one.
            # The default path and the bounded frame budget are unchanged.
            images = packed.pack_images(images, overview["frames"], episode=episode,
                                        video_sha256=video["sha256"])
            name_images.update(self.factual_image_details(episode))
            for path in name_images:
                if path not in images:
                    images.append(path)
            sources.append({**video, "overview": overview["overview"],
                            "frames": [{key: frame[key] for key in ("file", "timeSeconds")} for frame in overview["frames"]],
                            "nameLocations": self.name_evidence.get(episode, []),
                            "tailLocations": self.tail_evidence.get(episode, {}).get("locations", []),
                            "identityLedger": ledger.get(str(episode), {}),
                            "coverage": self.media_coverage[episode], "subtitles": self.subtitle_index(episode)})
        with self._document_lock:
            documents = list(self.docs)
        template = next(doc for doc in documents if Path(doc["file"]).name == "template-structure.json")
        history = self.run_dir / "inputs" / "author-approved-history.json"
        approved_history = self.approved_prefix()
        media.write_json(history, {"episodes": approved_history})
        # Keep the author turn bounded.  Subtitle coverage and the prebuilt
        # overview already provide the broad pass; new frames are reserved for
        # concrete ambiguities so the model cannot spend the whole turn
        # repeatedly scanning the same episode.
        author_frame_limit = 6
        prompt = self.common(frame_limit=author_frame_limit) + self.skill("video-outline-extract")
        prompt += "\n本批次集号：" + json.dumps(episodes)
        prompt += ("\n沿用本作者会话，以本批原视频完成分集三档候选，直接返回episode_body_batch。"
                   "当前集事实以当前原片为准；先前候选只是线索，已审前文优先，不能搬入后集事件。"
                   "本批及格式纠正合计最多新增6帧，不提前生成核心表。"
                   "字幕索引保留原segments位置，complete=false时才需读取未展示部分。"
                   "核对人物和关键因果后，由程序检查本批全部字数；在允许范围即提交，不反复润色或核字。"
                   "不要调用子代理，不读取其他任务。")
        prompt += ("作者正文阶段只能依据本轮已经提供的字幕索引、身份线索和原尺寸图片完成写作；"
                   "禁止运行shell、Python、ffmpeg、media_tools、transcribe或其他媒体工具，"
                   "禁止写入candidate.json、草稿脚本或临时剧情文件。"
                   "只在正文完成后进行一次简短的本批字数核对，随后立即按outputSchema返回；"
                   "不要为凑目标整数反复修改，不要用重复场景、心理猜测或未证实动作填充。")
        prompt += self.body_contract()
        prompt += "\n模板实际单元格：" + json.dumps(template["data"], ensure_ascii=False)
        # Identity preparation can lead the independently approved prefix.
        # Carry only already-confirmed prior names into a new author batch;
        # the current episode ledger and original evidence remain decisive.
        prior_names = self.identity_history(ledger, min(episodes))["names"]
        prompt += ("\n前集身份账本姓名检索索引（confirmed也是历史模型判断，姓名和身份描述可能有误；"
                   "不是本集证据，当前集原图优先，ASR与账本均需核对；未确认身份不得提升为已确认）：")
        prompt += json.dumps(prior_names, ensure_ascii=False)
        # A fresh author thread must still know names confirmed earlier in the
        # season. Include the approved prose as a compact read-only index so
        # continuity does not depend on retaining an ever-growing thread.
        compact_history = [{key: row[key] for key in ("episode", "summary", "synopsis", "content")}
                           for row in approved_history]
        prompt += "\n最近已审前文：" + json.dumps(approved_history[-2:], ensure_ascii=False)
        prompt += "\n全部前文已审正文只读索引（仅供同人名和连续性核对，不能替代本集原片证据）：" + json.dumps(compact_history, ensure_ascii=False)
        prompt += "\n完整前文文件（只读审计副本）：" + json.dumps({"file": str(history), "sha256": media.sha256(history)}, ensure_ascii=False)
        prompt += "\n本批原始证据：" + json.dumps(sources, ensure_ascii=False)
        prompt += SUBTITLE_SOURCE_NOTICE
        frame_map = {frame["file"]: {"episode": source["episode"], "timeSeconds": frame["timeSeconds"]}
                     for source in sources for frame in source["frames"]}
        frame_map.update(name_images)
        image_index = [{"image": index + 1, **frame_map[path]} if path in frame_map else
                       {"image": index + 1, "kind": "navigation", "episode": next(
                           source["episode"] for source in sources if source["overview"] == path)}
                       for index, path in enumerate(images)]
        prompt += "\n直接提供的图片顺序：" + json.dumps(image_index, ensure_ascii=False)
        if name_images:
            prompt += names.INSTRUCTION
        if any(self.tail_evidence.get(number, {}).get("locations") for number in episodes):
            prompt += tails.INSTRUCTION
        # Keep this instruction last: the shared name-evidence guidance also
        # describes optional supplemental tools for review turns, while the
        # author turn must finish from its prepared evidence in one pass.
        prompt += ("\n作者回合最终限制：不要再调用任何shell、Python、ffmpeg、media_tools、transcribe、"
                   "view_image或其他工具，也不要写candidate/草稿文件；只使用本次已传入的图片和字幕索引。"
                   "完成一次字数核对后立即按outputSchema提交，不追加探索或重复润色。")

        def validate_batch(value):
            v.conform(value, v.schema("body_batch"))
            if [row["episode"] for row in value["episodes"]] != episodes:
                raise v.InvalidOutput("本批集号必须按输入顺序完整返回，禁止重复、遗漏或改号")
            problems, invalid_body = [], False
            for row in value["episodes"]:
                try:
                    current = v.body(row, row["episode"])
                except v.InvalidOutput as error:
                    invalid_body = True
                    problems.append(f"第{row['episode']}集：{error}")
                    continue
                issues = v.length_issues(current, self.tolerance)
                # Save complete bodies before another correction turn can
                # exhaust its budget. These are pending drafts, never passes;
                # revision recovery repairs them and still runs independent
                # review. Context checkpoint writes enforce the stop fence.
                self.active()
                self.save_pending_body(current, writer_session=self.AUTHOR_SESSION,
                                       author_notes=row["notes"], issues=issues)
                problems.extend(f"第{row['episode']}集 {issue['field']}：{issue['detail']}" for issue in issues)
            self._publish_preview("分集阶段稿已保存，正在检查字数")
            if problems:
                error_type = v.InvalidOutput if invalid_body else v.InvalidBodyLength
                raise error_type("；".join(problems))

        self._publish_preview("连续整理分集大纲")
        # Keep one author session so timeout recovery and the approved history
        # remain available across batches; the prompt itself carries the
        # current batch evidence and forbids rereading unrelated material.
        author_session = self.AUTHOR_SESSION
        answer = self.ask("连续作者分集" + ",".join(map(str, episodes)), prompt, "body_batch", validate_batch,
                          session=author_session, images=images, frame_limit=author_frame_limit, timeout_recovery=True)
        for raw in answer["episodes"]:
            self.active()
            episode = raw["episode"]
            self.ctx.checkpoint(self.candidate_key(episode), {
                "classification": "unreviewed_body", "binding": self.content_binding,
                "writerSession": self.AUTHOR_SESSION, "authorSession": author_session,
                "candidate": raw, "sha256": v.digest(raw)})
            with self._workflow_lock:
                self.candidates[episode] = raw
            # The validated candidate now owns recovery until independent
            # review creates its pending state. Mask stale length feedback so
            # the next episode keeps the normal author/reviewer scheduling.
            self.finish_pending_body(episode)
            self._publish_preview(f"第{episode}集候选已生成，正在自动复核")

    def make_body(self, episode, ledger, *, existing=None, feedback=None, cycle=0, approve=True):
        if existing is not None:
            if self.joint_runtime is not None:
                self.joint_runtime.invalidate(episode, feedback or [], v.digest(existing))
            self.prepare_media(episode)
            label = f"corebody-{episode}-{cycle}"
            current = self.repair_body(existing, feedback, label)
            return self.approve_body(current, writer_session=self.AUTHOR_SESSION, feedback=feedback,
                                     repair_sessions=[label], cycle=cycle)
        raw = self.load_candidate(episode)
        if raw is None:
            self.write_batch(self.next_batch(episode), ledger)
            raw = self.candidates[episode]
        self.prepare_media(episode)
        with self._workflow_lock:
            self._note_sources[episode] = list(raw["notes"])
        current = v.body(raw, episode)
        if not approve:
            return current
        return self.approve_body(current, writer_session=self.AUTHOR_SESSION,
                                 author_notes=raw["notes"], feedback=feedback, cycle=cycle)

    def save_pending_body(self, current, *, writer_session, author_notes=None, issues=None,
                          feedback=None, repair_sessions=None):
        result = super().save_pending_body(current, writer_session=writer_session, author_notes=author_notes,
                                           issues=issues, feedback=feedback, repair_sessions=repair_sessions)
        if self.joint_runtime is not None:
            self.joint_runtime.invalidate(current["episode"], list(issues or []) + list(feedback or []),
                                          v.digest(current))
        return result

    def identity_history(self, ledger, episode):
        if self.joint_runtime is not None:
            ledger = self.joint_runtime.history(ledger)
        return super().identity_history(ledger, episode)

    def review_body(self, draft, round_number, *, author_notes=None, previous_issues=None, client=None):
        result = super().review_body(draft, round_number, author_notes=author_notes,
                                     previous_issues=previous_issues, client=client)
        if self.joint_runtime is not None:
            self.joint_runtime.invalidate(draft["episode"], result[1], v.digest(draft))
        return result

    def preview(self, current=None):
        with self._workflow_lock:
            rows = {episode: v.body(raw, episode) for episode, raw in self.candidates.items()}
            rows.update({row["episode"]: row for row in self.approved})
            if current:
                rows[current["episode"]] = current
            result = super().preview()
            result["episodes"] = deepcopy([rows[episode] for episode in sorted(rows)])
            return result
