"""Typed source-request pair boundaries, including the real scene/speaker failure."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))

from run_store import RunnerError
import source_field_repair as repair
import strict_output_schema as strict
import timed_native_evidence as timed
import validation as v
import test_direct_strict_schema_transport as http_fixture
from test_source_field_repair import VIDEO, _facts


TARGET_IDS = {'person': 'p1', 'event': 'e1', 'scene': 's1', 'ending': 'ending'}


def request(target_kind, field, *, identifier='request-test'):
    return {'id': identifier, 'targetKind': target_kind, 'targetId': TARGET_IDS[target_kind],
            'field': field, 'reason': '该来源字段尚需同片明确证据', 'start': 1.0, 'end': 2.0}


def wire_source(raw):
    result = deepcopy(raw)
    for person in result['persons']:
        person['referenceMatch'].setdefault('nameRelation', None)
    return result


class SourceRequestPairSchemaTests(unittest.TestCase):
    def test_real_scene_speaker_pair_is_rejected_by_schema_without_fact_mapping(self):
        invalid = request('scene', 'speaker', identifier='request06')
        original = deepcopy(invalid)
        with self.assertRaises(strict.SchemaOutputError):
            strict.decode_output(invalid, timed.request_schema(VIDEO))
        self.assertEqual(original, invalid)

        raw = _facts()
        raw['evidenceRequests'] = [invalid]
        before = deepcopy(raw)
        with self.assertRaisesRegex(repair.RepairError, 'targetKind与field不一致'):
            repair.prepare(raw, VIDEO)
        self.assertEqual(before, raw)

    def test_every_illegal_cartesian_pair_is_rejected_and_all_five_legal_pairs_pass(self):
        schema = timed.request_schema(VIDEO)
        for target_kind in TARGET_IDS:
            for field, allowed_target in timed.REQUEST_FIELDS.items():
                row = request(target_kind, field)
                with self.subTest(target_kind=target_kind, field=field):
                    if target_kind == allowed_target:
                        self.assertEqual(row, strict.decode_output(row, schema))
                    else:
                        with self.assertRaises(strict.SchemaOutputError):
                            strict.decode_output(row, schema)

    def test_legal_requests_reach_unchanged_prepare_with_closed_typed_source_fields(self):
        schema = timed.schema(VIDEO)
        for field, target_kind in timed.REQUEST_FIELDS.items():
            raw = _facts()
            raw['evidenceRequests'] = [request(target_kind, field)]
            with self.subTest(target_kind=target_kind, field=field):
                decoded = strict.decode_output(wire_source(raw), schema)
                self.assertEqual(decoded, raw)
                contract = repair.prepare(decoded, VIDEO)
                self.assertEqual(contract['projected']['evidenceRequests'], raw['evidenceRequests'])
                self.assertTrue(any(issue['targetKind'] == target_kind for issue in contract['issues']))

    def test_pair_constraints_preserve_person_scene_and_all_evidence_branches(self):
        for kind in ('subtitle', 'speech', 'visual'):
            raw = _facts()
            proof = raw['evidence'][0]
            proof['kind'] = kind
            if kind == 'speech':
                raw['persons'][0]['nameStatus'] = 'spoken_only'
            elif kind == 'visual':
                proof.update(text='', observation='本人姓名字牌写着张三', speakerId='',
                             speechMode='none', visiblePersonIds=['p1'])
                raw['persons'][0]['nameEvidence'] = proof['observation']
                raw['events'][0].update(speakerId='', speechMode='none')
            raw['evidenceRequests'] = [request('event', 'cause')]
            with self.subTest(kind=kind):
                decoded = strict.decode_output(wire_source(raw), timed.schema(VIDEO))
                contract = repair.prepare(decoded, VIDEO)
                self.assertEqual(decoded, raw)
                self.assertEqual(contract['projected']['persons'], raw['persons'])
                self.assertEqual(contract['projected']['scenes'], raw['scenes'])
                self.assertEqual(contract['projected']['events'], raw['events'])
                self.assertEqual(contract['projected']['evidence'], raw['evidence'])

    def test_strict_root_and_each_nested_variant_remain_closed_and_fully_required(self):
        local = timed.schema(VIDEO)
        wire = strict.compile_schema(local)
        self.assertEqual(wire['type'], 'object')
        self.assertNotIn('anyOf', wire)
        items = wire['properties']['evidenceRequests']['items']
        self.assertEqual(len(items['anyOf']), 4)
        for node in [items, *items['anyOf']]:
            self.assertEqual(node['type'], 'object')
            self.assertIs(node['additionalProperties'], False)
            self.assertEqual(set(node['required']), set(node['properties']))
        row = request('event', 'speaker')
        for broken in ({**row, 'extra': 'not authorized'}, {k: val for k, val in row.items() if k != 'targetId'}):
            with self.assertRaises(v.InvalidOutput):
                v.conform(broken, timed.request_schema(VIDEO))
            with self.assertRaises(strict.SchemaOutputError):
                strict.decode_output(broken, timed.request_schema(VIDEO))

    def test_real_http_decoder_blocks_invalid_pair_before_source_prepare(self):
        fixture = http_fixture.StrictSchemaTransportTests('runTest')
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        raw = _facts()
        raw['evidenceRequests'] = [request('scene', 'speaker', identifier='request06')]
        fixture.output = wire_source(raw)
        context, client = fixture.direct()
        with patch.object(repair, 'prepare') as prepare:
            with self.assertRaises(RunnerError) as caught:
                decoded = client.ask(repair.read_prompt(VIDEO), output_schema=timed.schema(VIDEO),
                                     session='invalid-source-request')
                repair.prepare(decoded, VIDEO)
        self.assertEqual(caught.exception.code, 'INVALID_RESULT')
        prepare.assert_not_called()
        saved = context.session('invalid-source-request')
        self.assertEqual(saved['status'], 'failed')
        self.assertIsNone(saved['result'])
        self.assertEqual(saved['responseDiagnostics']['failureClassification'], 'invalid_output_schema')
        self.assertEqual(len(fixture.requests), 1)

    def test_prompt_gives_legal_addresses_without_replacing_fact_requirements(self):
        prompt = repair.read_prompt(VIDEO)
        for pairing in ('person/name_spelling', 'event/speaker或cause', 'scene/scene_mode',
                        'ending/ending', '发话者疑点不能填scene'):
            with self.subTest(pairing=pairing):
                self.assertIn(pairing, prompt)
        self.assertIn('同一证据复用ID', prompt)
        self.assertIn('保留必要姓名原句和因果字段', prompt)
        self.assertIn('即使已有暂定发话者也必须记录疑点', prompt)


if __name__ == '__main__':
    unittest.main()
