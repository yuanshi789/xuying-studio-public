"""Actual request instructions agree with strict nullable transport fields."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import direct_review_transport as transport
import native_cast_index as cast
import source_field_repair as repair
import source_risk_checks as risk
import strict_output_schema as wire
import timed_native_evidence as timed
import validation as v
import test_direct_strict_schema_transport as http_fixture
import test_source_field_repair as source_fixture

MARKER = '[STRICT_OPTIONAL_NULL_WIRE_V1]'


def paths(prompt):
    return json.loads(prompt.split('新增可空属性路径：', 1)[1].split('\n', 1)[0])


class OptionalNullPromptTests(unittest.TestCase):
    setUp = http_fixture.StrictSchemaTransportTests.setUp
    tearDown = http_fixture.StrictSchemaTransportTests.tearDown
    direct = http_fixture.StrictSchemaTransportTests.direct

    def request_prompt(self, protocol):
        request = json.loads(self.requests[-1])
        if protocol == 'responses':
            return request['input'][0]['content'][0]['text'], request['text']['format']['schema']
        return request['messages'][0]['content'], request['response_format']['json_schema']['schema']

    def test_actual_source_request_explains_name_relation_null_without_changing_facts(self):
        schema = timed.schema(source_fixture.VIDEO)
        expected = source_fixture._facts()
        self.output = deepcopy(expected)
        self.output['persons'][0]['referenceMatch']['nameRelation'] = None
        index = {'anchors': [], 'binding': 'synthetic', 'indexRawSha256': 'b' * 64,
            'sourceEpisode': 1, 'sourceVideoSHA256': source_fixture.VIDEO['sha256']}
        prompt = cast.source_prompt(index)
        for protocol in ('responses', 'chat-completions'):
            with self.subTest(protocol=protocol):
                _, client = self.direct(protocol)
                result = client.ask(prompt, output_schema=schema, session='source')
                self.assertEqual(expected, result)
                self.assertEqual(expected, timed.validate(result, source_fixture.VIDEO))
                sent, compiled = self.request_prompt(protocol)
                self.assertTrue(sent.startswith(prompt))
                self.assertEqual(1, sent.count(MARKER))
                self.assertEqual(['$["persons"][*]["referenceMatch"]["nameRelation"]'], paths(sent))
                reference = compiled['properties']['persons']['items']['properties']['referenceMatch']
                self.assertIn('nameRelation', reference['required'])
                self.assertEqual({'type': 'null'}, reference['properties']['nameRelation']['anyOf'][1])
                self.assertIn('null只表示未提供该可选值，不代表resolved、confirmed或事实已核实', sent)
                self.assertIn('不改变事实判断、业务状态与证据要求', sent)
                self.assertIn('同一回忆内不同人物的伤害方式和结果拆成独立事件', sent)

    def test_actual_combined_patch_request_explains_value_and_changes_and_remains_blocked(self):
        raw = source_fixture._facts()
        contract, issue = source_fixture._contract(raw)
        risk_contract = {'video': source_fixture.VIDEO, 'fullRawSha256': 'b' * 64, 'riskSetSha256': 'c' * 64,
            'checks': [{'id': 'risk1', 'targetKind': 'person', 'targetId': 'p1',
                'start': 1.0, 'end': 2.0, 'fields': ['name', 'nameEvidence']}]}
        schema = repair.patch_schema(contract, source_fixture.VIDEO)
        schema['properties']['riskAnswers'] = risk.answers_schema(risk_contract)
        schema['required'].append('riskAnswers')
        self.output = {'protocol': repair.PROTOCOL, 'kind': repair.PATCH_KIND, 'episode': 1,
            'sourceRawSha256': contract['sourceRawSha256'], 'issueSetSha256': contract['issueSetSha256'],
            'answers': {issue['id']: {'resolved': False, 'value': None,
                'existingEvidenceIds': [], 'newEvidence': [], 'notes': ['无法确认']}},
            'riskAnswers': {'risk1': {'status': 'unresolved', 'changes': {'name': None, 'nameEvidence': None},
                'sourceRefs': {'frameIds': [], 'subtitleIds': []}, 'newEvidence': [], 'notes': ['仍不明确']}}}
        prompt = repair.patch_prompt(contract, source_fixture.VIDEO) + risk.patch_prompt(risk_contract)
        _, client = self.direct()
        result = client.ask(prompt, output_schema=schema, session='patch')
        sent, compiled = self.request_prompt('responses')
        self.assertEqual(sorted(['$["answers"]["' + issue['id'] + '"]["value"]',
            '$["riskAnswers"]["risk1"]["changes"]["name"]',
            '$["riskAnswers"]["risk1"]["changes"]["nameEvidence"]']), paths(sent))
        answer_schema = compiled['properties']['answers']['properties'][issue['id']]
        self.assertIn('value', answer_schema['required'])
        self.assertEqual({'type': 'null'}, answer_schema['properties']['value']['anyOf'][1])
        self.assertNotIn('value', result['answers'][issue['id']])
        self.assertFalse(result['answers'][issue['id']]['resolved'])
        self.assertEqual({}, result['riskAnswers']['risk1']['changes'])
        self.assertEqual('unresolved', result['riskAnswers']['risk1']['status'])
        ordinary = deepcopy(result)
        ordinary.pop('riskAnswers')
        with self.assertRaises(v.InvalidOutput):
            repair.merge(raw, contract, ordinary, source_fixture.VIDEO)
        self.assertEqual(raw, source_fixture._facts())

    def test_real_nullable_is_not_listed_and_duplicate_instruction_is_not_added(self):
        local = deepcopy(http_fixture.SCHEMA)
        compiled = wire.compile_schema(local)
        once = transport._strict_optional_null_prompt('synthetic source', local, compiled, strict=True)
        self.assertEqual(['$["nameRelation"]'], paths(once))
        self.assertEqual(once, transport._strict_optional_null_prompt(once, local, compiled, strict=True))
        self.output = deepcopy(http_fixture.WIRE_RESULT)
        _, client = self.direct('chat-completions')
        result = client.ask(once, output_schema=local, session='nullable')
        sent, _ = self.request_prompt('chat-completions')
        self.assertEqual(once, sent)
        self.assertEqual(1, sent.count(MARKER))
        self.assertEqual(http_fixture.LOCAL_RESULT, result)
        self.assertIsNone(result['knownNull'])

    def test_nonstrict_and_no_new_nullable_fields_keep_prompt_unchanged(self):
        local = deepcopy(http_fixture.SCHEMA)
        self.assertEqual('original prompt', transport._strict_optional_null_prompt(
            'original prompt', local, wire.compile_schema(local), strict=False))
        schema = cast.schema(source_fixture.VIDEO)
        self.output = {'profile': cast.PROFILE, 'episode': 1, 'anchors': [], 'notes': []}
        _, client = self.direct()
        prompt = cast.read_prompt(source_fixture.VIDEO)
        self.assertEqual(self.output, client.ask(prompt, output_schema=schema, session='cast'))
        sent, _ = self.request_prompt('responses')
        self.assertEqual(prompt, sent)
        self.assertNotIn(MARKER, sent)
        nullable = v.obj({'optionalRealNull': {'type': ['string', 'null']}})
        nullable['required'] = []
        self.assertEqual('original prompt', transport._strict_optional_null_prompt(
            'original prompt', nullable, wire.compile_schema(nullable), strict=True))

    def test_local_refs_and_anyof_paths_do_not_expose_schema_keys_as_output_fields(self):
        schema = v.obj({'items': v.arr({'$ref': '#/$defs/item'})})
        item = v.obj({'note': v.TEXT})
        item['required'] = []
        schema['$defs'] = {'item': item}
        prompt = transport._strict_optional_null_prompt('source', schema, wire.compile_schema(schema), strict=True)
        self.assertEqual(['$["items"][*]["note"]'], paths(prompt))
        branch = v.obj({'a': v.TEXT})
        branch['required'] = []
        schema = v.obj({'choice': {'anyOf': [branch, {'type': 'null'}]}})
        prompt = transport._strict_optional_null_prompt('source', schema, wire.compile_schema(schema), strict=True)
        self.assertEqual(['$["choice"]["a"]'], paths(prompt))


if __name__ == '__main__':
    unittest.main()
