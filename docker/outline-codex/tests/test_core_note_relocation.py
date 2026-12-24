import copy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validation as v
from workflow import Workflow
from test_workflow import Context, Client, frame_record


class CoreNoteRelocationTests(unittest.TestCase):
    def setUp(self):
        self.before = {'kind': 'core_tables', 'events': [{'id': 1, 'event': '冲突', 'episodes': '第1集',
            'characters': '角色', 'description': '已知行动', 'result': '已知结果'}],
            'characters': [{'id': 1, 'name': '角色', 'identity': '身份', 'traits': '附加说明',
                            'arc': '已知经历', 'outcome': '已知结局'}], 'notes': ['已有备注']}
        self.issues = [{'field': 'characters', 'code': 'note_in_content'}]
        self.changed = copy.deepcopy(self.before)
        self.changed['characters'][0]['traits'] = ''
        self.changed['notes'].append('附加说明')

    def test_relocation_can_append_notes_without_rewriting_prior_notes(self):
        result = v.core_repair(self.changed, self.before, self.issues, [1])
        self.assertEqual(['已有备注', '附加说明'], result['notes'])
        self.assertEqual(['已有备注'], self.before['notes'])

    def test_non_commentary_issue_does_not_authorize_notes(self):
        with self.assertRaisesRegex(v.InvalidOutput, '未授权字段'):
            v.core_repair(self.changed, self.before, [{'field': 'characters', 'code': 'identity'}], [1])

    def test_relocation_cannot_change_an_unrelated_core_table(self):
        self.changed['events'][0]['result'] = '未经授权的新结果'
        with self.assertRaisesRegex(v.InvalidOutput, '未授权字段'):
            v.core_repair(self.changed, self.before, self.issues, [1])

    def test_relocation_cannot_delete_or_modify_existing_notes(self):
        for notes in [[], ['附加说明'], ['改写旧备注', '附加说明']]:
            self.changed['notes'] = notes
            with self.subTest(notes=notes), self.assertRaisesRegex(v.InvalidOutput, '只可追加'):
                v.core_repair(self.changed, self.before, self.issues, [1])

    def test_explicit_note_issue_still_authorizes_repair_of_existing_notes(self):
        self.changed['notes'] = ['独审要求修正的备注']
        v.core_repair(self.changed, self.before, self.issues + [{'field': 'notes', 'code': 'unsupported'}], [1])

    def test_relocation_does_not_bypass_core_schema_or_episode_validation(self):
        self.changed['characters'][0]['outcome'] = ''
        with self.assertRaisesRegex(v.InvalidOutput, '必要内容为空'):
            v.core_repair(self.changed, self.before, self.issues, [1])

    def test_workflow_accepts_one_relocation_then_requires_independent_review(self):
        with tempfile.TemporaryDirectory() as temporary:
            context = Context(Path(temporary))
            client = Client(context, frame_record(context))
            workflow = Workflow(context, client)
            workflow.manifest['videos'] = [{'episode': 1, 'sha256': 'b' * 64, 'durationSeconds': 12}]
            body = {'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}
            workflow.approved = [body]
            workflow.passes = [{'sequence': 1, 'passed': True}]
            workflow.usage['sequence'] = 1
            original = client.ask

            def respond(prompt, images, output_schema, session, timeout_seconds):
                if session == 'core-repair-0-1':
                    client.calls.append((session, prompt))
                    self.assertIn('只追加本轮移出的说明', prompt)
                    return {'kind': 'core_patch', 'baseSha256': output_schema['properties']['baseSha256']['const'],
                            'patches': [{'op': 'set_cell', 'table': 'characters', 'rowId': 1, 'column': 'traits', 'value': ''},
                                        {'op': 'append_note', 'table': 'notes', 'rowId': 2, 'column': 'text', 'value': '迁移说明'}]}
                result = original(prompt, images, output_schema, session, timeout_seconds)
                if session == 'core-author-0':
                    result['characters'][0]['traits'] = '附加说明'
                if session == 'core-review-0-0':
                    result['passed'] = False
                    result['checks']['characters']['status'] = 'needs_revision'
                    result['issues'] = [{'field': 'characters', 'code': 'note_in_content', 'quote': '附加说明',
                        'detail': '将核验说明移到备注', 'references': copy.deepcopy(result['checks']['characters']['references']),
                        'targets': [{'op': 'set_cell', 'table': 'characters', 'rowId': 1, 'column': 'traits'},
                                    {'op': 'append_note', 'table': 'notes', 'rowId': 2, 'column': 'text'}]}]
                if session == 'core-review-0-1':
                    self.assertIn('迁移说明', prompt)
                return result

            client.ask = respond
            core, receipt = workflow.make_core([1])
            self.assertEqual(['core-author-0', 'core-review-0-0', 'core-repair-0-1', 'core-review-0-1'],
                             [session for session, _ in client.calls])
            self.assertEqual(['reviewed note', '迁移说明'], core['notes'])
            self.assertEqual([body], workflow.approved)
            self.assertEqual('core-review-0-1', receipt['reviewSession'])
            self.assertTrue(receipt['reviewPassed'])
            self.assertEqual(1, len(receipt['repairPatches']))
            self.assertEqual('core-repair-0-1', receipt['repairPatches'][0]['repairSession'])
            self.assertEqual(['traits', 'text'], [row['column'] for row in receipt['repairPatches'][0]['targets']])
            self.assertEqual('变化', core['characters'][0]['arc'])
            self.assertEqual('本集结果', core['events'][0]['result'])


if __name__ == '__main__':
    unittest.main()
