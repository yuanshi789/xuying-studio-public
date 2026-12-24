import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
import validation as v
from compact_evidence import evidence_id
from core_evidence import CoreEvidence, CoreEvidenceError, core_review_schema
from run_store import runtime_identity
from test_workflow import Context, Client, frame_record
from workflow import Workflow


class CoreEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.approved = [dict(episode=n, summary=f'简介{n}', synopsis=f'梗概{n}', content=f'已审正文{n}') for n in (9, 10)]
        self.docs = []
        self.approved_doc = self.document('approved', 'approved', {'episodes': self.approved})
        self.source_doc = self.document('source', 'source', {'kind': 'original', 'episodes': [
            dict(episode=n, summary=f'原始简介{n}', synopsis=f'原始梗概{n}', content=f'原始正文{n}', notes='不能作为事实')
            for n in (7, 9, 10)], 'events': ['旧核心事件不能注册']})
        self.rule_doc = self.document('rules', 'rule', [
            {'sheetName': '规则', 'rowNumber': 1, 'cells': ['备注', '不是内容']},
            {'sheetName': '规则', 'rowNumber': 9, 'cells': ['', '原始人物→替换人物九', '第二个完整规则单元格']},
            {'sheetName': '规则', 'rowNumber': 10, 'cells': ['规则十', '']},
            {'sheetName': '规则', 'rowNumber': 11, 'cells': ['本轮不适用规则']}])
        self.required = [dict(sheetName='规则', rowNumber=n, type='rule', episodes=[n], confidence='clear', reason='真实集号')
                         for n in (9, 10)]
        self.frames = []
        self.book = v.EvidenceBook(self.docs, [])
        self.registry = self.make_registry()
        self.draft = {'kind': 'core_tables', 'events': [
            {'id': 1, 'event': '核心事件', 'episodes': '9-10', 'characters': '人物', 'description': '因果', 'result': '结果'}],
            'characters': [{'id': 1, 'name': '人物', 'identity': '身份', 'traits': '', 'arc': '变化', 'outcome': '结局'}], 'notes': []}

    def tearDown(self):
        self.temp.cleanup()

    def document(self, name, kind, data, **metadata):
        file = self.root / (name + '.json')
        media.write_json(file, data)
        result = dict(kind=kind, file=str(file), sha256=media.sha256(file), data=copy.deepcopy(data), **metadata)
        self.docs.append(result)
        return result

    def make_registry(self, *, original=False, binding=None, required_rules=None):
        return CoreEvidence(v.EvidenceBook(self.docs, self.frames), approved_file=self.approved_doc['file'],
            approved=self.approved, episodes=[9, 10],
            required_rules=[] if original else self.required if required_rules is None else required_rules,
            binding=binding or {'session': 'core-review-0-0', 'coreSha256': 'a' * 64}, original=original,
            source_file=None if original else self.source_doc['file'], rule_file=None if original else self.rule_doc['file'])

    def identifier(self, kind, episode=9, field='content'):
        return next(row['id'] for row in self.registry.index() if row['kind'] == kind
                    and row['episode'] == episode and (kind == 'rule' or row.get('field') == field))

    def wire(self, *, original=False):
        approved = {'id': self.identifier('approved')}
        result = {'kind': 'core_review', 'passed': True, 'checks': {
            field: {'status': 'supported', 'detail': '事实核验', 'references': [approved]}
            for field in ('events', 'characters', 'notes')}, 'ruleChecks': [], 'issues': [], 'bodyIssues': []}
        if not original:
            rule = {'id': self.identifier('rule')}
            result['checks']['mapping'] = {'status': 'supported', 'detail': '范围', 'references': [rule]}
            result['ruleChecks'] = [{'sheetName': '规则', 'rowNumber': n, 'status': 'supported', 'detail': '逐行核对',
                'references': [{'id': self.identifier('rule', n)}]} for n in (9, 10)]
        return result

    def body_issue(self, wire, identifier, episode=9):
        wire['passed'] = False
        wire['bodyIssues'] = [{'episode': episode, 'field': 'content', 'code': 'attribution', 'quote': f'已审正文{episode}',
            'detail': '原始证据与正文归属不符', 'references': [{'id': identifier}]}]
        return wire

    def validate(self, wire, *, original=False):
        self.book = v.EvidenceBook(self.docs, self.frames)
        self.registry.refresh(self.book)
        result = self.registry.decode_review(wire)
        v.review(result, self.draft, self.book, episode=None, kind='core_review', required_rules=[] if original else self.required,
                 original=original, approved=self.approved)
        return result

    def test_exact_metadata_and_complete_text_are_restored_without_mutating_wire(self):
        wire = self.body_issue(self.wire(), self.identifier('source'))
        saved = copy.deepcopy(wire)
        canonical = self.validate(wire)
        self.assertEqual(saved, wire)
        ref = canonical['bodyIssues'][0]['references'][0]
        self.assertEqual({'kind': 'source', 'file': self.source_doc['file'], 'sha256': self.source_doc['sha256'],
            'episode': 9, 'timeSeconds': 0, 'pointer': '/episodes/1/content', 'quote': '原始正文9'}, ref)
        approved = canonical['checks'][0]['references'][0]
        self.assertEqual('/episodes/0/content', approved['pointer'])
        self.assertEqual('已审正文9', approved['quote'])
        rule = canonical['ruleChecks'][0]['references'][0]
        self.assertEqual('/1/cells/1', rule['pointer'])
        self.assertEqual('原始人物→替换人物九', rule['quote'])
        expected = copy.deepcopy(wire)
        expected['checks'] = [{'field': field, **check} for field, check in wire['checks'].items()]
        for section in ('checks', 'issues', 'ruleChecks', 'bodyIssues'):
            self.assertEqual([{k: x for k, x in i.items() if k != 'references'} for i in expected[section]],
                             [{k: x for k, x in i.items() if k != 'references'} for i in canonical[section]])

    def test_index_only_registers_selected_body_fields_and_real_applicable_cells(self):
        rows = self.registry.index()
        self.assertEqual(15, len(rows))
        self.assertFalse(any(row['episode'] == 7 or row.get('rowNumber') in (1, 11) or row.get('field') == 'notes' for row in rows))
        self.assertTrue(all(row['textOmitted'] and 'text' not in row for row in rows if row['kind'] == 'source'))
        self.assertTrue(all(row['text'] for row in rows if row['kind'] != 'source'))

    def test_reference_count_one_through_twelve_is_preserved(self):
        wire = self.wire()
        for count in (1, 12):
            wire['checks']['events']['references'] *= count
            self.assertEqual(count, len(self.validate(wire)['checks'][0]['references']))

    def test_zero_and_thirteen_references_fail_for_every_section(self):
        for section in ('checks', 'issues', 'ruleChecks', 'bodyIssues'):
            for count in (0, 13):
                with self.subTest(section=section, count=count):
                    wire = self.body_issue(self.wire(), self.identifier('source'))
                    wire['issues'] = [{'field': 'events', 'code': 'unsupported', 'quote': '核心事件', 'detail': '事实错误',
                                       'references': [{'id': self.identifier('approved')}]}]
                    item = wire[section]['events'] if section == 'checks' else wire[section][0]
                    item['references'] = item['references'] * count
                    with self.assertRaisesRegex(CoreEvidenceError, '1至12'):
                        self.registry.decode_review(wire)

    def test_stale_round_unknown_id_and_model_written_metadata_fail(self):
        wire = self.wire()
        registry = self.make_registry(binding={'session': 'core-review-0-1', 'coreSha256': 'a' * 64})
        with self.assertRaisesRegex(CoreEvidenceError, '未知、过期'):
            registry.decode_review(wire)
        wire['checks']['events']['references'][0]['id'] = 'invented'
        with self.assertRaises(CoreEvidenceError):
            self.registry.decode_review(wire)
        wire = self.wire()
        wire['checks']['events']['references'][0]['quote'] = '模型抄写'
        with self.assertRaises(v.InvalidOutput):
            self.registry.decode_review(wire)

    def test_body_issues_reject_cross_episode_source_rule_and_approved(self):
        for kind in ('source', 'rule', 'approved'):
            with self.subTest(kind=kind), self.assertRaisesRegex(CoreEvidenceError, '该集原始依据'):
                self.registry.decode_review(self.body_issue(self.wire(), self.identifier(kind, 10)))

    def test_mapping_check_cannot_use_approved_and_missing_rule_check_remains_invalid(self):
        wire = self.wire()
        wire['checks']['mapping']['references'] = [{'id': self.identifier('approved')}]
        with self.assertRaises(v.InvalidOutput):
            self.validate(wire)
        wire = self.wire(); wire['ruleChecks'].pop()
        with self.assertRaisesRegex(v.InvalidOutput, '遗漏'):
            self.validate(wire)

    def test_changed_file_and_changed_index_data_are_rejected(self):
        self.docs[0]['data']['episodes'][0]['content'] = '篡改索引'
        with self.assertRaisesRegex(ValueError, '实际文件内容不一致'):
            self.registry.refresh(v.EvidenceBook(self.docs, []))
        file = Path(self.approved_doc['file'])
        file.write_bytes(file.read_bytes() + b'\n')
        with self.assertRaisesRegex(CoreEvidenceError, '文件改变'):
            self.registry.decode_review(self.wire())

    def test_actual_finding_quote_and_pass_flag_are_not_repaired(self):
        wire = self.body_issue(self.wire(), self.identifier('source'))
        wire['bodyIssues'][0]['quote'] = '不存在于当前已审正文'
        with self.assertRaisesRegex(v.InvalidOutput, '正文引文不属于'):
            self.validate(wire)
        wire = self.body_issue(self.wire(), self.identifier('source')); wire['passed'] = True
        with self.assertRaisesRegex(v.InvalidOutput, '通过结论与问题不一致'):
            self.validate(wire)

    def frame(self, episode, suffix='initial'):
        file = self.root / f'frame-{episode}-{suffix}.jpg'; file.write_bytes(f'frame{episode}{suffix}'.encode())
        row = dict(kind='frame', episode=episode, file=str(file), sha256=media.sha256(file), timeSeconds=1.25, videoSha256='b' * 64)
        self.frames.append(row)
        return row

    def test_original_body_issues_can_use_dynamic_frame_and_full_new_subtitle(self):
        self.registry = self.make_registry(original=True)
        frame = self.frame(9, 'supplement')
        wire = self.body_issue(self.wire(original=True), self.registry.media_prefix + evidence_id(frame))
        self.assertEqual('frame', self.validate(wire, original=True)['bodyIssues'][0]['references'][0]['kind'])
        subtitle = self.document('new-subtitle', 'subtitle', {'segments': [
            {'start': 0, 'end': 1, 'text': ''}, {'start': 2, 'end': 4, 'text': '新增转写完整原文不截断'}]}, episode=9)
        wire = self.body_issue(self.wire(original=True), self.registry.media_prefix + evidence_id(subtitle, 1))
        ref = self.validate(wire, original=True)['bodyIssues'][0]['references'][0]
        self.assertEqual('/segments/1/text', ref['pointer'])
        self.assertEqual('新增转写完整原文不截断', ref['quote'])

    def test_original_media_rejects_cross_episode_type_and_stale_prefix(self):
        frame = self.frame(10)
        self.registry = self.make_registry(original=True)
        wire = self.body_issue(self.wire(original=True), self.registry.media_prefix + evidence_id(frame))
        with self.assertRaisesRegex(ValueError, '其他集|未被登记'):
            self.validate(wire, original=True)
        wire = self.wire(original=True)
        wire['checks']['events']['references'] = [{'id': self.registry.media_prefix + evidence_id(frame)}]
        with self.assertRaisesRegex(CoreEvidenceError, '只用于原文正文问题'):
            self.registry.decode_review(wire)
        wire = self.body_issue(self.wire(original=True), 'm:old-round:' + evidence_id(frame), episode=10)
        with self.assertRaises(CoreEvidenceError):
            self.registry.decode_review(wire)

    def test_original_media_cannot_be_deleted_or_rebound_during_supplement(self):
        frame = self.frame(9)
        self.registry = self.make_registry(original=True)
        self.frames = []
        wire = self.body_issue(self.wire(original=True), self.registry.media_prefix + evidence_id(frame))
        with self.assertRaisesRegex(ValueError, '缺失|改变'):
            self.validate(wire, original=True)

    def test_runtime_manifest_covers_adapter_source(self):
        original = runtime_identity()
        self.assertIn('core_evidence.py', original['runtimeSources'])
        reader = Path.read_bytes
        with patch.object(Path, 'read_bytes', lambda path: reader(path) + (b'\n' if path.name == 'core_evidence.py' else b'')):
            self.assertNotEqual(original['runtimeFingerprint'], runtime_identity()['runtimeFingerprint'])

    def test_named_schema_has_exact_required_fields_and_never_accepts_legacy_array(self):
        self.assertEqual('object', core_review_schema()['properties']['checks']['type'])
        for fields in (('events', 'characters', 'notes'), ('events', 'characters', 'notes', 'mapping')):
            checks = core_review_schema(required_fields=fields)['properties']['checks']
            self.assertEqual('object', checks['type'])
            self.assertEqual(list(fields), checks['required'])
            self.assertFalse(checks['additionalProperties'])
            for item in checks['properties'].values():
                self.assertEqual(['status', 'detail', 'references'], item['required'])
                self.assertFalse(item['additionalProperties'])
                self.assertEqual({'type': 'object', 'properties': {'id': v.TEXT}, 'required': ['id'],
                                  'additionalProperties': False}, item['properties']['references']['items'])
        for fields in ([], ['events'], ['events', 'characters', 'notes', 'notes'],
                       ['events', 'characters', 'notes', 'unexpected'], 'events', None):
            with self.subTest(fields=fields), self.assertRaises(CoreEvidenceError):
                core_review_schema(required_fields=fields)
        wire = self.wire()
        wire['checks'] = [{'field': field, **check} for field, check in wire['checks'].items()]
        with self.assertRaises(v.InvalidOutput):
            self.registry.decode_review(wire)

    def test_named_checks_reject_missing_extra_and_wrong_types(self):
        valid = self.wire()
        invalid = []
        for field in self.registry.required_fields:
            value = copy.deepcopy(valid); value['checks'].pop(field); invalid.append(value)
        value = copy.deepcopy(valid); value['checks']['unexpected'] = value['checks']['events']; invalid.append(value)
        for checks in ([], 'events', None, 1):
            value = copy.deepcopy(valid); value['checks'] = checks; invalid.append(value)
        for check in ([], None, 'supported'):
            value = copy.deepcopy(valid); value['checks']['events'] = check; invalid.append(value)
        for field, bad in (('status', False), ('status', 'failed'), ('detail', []), ('references', {})):
            value = copy.deepcopy(valid); value['checks']['events'][field] = bad; invalid.append(value)
        for field in ('status', 'detail', 'references'):
            value = copy.deepcopy(valid); value['checks']['events'].pop(field); invalid.append(value)
        value = copy.deepcopy(valid); value['checks']['events']['field'] = 'characters'; invalid.append(value)
        for index, wire in enumerate(invalid):
            with self.subTest(index=index), self.assertRaises(v.InvalidOutput):
                self.registry.decode_review(wire)

    def test_real_row_level_check_shape_is_rejected_without_aggregating_findings(self):
        wire = self.wire()
        check = wire['checks']['events']
        wire['checks'] = [{'field': f'{field}[{index}]', **check}
                          for field, count in (('characters', 6), ('events', 5), ('notes', 3))
                          for index in range(count)] + [{'field': 'mapping', **wire['checks']['mapping']}]
        self.assertEqual(15, len(wire['checks']))
        saved = copy.deepcopy(wire)
        with self.assertRaises(v.InvalidOutput):
            self.registry.decode_review(wire)
        self.assertEqual(saved, wire)
        wire['checks'] = {item['field']: {key: value for key, value in item.items() if key != 'field'}
                          for item in wire['checks']}
        with self.assertRaises(v.InvalidOutput):
            self.registry.decode_review(wire)

    def test_named_decoder_only_restores_fields_and_exact_selected_references(self):
        wire = self.body_issue(self.wire(), self.identifier('source'))
        wire['checks']['events']['status'] = 'needs_revision'
        wire['issues'] = [{'field': 'events', 'code': 'unsupported', 'quote': '核心事件',
            'detail': '原独审的具体因果问题', 'references': [{'id': self.identifier('approved')}]}]
        wire['checks'] = dict(reversed(list(wire['checks'].items())))
        saved = copy.deepcopy(wire)
        actual = self.validate(wire)
        self.assertEqual(saved, wire)
        self.assertFalse(actual['passed'])
        self.assertEqual(['events', 'characters', 'notes', 'mapping'], [check['field'] for check in actual['checks']])
        self.assertEqual('needs_revision', actual['checks'][0]['status'])
        self.assertEqual('原独审的具体因果问题', actual['issues'][0]['detail'])
        expected = copy.deepcopy(saved)
        expected['checks'] = [{'field': field, **saved['checks'][field]} for field in self.registry.required_fields]
        for section in ('checks', 'issues', 'ruleChecks', 'bodyIssues'):
            for before, after in zip(expected[section], actual[section]):
                self.assertEqual({key: value for key, value in before.items() if key != 'references'},
                                 {key: value for key, value in after.items() if key != 'references'})
        self.assertEqual('已审正文9', actual['issues'][0]['references'][0]['quote'])
        self.assertEqual('原始正文9', actual['bodyIssues'][0]['references'][0]['quote'])

    def test_named_checks_keep_failed_and_inconsistent_verdicts_unapproved(self):
        wire = self.wire(); wire['passed'] = False
        self.assertFalse(self.registry.decode_review(wire)['passed'])
        with self.assertRaisesRegex(v.InvalidOutput, '通过结论与问题不一致'):
            self.validate(wire)
        wire = self.wire(); wire['checks']['events']['status'] = 'needs_revision'
        self.assertEqual('needs_revision', self.registry.decode_review(wire)['checks'][0]['status'])
        with self.assertRaisesRegex(v.InvalidOutput, '字段结论与问题定位不一致'):
            self.validate(wire)
        wire['issues'] = [{'field': 'events', 'code': 'unsupported', 'quote': '核心事件', 'detail': '必须保留的问题',
                           'references': [{'id': self.identifier('approved')}]}]
        decoded = self.registry.decode_review(wire)
        self.assertTrue(decoded['passed'])
        self.assertEqual('必须保留的问题', decoded['issues'][0]['detail'])
        with self.assertRaisesRegex(v.InvalidOutput, '通过结论与问题不一致'):
            self.validate(wire)
        wire = self.body_issue(self.wire(), self.identifier('source')); wire['passed'] = True
        with self.assertRaisesRegex(v.InvalidOutput, '通过结论与问题不一致'):
            self.validate(wire)

    def test_named_mapping_is_required_only_for_replacement_with_applicable_rules(self):
        for original in (True, False):
            self.registry = self.make_registry(original=original, required_rules=[])
            self.assertEqual(('events', 'characters', 'notes'), self.registry.required_fields)
            wire = self.wire(original=True)
            canonical = self.registry.decode_review(wire)
            self.assertEqual([], v.review(canonical, self.draft, self.book, episode=None, kind='core_review',
                                        required_rules=[], original=original, approved=self.approved))
            wire['checks']['mapping'] = copy.deepcopy(wire['checks']['events'])
            with self.assertRaises(v.InvalidOutput):
                self.registry.decode_review(wire)
        self.registry = self.make_registry()
        self.assertEqual(('events', 'characters', 'notes', 'mapping'), self.registry.required_fields)
        self.validate(self.wire())
        wire = self.wire(); wire['checks'].pop('mapping')
        with self.assertRaises(v.InvalidOutput):
            self.registry.decode_review(wire)

    def test_named_protocol_keeps_evidence_scope_and_rule_review_gates(self):
        for field, kind in (('events', 'source'), ('mapping', 'approved')):
            wire = self.wire(); wire['checks'][field]['references'] = [{'id': self.identifier(kind)}]
            with self.subTest(field=field), self.assertRaises(v.InvalidOutput):
                self.validate(wire)
        wire = self.wire(); wire['ruleChecks'].pop()
        with self.assertRaisesRegex(v.InvalidOutput, '遗漏'):
            self.validate(wire)
        wire = self.wire(); wire['checks']['events']['references'][0]['id'] = 'invented'
        with self.assertRaises(CoreEvidenceError):
            self.registry.decode_review(wire)
        wire = self.body_issue(self.wire(), self.identifier('source', 10))
        with self.assertRaises(CoreEvidenceError):
            self.registry.decode_review(wire)
        wire = self.body_issue(self.wire(), self.identifier('source'))
        wire['bodyIssues'][0]['quote'] = '不属于当前正文的引文'
        with self.assertRaisesRegex(v.InvalidOutput, '正文引文不属于'):
            self.validate(wire)


