"""Actual stage schemas use a strict wire contract without weakening facts."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))

import native_cast_index as cast
import original_native_one_pass_workflow as workflow
import source_field_repair as repair
import source_risk_checks as risk
import strict_output_schema as wire
import timed_native_evidence as timed
import validation as v
import test_source_field_repair as source_fixture


def strict_issues(schema, path='schema'):
    issues = []
    if isinstance(schema, dict):
        if schema.get('type') == 'object' or 'properties' in schema:
            if set(schema.get('required', [])) != set(schema.get('properties', {})):
                issues.append(path + ': optional object properties')
            if schema.get('additionalProperties') is not False:
                issues.append(path + ': open object')
        for key, value in schema.items():
            issues += strict_issues(value, path + '.' + key)
    elif isinstance(schema, list):
        for index, value in enumerate(schema):
            issues += strict_issues(value, f'{path}[{index}]')
    return issues


def risk_contract():
    return {'video': deepcopy(source_fixture.VIDEO), 'checks': [{
        'id': 'risk1', 'targetKind': 'person', 'targetId': 'p1',
        'start': 1.0, 'end': 2.0, 'fields': ['name', 'nameStatus', 'nameEvidence']} ]}


class StrictWireSchemaTests(unittest.TestCase):
    def setUp(self):
        self.video = deepcopy(source_fixture.VIDEO)
        self.raw = source_fixture._facts()
        self.schema = risk.with_risk_schema(timed.schema(self.video), self.video)
        self.raw['riskChecks'] = []

    def test_cast_has_no_optional_fields_but_episode_reference_match_does(self):
        self.assertEqual(strict_issues(cast.schema(self.video)), [])
        issues = strict_issues(self.schema)
        self.assertEqual(len(issues), 1)
        self.assertIn('persons.items.properties.referenceMatch', issues[0])
        self.assertEqual(strict_issues(wire.compile_schema(self.schema)), [])

    def test_all_actual_source_patch_risk_body_and_core_stage_objects_are_closed_required(self):
        contract, _ = source_fixture._contract(source_fixture._facts())
        schemas = [cast.schema(self.video), self.schema, repair.patch_schema(contract, self.video),
            risk.answers_schema(risk_contract()), workflow.body_schema(), v.schema('core')]
        for schema in schemas:
            before = deepcopy(schema)
            with self.subTest(schema=list(schema.get('properties', {}))):
                self.assertEqual(strict_issues(wire.compile_schema(schema)), [])
                self.assertEqual(schema, before)

    def test_source_optional_null_decodes_to_absence_and_retains_identical_facts(self):
        response = deepcopy(self.raw)
        response['persons'][0]['referenceMatch']['nameRelation'] = None
        before = deepcopy(response)
        compiled = wire.compile_schema(self.schema)
        decoded = wire.decode_output(response, self.schema, wire_schema=compiled)
        self.assertEqual(decoded, self.raw)
        self.assertEqual(response, before)
        facts, _ = risk.split_raw(decoded)
        self.assertEqual(timed.validate(facts, self.video), source_fixture._facts())
        self.assertEqual(v.digest(decoded), v.digest(self.raw))

    def test_real_name_relationship_is_not_removed_or_fabricated(self):
        relationship = {'kind': 'addressed_name', 'canonicalName': '张三', 'addressedName': '小三',
            'evidenceIds': ['ev1'], 'basis': '模型提供的原片关系'}
        response = deepcopy(self.raw)
        response['persons'][0]['referenceMatch']['nameRelation'] = relationship
        self.assertEqual(wire.decode_output(response, self.schema), response)
        decoded = wire.decode_output(response, self.schema)
        decoded['persons'][0]['referenceMatch']['nameRelation']['canonicalName'] = 'changed'
        self.assertEqual(response['persons'][0]['referenceMatch']['nameRelation'], relationship)

    def test_empty_risk_changes_decode_from_nulls_without_changing_answer_status_or_sources(self):
        schema = risk.answers_schema(risk_contract())
        response = {'risk1': {'status': 'confirmed',
            'changes': {'name': None, 'nameStatus': None, 'nameEvidence': None},
            'sourceRefs': {'frameIds': ['frame1'], 'subtitleIds': []},
            'newEvidence': [], 'notes': []}}
        decoded = wire.decode_output(response, schema)
        self.assertEqual(decoded['risk1']['changes'], {})
        self.assertEqual(decoded['risk1']['status'], 'confirmed')
        self.assertEqual(decoded['risk1']['sourceRefs'], response['risk1']['sourceRefs'])
        response['risk1']['changes']['name'] = '原字'
        self.assertEqual(wire.decode_output(response, schema)['risk1']['changes'], {'name': '原字'})

    def test_source_unresolved_value_null_is_only_absence_and_remains_unresolved(self):
        raw = source_fixture._facts()
        contract, issue = source_fixture._contract(raw)
        schema = repair.patch_schema(contract, self.video)
        response = {'protocol': repair.PROTOCOL, 'kind': repair.PATCH_KIND, 'episode': 1,
            'sourceRawSha256': contract['sourceRawSha256'], 'issueSetSha256': contract['issueSetSha256'],
            'answers': {issue['id']: {'resolved': False, 'value': None,
                'existingEvidenceIds': [], 'newEvidence': [], 'notes': ['无法确认']}}}
        decoded = wire.decode_output(response, schema)
        self.assertNotIn('value', decoded['answers'][issue['id']])
        self.assertFalse(decoded['answers'][issue['id']]['resolved'])
        with self.assertRaises(v.InvalidOutput):
            repair.merge(raw, contract, decoded, self.video)
        self.assertEqual(raw, source_fixture._facts())

    def test_local_optional_real_null_is_preserved_for_type_anyof_enum_and_const(self):
        nullable = ({'type': ['string', 'null']}, {'anyOf': [{'type': 'string'}, {'type': 'null'}]},
            {'enum': [None, 'written']}, {'const': None},
            {**v.obj({'name': v.TEXT}), 'type': ['object', 'null']},
            {'type': ['array', 'null'], 'items': v.TEXT})
        for child in nullable:
            schema = v.obj({'optional': child, 'requiredNull': {'type': 'null'}})
            schema['required'] = ['requiredNull']
            with self.subTest(child=child):
                value = {'optional': None, 'requiredNull': None}
                self.assertEqual(wire.decode_output(value, schema), value)

    def test_wire_missing_optional_required_or_unknown_fields_are_rejected(self):
        for change in ('missingOptional', 'missingRequired', 'unknown'):
            response = deepcopy(self.raw)
            response['persons'][0]['referenceMatch']['nameRelation'] = None
            if change == 'missingOptional':
                del response['persons'][0]['referenceMatch']['nameRelation']
            elif change == 'missingRequired':
                del response['ending']
            else:
                response['persons'][0]['referenceMatch']['trustedFacts'] = []
            with self.subTest(change=change), self.assertRaises(wire.SchemaOutputError):
                wire.decode_output(response, self.schema)

    def test_invalid_fact_null_type_enum_time_and_risk_count_are_rejected(self):
        changes = (('name', None), ('nameStatus', 'guessed'), ('aliases', 'not-array'))
        for field, value in changes:
            response = deepcopy(self.raw)
            response['persons'][0]['referenceMatch']['nameRelation'] = None
            response['persons'][0][field] = value
            with self.subTest(field=field), self.assertRaises(wire.SchemaOutputError):
                wire.decode_output(response, self.schema)
        response = deepcopy(self.raw)
        response['persons'][0]['referenceMatch']['nameRelation'] = None
        response['events'][0]['end'] = self.video['durationSeconds'] + 1
        with self.assertRaises(wire.SchemaOutputError):
            wire.decode_output(response, self.schema)
        check = {'id': 'r', 'kind': 'name', 'targetKind': 'person', 'targetId': 'p1', 'start': 0, 'end': 1,
            'fields': ['name'], 'sourceRefs': {'frameIds': [], 'subtitleIds': []}, 'status': 'needs_check'}
        response['events'][0]['end'] = 2
        response['riskChecks'] = [deepcopy(check) for _ in range(4)]
        with self.assertRaises(wire.SchemaOutputError):
            wire.decode_output(response, self.schema)

    def test_compiled_schema_binding_and_single_compilation_are_enforced(self):
        response = deepcopy(self.raw)
        response['persons'][0]['referenceMatch']['nameRelation'] = None
        compiled = wire.compile_schema(self.schema)
        self.assertEqual(json.loads(json.dumps(compiled)), dict(compiled))
        with patch.object(wire, 'compile_schema', side_effect=AssertionError('must not recompile')):
            self.assertEqual(wire.decode_output(response, self.schema, wire_schema=compiled), self.raw)
        changed_local = deepcopy(self.schema)
        changed_local['properties']['episode']['minimum'] = 1
        with self.assertRaises(wire.SchemaContractError):
            wire.decode_output(response, changed_local, wire_schema=compiled)
        compiled['properties']['episode']['minimum'] = 0
        with self.assertRaises(wire.SchemaContractError):
            wire.decode_output(response, self.schema, wire_schema=compiled)

    def test_bound_local_reference_optional_null_is_decoded_without_breaking_defs(self):
        schema = v.obj({'id': v.TEXT, 'relation': {'$ref': '#/$defs/relation'}})
        schema['required'] = ['id']
        schema['$defs'] = {'relation': v.obj({'name': v.TEXT})}
        compiled = wire.compile_schema(schema)
        self.assertEqual(strict_issues(compiled), [])
        self.assertEqual(wire.decode_output({'id': 'p1', 'relation': None}, schema, wire_schema=compiled), {'id': 'p1'})
        value = {'id': 'p1', 'relation': {'name': '原字'}}
        self.assertEqual(wire.decode_output(value, schema, wire_schema=compiled), value)

    def test_required_bool_and_const_cannot_be_coerced_from_numbers(self):
        schema = v.obj({'fixed': {'const': True}, 'selected': {'type': 'boolean'}})
        for value in ({'fixed': 1, 'selected': True}, {'fixed': True, 'selected': 1}):
            with self.subTest(value=value), self.assertRaises(wire.SchemaOutputError):
                wire.decode_output(value, schema)


if __name__ == '__main__':
    unittest.main()
