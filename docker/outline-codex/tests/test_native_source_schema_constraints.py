"""Synthetic source-schema regression checks; no media, network or model calls."""
import copy
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))

import native_cast_index as cast
from gateway import adapt_json_schema
import source_field_repair as repair
import timed_native_evidence as timed
import validation as v
from test_native_addressed_name import fixture as identity_fixture, relation
from test_source_field_repair import VIDEO, _facts, _contract, _patch


def _visual():
    return {
        'id': 'look', 'sceneId': 's1', 'start': 1.0, 'end': 2.0,
        'kind': 'visual', 'personIds': ['p1'], 'visiblePersonIds': ['p1'],
        'mentionedPersonIds': [], 'speakerId': '', 'speechMode': 'none',
        'text': '', 'observation': '姓名字牌附着本人画面：张三。',
    }


class ParticipantSchemaConstraints(unittest.TestCase):
    def test_native_wire_has_no_empty_speaker_enum_but_retains_typed_contract(self):
        contract, _ = _contract(_facts())
        issue = repair._issue('evidence', 'ev1', 'speakerId', '需要同源参与者包', 0.0, 5.0)
        contract['issues'] = [issue]
        schema = repair.patch_schema(contract, VIDEO)
        value = schema['properties']['answers']['properties'][issue['id']]['properties']['value']
        speaker = value['properties']['speakerId']
        self.assertEqual(speaker['type'], 'string')
        self.assertNotIn('enum', speaker)
        self.assertIn('本集人物', speaker['description'])
        wire = adapt_json_schema(schema)
        wire_speaker = wire['properties']['answers']['properties'][issue['id']]['properties']['value']['properties']['speakerId']
        self.assertEqual(wire_speaker, {'type': 'string', 'description': speaker['description']})
        self.assertEqual(value['properties']['personIds']['items']['enum'], ['p1'])
        self.assertEqual(set(value['required']), set(repair.PARTICIPANT_FIELDS))

    def test_unenumerated_speaker_cannot_bypass_closed_participant_validation(self):
        target = _visual()
        for bad_speaker in ('missing-person', 'p2'):
            value = {key: copy.deepcopy(target[key]) for key in repair.PARTICIPANT_FIELDS}
            value['speakerId'] = bad_speaker
            proof = {**copy.deepcopy(target), **copy.deepcopy(value), 'id': 'new'}
            before = copy.deepcopy(target)
            with self.subTest(speaker=bad_speaker), self.assertRaisesRegex(repair.RepairError, '不闭合'):
                repair._apply_participants(target, value, [proof], {'p1': {}, 'p2': {}})
            self.assertEqual(target, before)

    def test_empty_visual_speaker_is_valid_only_with_complete_same_source_proof(self):
        target = _visual()
        before = copy.deepcopy(target)
        value = {key: copy.deepcopy(target[key]) for key in repair.PARTICIPANT_FIELDS}
        proof = {**copy.deepcopy(target), 'id': 'new'}
        receipt = repair._apply_participants(target, value, [proof], {'p1': {}})
        self.assertEqual(target, before)
        self.assertEqual(receipt['sourceEvidenceIds'], ['new'])
        proof['observation'] = '另一时段的观察'
        with self.assertRaisesRegex(repair.RepairError, '完整支持'):
            repair._apply_participants(target, value, [proof], {'p1': {}})

    def test_merge_rejects_duplicate_new_evidence_id_without_mutating_raw(self):
        raw = _facts()
        contract, issue = _contract(raw)
        proof = {**copy.deepcopy(raw['evidence'][0]), 'id': 'new'}
        patch = _patch(contract, issue, proof)
        patch['answers'][issue['id']]['existingEvidenceIds'] = []
        patch['answers'][issue['id']]['newEvidence'] = [proof, copy.deepcopy(proof)]
        before = copy.deepcopy(raw)
        with self.assertRaisesRegex(repair.RepairError, '重复引用'):
            repair.merge(raw, contract, patch, VIDEO)
        self.assertEqual(raw, before)


class VisualAndNameSourceConstraints(unittest.TestCase):
    def test_visual_reference_rejects_subtitle_speech_and_missing_visible_owner(self):
        for mutation in ({'kind': 'subtitle'}, {'kind': 'speech'}, {'visiblePersonIds': []}):
            facts, index = identity_fixture()
            facts['persons'][0]['name'] = index['anchors'][0]['name']
            facts['evidence'][0].update(mutation)
            before = copy.deepcopy(facts)
            with self.subTest(mutation=mutation), self.assertRaisesRegex(v.InvalidOutput, '可见本人画面'):
                cast.validate_matches(facts, index)
            self.assertEqual(facts, before)

    def test_name_card_observation_is_valid_but_visual_text_and_speaker_are_rejected(self):
        proof = _visual()
        scene = {'s1': {'start': 0.0, 'end': 5.0}}
        timed.validate_evidence(proof, VIDEO, {'p1': {}}, scene)
        for mutation in ({'text': '张三'}, {'speakerId': 'p1'}, {'speechMode': 'dialogue'}):
            changed = {**copy.deepcopy(proof), **mutation}
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                timed.validate_evidence(changed, VIDEO, {'p1': {}}, scene)

    def test_visible_spelling_still_rejects_speech_name_relation(self):
        facts, index = identity_fixture()
        facts['persons'][0]['referenceMatch']['nameRelation'] = relation()
        facts['evidence'][1]['kind'] = 'speech'
        with self.assertRaisesRegex(v.InvalidOutput, '原字原句'):
            cast.validate_matches(facts, index)
        facts['persons'][0]['nameStatus'] = 'spoken_only'
        self.assertEqual(cast.validate_matches(facts, index), facts)

    def test_provider_schema_retains_evidence_branch_and_reference_descriptions(self):
        wire = adapt_json_schema(timed.evidence_schema(VIDEO))
        self.assertIn('visual', wire['properties']['kind']['description'])
        self.assertIn('visual必须为空字符串', wire['properties']['text']['description'])
        self.assertIn('姓名字牌', wire['properties']['observation']['description'])
        reference = adapt_json_schema(cast.reference_schema())
        self.assertIn('subtitle/speech不能', reference['properties']['visualEvidenceIds']['description'])
        self.assertIn('此数组与visualEvidenceIds用途不同', reference['properties']['nameRelation']['properties']['evidenceIds']['description'])

    def test_source_prompts_explain_disjoint_name_and_appearance_proofs(self):
        contract, _ = _contract(_facts())
        patch_prompt = repair.patch_prompt(contract, VIDEO)
        _, index = identity_fixture()
        prompt = cast.source_prompt(index)
        self.assertIn('kind="visual"', prompt)
        self.assertIn('subtitle/speech', prompt)
        self.assertIn('text=""', prompt)
        self.assertIn('不能修改', prompt)
        self.assertIn('existingEvidenceIds', patch_prompt)
        self.assertIn('不要复制或改写旧原话', patch_prompt)
        self.assertIn('newEvidence只用于本轮确实新观察', patch_prompt)


if __name__ == '__main__':
    unittest.main(verbosity=2)