class CoreReviewIntegrationTests(unittest.TestCase):
    def test_four_substantive_issues_enter_normal_repair_then_independent_review(self):
        with tempfile.TemporaryDirectory() as temp:
            ctx = Context(Path(temp)); frame = frame_record(ctx); client = Client(ctx, frame)
            workflow = Workflow(ctx, client)
            workflow.manifest['videos'] = [{'episode': 1, 'durationSeconds': 12,
                                            'path': 'fixture.mp4', 'sha256': 'b' * 64}]
            workflow.approved = [{'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}]
            original = copy.deepcopy(workflow.approved)
            workflow.passes = [{'episode': 1, 'passed': True, 'sequence': 1}]
            workflow.usage['sequence'] = 1
            ask = client.ask

            def respond(prompt, images, output_schema, session, timeout_seconds):
                if session == 'core-repair-0-1':
                    client.calls.append((session, prompt))
                    issues, _ = json.JSONDecoder().raw_decode(prompt.split('\n独审原始问题与依据：', 1)[1])
                    self.assertEqual(4, len(issues))
                    self.assertTrue(all(i['references'][0]['quote'] == '丙' * 500 for i in issues))
                    self.assertTrue(all(i['references'][0]['kind'] == 'approved' for i in issues))
                    return {'kind': 'core_patch', 'baseSha256': output_schema['properties']['baseSha256']['const'],
                            'patches': [{'op': 'set_cell', 'table': 'events', 'rowId': 1, 'column': 'description',
                                         'value': '四项问题由独立作者修订'}]}
                result = ask(prompt, images, output_schema, session, timeout_seconds)
                if session == 'core-review-0-0':
                    result['passed'] = False; result['checks']['events']['status'] = 'needs_revision'
                    result['issues'] = [{'field': 'events', 'code': 'unsupported', 'quote': '按已审内容归并',
                        'detail': f'独审事实问题{n}', 'references': copy.deepcopy(result['checks']['events']['references']),
                        'targets': [{'op': 'set_cell', 'table': 'events', 'rowId': 1, 'column': 'description'}]} for n in range(4)]
                return result

            client.ask = respond
            result, receipt = workflow.make_core([1])
            self.assertEqual(['core-author-0', 'core-review-0-0', 'core-repair-0-1', 'core-review-0-1'],
                             [session for session, _ in client.calls])
            self.assertEqual(original, workflow.approved)
            self.assertTrue(receipt['reviewPassed'])
            self.assertEqual('四项问题由独立作者修订', result['events'][0]['description'])


if __name__ == '__main__':
    unittest.main()
