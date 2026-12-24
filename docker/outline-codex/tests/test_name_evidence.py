import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
import name_evidence as names
from run_store import RunCancelled, runtime_identity


class NameEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        source = self.root / "episode.mp4"
        source.write_bytes(b"fixture source video")
        self.video = {"episode": 1, "durationSeconds": 90, "sha256": media.sha256(source),
                      "path": str(source), "sourceStat": [source.stat().st_size, source.stat().st_mtime_ns]}
        self.manifest = {"runDir": str(self.root), "sourceRoot": str(self.root), "videos": [self.video]}
        self.commands = []

        def ffmpeg(command, check):
            check()
            self.commands.append(command)
            Path(command[-1]).write_bytes(("native-frame-at-" + command[command.index("-ss") + 1]).encode())
        self.process = patch.object(media, "run_process", side_effect=ffmpeg)
        self.process.start()
        self.addCleanup(self.process.stop)

    def document(self, segments=None, suffix="full"):
        payload = {"episode": 1, "videoSha256": self.video["sha256"], "segments": segments if segments is not None else [
            {"start": 49.74, "end": 50.78, "text": "我叫林小云"}]}
        path = self.root / "evidence" / "ep-1" / f"subtitle-{suffix}.json"
        media.write_json(path, payload)
        return {"kind": "subtitle", "file": str(path), "sha256": media.sha256(path), "episode": 1, "data": payload}

    def test_real_timestamps_select_two_native_frames_without_inferring_spelling(self):
        segments = [{"start": i, "end": i + 0.5, "text": "没有姓名的对话"} for i in range(9)]
        segments.append({"start": 49.74, "end": 50.78, "text": "我叫林小云"})
        result = names.prepare(self.manifest, 1, [self.document(segments)], lambda: None)
        self.assertEqual(1, len(result))
        self.assertEqual(9, result[0]["segmentIndex"])
        self.assertEqual([49.91, 50.61], [frame["timeSeconds"] for frame in result[0]["frames"]])
        self.assertEqual("short_segment_midpoint", result[0]["locatingMethod"])
        audit = json.loads((self.root / "evidence/ep-1/name-locations.json").read_text())
        self.assertEqual(result, audit["locations"])
        self.assertNotIn("林小云", json.dumps(audit, ensure_ascii=False))
        self.assertTrue(all("-vf" not in command and "-s" not in command for command in self.commands))
        self.assertEqual(2, len(names.image_details(result)))

    def test_scans_middle_of_full_asr_beyond_truncated_prompt_index(self):
        segments = [{"start": 0, "end": 1, "text": "普通台词"} for _ in range(400)]
        segments[220] = {"start": 49.74, "end": 50.78, "text": "我叫林小云"}
        result = names.prepare(self.manifest, 1, [self.document(segments)], lambda: None)
        self.assertEqual(220, result[0]["segmentIndex"])

    def test_no_match_or_action_phrase_adds_no_frames(self):
        for text in ("我是医生", "我叫你快走", "我叫他回来", "我姓", "普通对白", "外面在下雨", "在下班路上", "在下无意冒犯", "在下告辞"):
            with self.subTest(text=text):
                self.assertEqual([], names.prepare(self.manifest, 1, [self.document([
                    {"start": 10, "end": 11, "text": text}])], lambda: None))
        self.assertEqual([], self.commands)

    def test_duplicate_asr_deduplicates_but_distinct_people_are_both_prepared(self):
        first = self.document()
        duplicate = self.document(suffix="tail")
        other = self.document([{"start": 60, "end": 62, "text": "我的名字叫苏月"}], "later")
        initial = names.prepare(self.manifest, 1, [duplicate, other, first], lambda: None)
        repeated = names.prepare(self.manifest, 1, [first, other, duplicate], lambda: None)
        self.assertEqual(initial, repeated)
        self.assertEqual(["我叫", "我的名字叫"], [item["cue"] for item in initial])
        self.assertEqual(4, len(self.commands))

    def test_multiple_introductions_including_classical_phrase_keep_native_source_binding(self):
        segments = [
            {"start": 9, "end": 11, "text": "我叫柳知夏"},
            {"start": 30, "end": 32, "text": "在下赵行舟"},
            {"start": 50, "end": 52, "text": "我的名字是陈晓"},
        ]
        result = names.prepare(self.manifest, 1, [self.document(segments)], lambda: None)
        self.assertEqual(3, len(result))
        self.assertEqual([0, 1, 2], [item["segmentIndex"] for item in result])
        self.assertEqual(6, len(self.commands))
        for item in result:
            self.assertEqual("self_introduction", item["cueKind"])
            self.assertEqual(self.video["sha256"], item["videoSha256"])
            for frame in item["frames"]:
                self.assertEqual(1, frame["episode"])
                self.assertEqual(self.video["sha256"], frame["videoSha256"])
        serialized = json.dumps(result, ensure_ascii=False)
        for answer in ("柳知夏", "赵行舟", "陈晓"):
            self.assertNotIn(answer, serialized)

    def test_setting_and_nearby_condition_promise_are_navigation_not_fact_answers(self):
        segments = [
            {"start": 9, "end": 11, "text": "北辰王朝以武为尊"},
            {"start": 20, "end": 22, "text": "如果你帮我找到卷宗"},
            {"start": 24, "end": 26, "text": "事后我保你恢复自由"},
            {"start": 70, "end": 72, "text": "只要你明天来找我"},
        ]
        result = names.prepare(self.manifest, 1, [self.document(segments)], lambda: None)
        self.assertEqual(["world_setting", "condition", "promise"], [item["cueKind"] for item in result])
        self.assertEqual([10, 21, 25], [item["frames"][0]["timeSeconds"] for item in result])
        self.assertEqual(3, len(self.commands))
        labels = list(names.image_details(result).values())
        self.assertEqual(["世界设定原字幕", "条件原字幕", "承诺原字幕"], [item["purpose"] for item in labels])
        for answer in ("北辰", "以武为尊", "找到卷宗", "恢复自由"):
            self.assertNotIn(answer, json.dumps(result, ensure_ascii=False))

    def test_many_cues_have_hard_frame_bound_and_reserve_non_name_evidence(self):
        segments = [{"start": i * 3, "end": i * 3 + 1, "text": "我叫姓名甲"} for i in range(20)]
        segments.extend([
            {"start": 61, "end": 63, "text": "这是东宁王朝"},
            {"start": 64, "end": 66, "text": "只要你带我出城"},
            {"start": 67, "end": 69, "text": "我保证帮你治伤"},
        ])
        full = self.document(segments)
        tail = self.document(segments, "duplicate")
        result = names.prepare(self.manifest, 1, [tail, full], lambda: None)
        self.assertEqual(6, len(result))
        self.assertEqual(9, len(self.commands))
        self.assertLessEqual(len(result), names.MAX_LOCATIONS)
        self.assertLessEqual(len(self.commands), names.MAX_FRAMES)
        self.assertEqual(3, sum(item["cueKind"] == "self_introduction" for item in result))
        self.assertTrue({"world_setting", "condition", "promise"}.issubset({item["cueKind"] for item in result}))
        self.assertEqual(result, names.prepare(self.manifest, 1, [full, tail], lambda: None))
        self.assertEqual(9, len(self.commands))

    def test_condition_and_promise_in_one_short_segment_share_the_registered_frame(self):
        result = names.prepare(self.manifest, 1, [self.document([
            {"start": 10, "end": 12, "text": "只要你留下我保证救他"}])], lambda: None)
        self.assertEqual(2, len(result))
        self.assertEqual(1, len(self.commands))
        self.assertEqual(result[0]["frames"], result[1]["frames"])
        self.assertEqual(1, len(names.image_details(result)))

    def test_nearby_duplicate_segments_do_not_consume_all_character_slots(self):
        result = names.prepare(self.manifest, 1, [self.document([
            {"start": 10, "end": 12, "text": "我叫赵明"},
            {"start": 10.2, "end": 12.2, "text": "我叫赵铭"},
            {"start": 25, "end": 27, "text": "在下方玉"}])], lambda: None)
        self.assertEqual(2, len(result))
        self.assertEqual([0, 2], [item["segmentIndex"] for item in result])
        self.assertEqual(4, len(self.commands))

    def test_invalid_later_document_is_checked_before_any_valid_frame_is_created(self):
        good = self.document()
        bad = self.document([{"start": 99, "end": 101, "text": "在下孙越"}], "invalid")
        with self.assertRaises(ValueError):
            names.prepare(self.manifest, 1, [good, bad], lambda: None)
        self.assertEqual([], self.commands)

    def test_explicit_setting_retained_with_spare_administrative_keyword_frame(self):
        result = names.prepare(self.manifest, 1, [self.document([
            {"start": 3, "end": 3.5, "text": "路引呢"},
            {"start": 7, "end": 10, "text": "天衡王國千百年来不曾改变"},
            {"start": 30, "end": 31, "text": "戶籍都查过了"}])], lambda: None)
        self.assertEqual(2, len(result))
        self.assertEqual(["路引", "王國"], [item["cue"] for item in result])
        self.assertEqual([3.25, 8.5], [item["frames"][0]["timeSeconds"] for item in result])

    def test_unused_slot_checks_distinct_setting_without_displacing_sparse_or_names(self):
        result = names.prepare(self.manifest, 1, [self.document([
            {"start": 1, "end": 2, "text": "大荣王朝"},
            {"start": 10, "end": 11, "text": "我叫方宵"},
            {"start": 20, "end": 28, "text": "稀疏"},
            {"start": 30, "end": 38, "text": "听不清"},
            {"start": 40, "end": 48, "text": "模糊"},
            {"start": 60, "end": 61, "text": "户籍收好了"},
            {"start": 62, "end": 63, "text": "户籍收好了"},
        ])], lambda: None)
        self.assertEqual(6, len(result))
        self.assertEqual(3, sum(item["cueKind"] == "sparse_asr" for item in result))
        self.assertEqual(1, sum(item["cueKind"] == "self_introduction" for item in result))
        self.assertEqual(["王朝", "户籍"], [item["cue"] for item in result if item["cueKind"] == "world_setting"])
        self.assertEqual(7, len(self.commands))
        self.assertNotIn("方宵", json.dumps(result, ensure_ascii=False))

    def test_sparse_asr_without_keywords_exposes_bounded_original_frames(self):
        segments = [
            {"start": 8, "end": 10, "text": "我叫舒明"},
            {"start": 20, "end": 28, "text": "不清楚"},
            {"start": 40, "end": 58, "text": "继续走吧"},
            {"start": 70, "end": 77, "text": "太安静"},
            {"start": 80, "end": 89, "text": "几个人慢慢走"},
        ]
        result = names.prepare(self.manifest, 1, [self.document(segments), self.document(segments, "tail")], lambda: None)
        sparse = [item for item in result if item["cueKind"] == "sparse_asr"]
        self.assertEqual([24, 49, 73.5], [item["frames"][0]["timeSeconds"] for item in sparse])
        self.assertTrue(all(item["locatingMethod"] == "sparse_segment_midpoint" for item in sparse))
        self.assertEqual(5, len(self.commands))
        self.assertNotIn("继续走吧", json.dumps(result, ensure_ascii=False))

    def test_sparse_segments_share_total_location_budget_with_explicit_cues(self):
        segments = [
            {"start": 1, "end": 2, "text": "我叫方宵"},
            {"start": 10, "end": 11, "text": "在下雪灵"},
            {"start": 20, "end": 21, "text": "我的名字是赵羽"},
            {"start": 30, "end": 31, "text": "此处是大荣王朝"},
            {"start": 40, "end": 41, "text": "若是你找到他"},
            {"start": 43, "end": 44, "text": "我保你功成名就"},
            {"start": 60, "end": 80, "text": "模糊"},
        ]
        result = names.prepare(self.manifest, 1, [self.document(segments)], lambda: None)
        self.assertEqual(names.MAX_LOCATIONS, len(result))
        self.assertEqual(names.MAX_FRAMES, len(self.commands))
        self.assertNotIn("sparse_asr", [item["cueKind"] for item in result])

    def test_empty_long_segments_remain_navigation_and_obey_other_video_duration(self):
        self.video["durationSeconds"] = 240.001
        result = names.prepare(self.manifest, 1, [self.document([
            {"start": 5, "end": 25, "text": ""},
            {"start": 230, "end": 240.001, "text": " \n "},
            {"start": 100, "end": 108, "text": "今天大家应该把全部材料准备好以后再开始工作"}])], lambda: None)
        self.assertEqual(2, len(result))
        self.assertTrue(all(item["cueKind"] == "sparse_asr" for item in result))
        self.assertEqual([15, 235], [item["frames"][0]["timeSeconds"] for item in result])
        self.assertTrue(all(frame["timeSeconds"] < 240.001 for item in result for frame in item["frames"]))
        self.assertEqual([(5, 25), (230, 240.001)], [(item["segmentStart"], item["segmentEnd"]) for item in result])

    def test_overlapping_sparse_full_and_tail_do_not_consume_both_slots(self):
        first = self.document([
            {"start": 10, "end": 30, "text": "很安静"},
            {"start": 40, "end": 50, "text": "没听清"}])
        overlap = self.document([{"start": 10.2, "end": 30.2, "text": ""}], "tail")
        result = names.prepare(self.manifest, 1, [first, overlap], lambda: None)
        self.assertEqual([20.2, 45], [item["frames"][0]["timeSeconds"] for item in result])
        self.assertEqual(2, len(self.commands))

    def test_long_segment_uses_labelled_estimate_and_never_expands_scan(self):
        text = "这是之前的事情" * 30 + "我叫林小云" + "后面继续说话" * 30
        result = names.prepare(self.manifest, 1, [self.document([
            {"start": 5, "end": 85, "text": text}])], lambda: None)
        self.assertEqual("long_segment_proportional_estimate", result[0]["locatingMethod"])
        self.assertEqual(text.index("我叫"), result[0]["cueStart"])
        self.assertEqual(2, len(result[0]["frames"]))
        self.assertTrue(all(5 <= frame["timeSeconds"] < 85 for frame in result[0]["frames"]))

    def test_near_video_end_stays_before_last_millisecond(self):
        result = names.prepare(self.manifest, 1, [self.document([
            {"start": 89.99, "end": 90, "text": "我叫苏月"}])], lambda: None)
        self.assertTrue(all(89.99 <= frame["timeSeconds"] < 90 for frame in result[0]["frames"]))
        self.assertLessEqual(len(self.commands), 2)

    def test_wrong_episode_video_sha_file_sha_payload_and_time_fail_before_extraction(self):
        for invalid in ("episode", "video", "sha", "data", "time", "nan"):
            with self.subTest(invalid=invalid):
                document = self.document()
                if invalid == "episode":
                    document["episode"] = 2
                elif invalid == "sha":
                    document["sha256"] = "0" * 64
                elif invalid == "data":
                    document["data"]["segments"][0]["text"] = "modified"
                else:
                    if invalid == "video":
                        document["data"]["videoSha256"] = "0" * 64
                    else:
                        document["data"]["segments"][0]["end"] = 100 if invalid == "time" else float("nan")
                    Path(document["file"]).write_text(json.dumps(document["data"]))
                    document["sha256"] = media.sha256(Path(document["file"]))
                with self.assertRaises(ValueError):
                    names.prepare(self.manifest, 1, [document], lambda: None)
        self.assertEqual([], self.commands)

    def test_tampered_frame_cache_is_rejected_instead_of_rehashed(self):
        document = self.document()
        result = names.prepare(self.manifest, 1, [document], lambda: None)
        Path(result[0]["frames"][0]["file"]).write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            names.prepare(self.manifest, 1, [document], lambda: None)
        self.assertEqual(2, len(self.commands))

    def test_interrupted_unregistered_jpeg_is_rebuilt_and_then_reused(self):
        document = self.document()
        target = self.root / "evidence/ep-1" / f"frame-49910-{self.video['sha256'][:12]}.jpg"
        target.write_bytes(b"orphan left between ffmpeg and sidecar registration")
        source_before = Path(self.video["path"]).read_bytes()
        result = names.prepare(self.manifest, 1, [document], lambda: None)
        self.assertEqual(2, len(self.commands))
        self.assertEqual(b"native-frame-at-49.91", target.read_bytes())
        self.assertTrue(target.with_suffix(".json").is_file())
        self.assertEqual(source_before, Path(self.video["path"]).read_bytes())
        self.assertEqual(result, names.prepare(self.manifest, 1, [document], lambda: None))
        self.assertEqual(2, len(self.commands))

    def test_orphan_rebuild_rejects_symlink_without_touching_target_or_source(self):
        document = self.document()
        target = self.root / "evidence/ep-1" / f"frame-49910-{self.video['sha256'][:12]}.jpg"
        target.symlink_to(self.video["path"])
        source_before = Path(self.video["path"]).read_bytes()
        with self.assertRaisesRegex(ValueError, "路径或登记不一致"):
            names.prepare(self.manifest, 1, [document], lambda: None)
        self.assertTrue(target.is_symlink())
        self.assertEqual(source_before, Path(self.video["path"]).read_bytes())
        self.assertEqual([], self.commands)

    def test_stop_fence_prevents_following_frame_and_audit(self):
        document = self.document()
        def check():
            if self.commands:
                raise RunCancelled("stopped")
        with self.assertRaises(RunCancelled):
            names.prepare(self.manifest, 1, [document], check)
        self.assertEqual(1, len(self.commands))
        self.assertFalse((self.root / "evidence/ep-1/name-locations.json").exists())

    def test_runtime_identity_binds_name_and_image_packing_code(self):
        sources = runtime_identity()["runtimeSources"]
        self.assertIn("name_evidence.py", sources)
        self.assertIn("prebuilt_evidence.py", sources)


if __name__ == "__main__":
    unittest.main()
