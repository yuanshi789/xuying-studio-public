import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compact_evidence as compact
import validation as v


class CompactEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.frame = self.make_frame('original.jpg', 14.320)
        self.subtitle = self.make_subtitle('subtitle-original.json', [
            {'start': 0, 'end': 1, 'text': ''},
            {'start': 1, 'end': 2, 'text': '  原始台词保留姓名  '},
            {'start': 2, 'end': 3, 'text': '另一句实际台词'},
        ])
        self.book = v.EvidenceBook([self.subtitle], [self.frame])
        self.registry = compact.CompactEvidence(self.book, episode=1)
        self.body = {'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}

    def tearDown(self):
        self.temp.cleanup()

    def make_frame(self, name, seconds, *, episode=1, content=None):
        file = self.root / name
        file.write_bytes(content if content is not None else name.encode())
        return {'kind': 'frame', 'episode': episode, 'file': str(file),
                'sha256': hashlib.sha256(file.read_bytes()).hexdigest(),
                'timeSeconds': seconds, 'videoSha256': 'e' * 64}

    def make_subtitle(self, name, segments, *, episode=1):
        file = self.root / name
        data = {'episode': episode, 'videoSha256': 'e' * 64, 'segments': segments}
        file.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return {'kind': 'subtitle', 'episode': episode, 'file': str(file),
                'sha256': hashlib.sha256(file.read_bytes()).hexdigest(), 'data': data}

    def wire(self, refs=None):
        refs = refs if refs is not None else [
            {'id': compact.evidence_id(self.frame)},
            {'id': compact.evidence_id(self.subtitle, 1)}]
        return {'kind': 'body_review', 'passed': True, 'checks': [
            {'field': field, 'status': 'supported', 'detail': '实际原始证据支持', 'references': copy.deepcopy(refs)}
            for field in v.TARGETS], 'issues': [], 'ruleChecks': []}

    def test_round_trip_preserves_exact_source_binding_and_passes_original_review(self):
        wire = self.wire(); before = copy.deepcopy(wire)
        result = self.registry.decode_review(wire)
        frame, subtitle = result['checks'][0]['references']
        self.assertEqual(self.frame['file'], frame['file'])
        self.assertEqual(self.frame['sha256'], frame['sha256'])
        self.assertEqual(14.320, frame['timeSeconds'])
        self.assertEqual('/segments/1/text', subtitle['pointer'])
        self.assertEqual('  原始台词保留姓名  ', subtitle['quote'])
        self.assertEqual(1, subtitle['timeSeconds'])
        self.assertEqual([], v.review(result, self.body, self.book, episode=1, kind='body_review', original=True))
        self.assertEqual(before, wire)

    def test_ids_use_exact_time_and_original_segment_indices(self):
        self.assertTrue(compact.evidence_id(self.frame).endswith(':14.32'))
        for value, suffix in [(0.0, '0'), (-0.0, '0'), (100, '100'), (0.000001, '0.000001'), (14.3204, '14.3204')]:
            self.assertTrue(compact.evidence_id({**self.frame, 'timeSeconds': value}).endswith(':' + suffix))
        rows = self.registry.index()
        self.assertEqual([1, 2], [row['segmentIndex'] for row in rows if row['kind'] == 'subtitle'])
        self.assertEqual('  原始台词保留姓名  ', next(row['text'] for row in rows if row.get('segmentIndex') == 1))
        self.assertTrue(all('file' not in row and 'sha256' not in row for row in rows))
        with self.assertRaises(compact.CompactEvidenceError):
            compact.evidence_id(self.subtitle, True)

    def test_fact_issue_references_are_decoded_and_rechecked_with_current_draft(self):
        wire = self.wire()
        wire['passed'] = False
        wire['checks'][-1]['status'] = 'needs_revision'
        wire['issues'] = [{'field': 'content', 'code': 'cause', 'quote': '丙',
                           'detail': '原始画面显示的前因尚未写入正文',
                           'references': [{'id': compact.evidence_id(self.frame)}]}]
        decoded = self.registry.decode_review(wire)
        self.assertEqual(self.frame['file'], decoded['issues'][0]['references'][0]['file'])
        self.assertEqual(decoded['issues'], v.review(decoded, self.body, self.book, episode=1,
                                                    kind='body_review', original=True))
        decoded['issues'][0]['quote'] = '不属于当前正文'
        with self.assertRaises(v.InvalidOutput):
            v.review(decoded, self.body, self.book, episode=1, kind='body_review', original=True)

    def test_invalid_metadata_cannot_generate_a_plausible_id(self):
        for value in (float('nan'), float('inf'), -0.01, True, '14.32'):
            with self.subTest(value=value), self.assertRaises(compact.CompactEvidenceError):
                compact.evidence_id({**self.frame, 'timeSeconds': value})
        for field, value in [('episode', True), ('episode', 0), ('sha256', 'bad'), ('kind', 'source')]:
            with self.subTest(field=field), self.assertRaises(compact.CompactEvidenceError):
                compact.evidence_id({**self.frame, field: value})

    def test_schema_only_changes_reference_wire_shape_and_limits(self):
        canonical = v.schema('body_review')
        schema = compact.body_review_schema()
        for section in ('checks', 'issues', 'ruleChecks'):
            refs = schema['properties'][section]['items']['properties']['references']
            self.assertEqual(1, refs['minItems']); self.assertEqual(2, refs['maxItems'])
            self.assertEqual({'id'}, set(refs['items']['properties']))
        self.assertIn('file', canonical['properties']['checks']['items']['properties']['references']['items']['properties'])

    def test_nonempty_rule_checks_decode_then_original_validator_rejects_unauthorized_rules(self):
        wire = self.wire()
        reference = {'id': compact.evidence_id(self.frame)}
        wire['ruleChecks'] = [{'sheetName': '不属于原片审查的规则', 'rowNumber': 1, 'status': 'supported',
                               'detail': '未授权规则', 'references': [reference]}]
        result = self.registry.decode_review(wire)
        self.assertEqual(self.frame['file'], result['ruleChecks'][0]['references'][0]['file'])
        self.assertEqual(self.frame['sha256'], result['ruleChecks'][0]['references'][0]['sha256'])
        with self.assertRaisesRegex(v.InvalidOutput, '规则检查包含错误'):
            v.review(result, self.body, self.book, episode=1, kind='body_review', original=True)
        del wire['ruleChecks'][0]['references']
        with self.assertRaises(v.InvalidOutput):
            self.registry.decode_review(wire)

    def test_refresh_accepts_real_supplementary_frame_and_subtitle_without_new_model_call(self):
        frame = self.make_frame('supplement.jpg', 14.987)
        subtitle = self.make_subtitle('subtitle-supplement.json', [{'start': 4, 'end': 5, 'text': '补证原话'}])
        book = v.EvidenceBook([self.subtitle, subtitle], [self.frame, frame])
        self.registry.refresh(book)
        result = self.registry.decode_review(self.wire([
            {'id': compact.evidence_id(frame)},
            {'id': compact.evidence_id(subtitle, 0)}]))
        self.assertEqual([], v.review(result, self.body, book, episode=1, kind='body_review', original=True))

    def test_unknown_cross_episode_and_nearby_ids_are_rejected_without_repair(self):
        foreign = self.make_frame('other-episode.jpg', 14.320, episode=2)
        self.registry.refresh(v.EvidenceBook([self.subtitle], [self.frame, foreign]))
        for identifier in [compact.evidence_id(foreign), compact.evidence_id(self.frame) + '0',
                           compact.evidence_id({**self.frame, 'timeSeconds': 14.321}), 'frame:1:missing:0']:
            with self.subTest(identifier=identifier), self.assertRaises(compact.CompactEvidenceError):
                self.registry.decode_review(self.wire([{'id': identifier}]))

    def test_model_cannot_override_text_selected_by_an_exact_id(self):
        for quote in ('', '原始台词改掉姓名', '原始台词保留姓名'):
            wire = self.wire([{'id': compact.evidence_id(self.subtitle, 1), 'quote': quote}])
            before = copy.deepcopy(wire)
            with self.assertRaises(v.InvalidOutput):
                self.registry.decode_review(wire)
            self.assertEqual(before, wire)
        # Repeated wording in another segment never changes which original
        # segment the model selected. Location and text come from that ID.
        result = self.registry.decode_review(self.wire([{'id': compact.evidence_id(self.subtitle, 2)}]))
        reference = result['checks'][0]['references'][0]
        self.assertEqual('/segments/2/text', reference['pointer'])
        self.assertEqual('另一句实际台词', reference['quote'])
        self.assertEqual(2, reference['timeSeconds'])

    def test_decode_enforces_reference_limits_even_when_conform_does_not(self):
        single = {'id': compact.evidence_id(self.frame)}
        for refs in ([], [single] * 3):
            wire = self.wire(refs)
            v.conform(wire, compact.body_review_schema())
            with self.assertRaises(compact.CompactEvidenceError):
                self.registry.decode_review(wire)

    def test_existing_id_cannot_disappear_or_move_to_another_path(self):
        with self.assertRaises(compact.CompactEvidenceError):
            self.registry.refresh(v.EvidenceBook([self.subtitle], []))
        moved = self.make_frame('renamed.jpg', 14.320, content=Path(self.frame['file']).read_bytes())
        with self.assertRaises(compact.CompactEvidenceError):
            self.registry.refresh(v.EvidenceBook([self.subtitle], [moved]))
        # Failed refresh does not partially replace the prior valid registry.
        self.registry.decode_review(self.wire())

    def test_existing_file_cannot_change_sha_time_or_episode(self):
        for field, value in [('timeSeconds', 14.321), ('episode', 2), ('videoSha256', 'a' * 64)]:
            with self.subTest(field=field), self.assertRaises(compact.CompactEvidenceError):
                self.registry.refresh(v.EvidenceBook([self.subtitle], [{**self.frame, field: value}]))
        Path(self.frame['file']).write_bytes(b'changed')
        with self.assertRaises(compact.CompactEvidenceError):
            self.registry.refresh(self.book)
        changed = {**self.frame, 'sha256': hashlib.sha256(b'changed').hexdigest()}
        with self.assertRaises(compact.CompactEvidenceError):
            self.registry.refresh(v.EvidenceBook([self.subtitle], [changed]))

    def test_same_id_with_multiple_files_is_ambiguous(self):
        duplicate = self.make_frame('duplicate.jpg', 14.320, content=Path(self.frame['file']).read_bytes())
        with self.assertRaises(compact.CompactEvidenceError):
            compact.CompactEvidence(v.EvidenceBook([], [self.frame, duplicate]), episode=1)

    def test_sha_prefix_collision_is_rejected_even_at_different_times(self):
        other = self.make_frame('collision.jpg', 15)
        first_sha, second_sha = 'a' * 16 + '1' * 48, 'a' * 16 + '2' * 48
        records = [{**self.frame, 'sha256': first_sha}, {**other, 'sha256': second_sha}]
        def fake_hash(value):
            result = unittest.mock.Mock()
            result.hexdigest.return_value = first_sha if value == Path(self.frame['file']).read_bytes() else second_sha
            return result
        with patch.object(compact.hashlib, 'sha256', side_effect=fake_hash):
            with self.assertRaisesRegex(compact.CompactEvidenceError, '碰撞'):
                compact.CompactEvidence(v.EvidenceBook([], records), episode=1)

    def test_stale_subtitle_data_and_post_decode_file_tampering_still_fail(self):
        stale = copy.deepcopy(self.subtitle)
        stale['data']['segments'][1]['text'] = '与实际文件不符'
        with self.assertRaises(compact.CompactEvidenceError):
            compact.CompactEvidence(v.EvidenceBook([stale], [self.frame]), episode=1)
        decoded = self.registry.decode_review(self.wire())
        Path(self.subtitle['file']).write_text('{}')
        with self.assertRaises(v.InvalidOutput):
            v.review(decoded, self.body, self.book, episode=1, kind='body_review', original=True)


if __name__ == '__main__':
    unittest.main()
