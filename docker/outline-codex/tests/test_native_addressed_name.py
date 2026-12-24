"""Synthetic identity/name-usage contracts; no drama facts, media or network."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native_cast_index as cast
import validation as v


def fixture():
    index = {'binding': 'synthetic-binding', 'profile': cast.PROFILE,
        'indexRawSha256': 'a' * 64, 'sourceEpisode': 1, 'sourceVideoSHA256': 'b' * 64,
        'anchors': [{'anchorId': 'cast-' + 'c' * 24, 'name': '林舟',
            'nameProof': {'text': '林舟'},
            'appearanceProof': {'start': 0, 'end': 1, 'observation': '左眉痣及耳廓清晰可见'}}]}
    match = {'status': 'matched', 'anchorId': 'cast-' + 'c' * 24,
        'visualEvidenceIds': ['look'], 'basis': '左眉痣及耳廓相符，衣物颜色改变'}
    person = {'id': 'p', 'name': '小舟', 'nameStatus': 'visible_spelling',
        'nameEvidence': '小舟，门已打开', 'referenceMatch': match}
    facts = {'persons': [person], 'evidence': [
        {'id': 'look', 'kind': 'visual', 'personIds': ['p'], 'visiblePersonIds': ['p'],
            'mentionedPersonIds': [], 'speakerId': '', 'text': '', 'observation': '左眉痣及耳廓清晰可见'},
        {'id': 'address', 'kind': 'subtitle', 'personIds': ['p', 'q'], 'visiblePersonIds': ['q'],
            'mentionedPersonIds': ['p'], 'speakerId': 'q', 'text': '我本名林舟，别名小舟，门已打开', 'observation': ''}]}
    return facts, index


def relation():
    return {'kind': 'addressed_name', 'canonicalName': '林舟', 'addressedName': '小舟',
        'evidenceIds': ['address'], 'basis': '对白呼叫当前可见同一人；脸部及耳部特征与原姓名字卡本人相符'}


class AddressedNameContracts(unittest.TestCase):
    def setUp(self):
        self.facts, self.index = fixture()
        self.person = self.facts['persons'][0]
        self.match = self.person['referenceMatch']

    def accept(self):
        before = deepcopy((self.facts, self.index))
        self.assertEqual(cast.validate_matches(self.facts, self.index), self.facts)
        self.assertEqual((self.facts, self.index), before)

    def reject(self):
        with self.assertRaises(v.InvalidOutput): cast.validate_matches(self.facts, self.index)

    def test_different_address_with_explicit_same_person_proofs_preserves_both_originals(self):
        self.match['nameRelation'] = relation(); self.accept()
        self.assertEqual(self.person['name'], '小舟')
        self.assertEqual(self.index['anchors'][0]['name'], '林舟')

    def test_same_original_name_needs_no_extra_relationship(self):
        self.person['name'] = '林舟'; self.accept()

    def test_unknown_current_name_preserves_unknown_while_visual_match_remains(self):
        self.person.update(name='', nameStatus='unknown', nameEvidence=''); self.accept()

    def test_different_local_spelling_without_relationship_is_preserved(self):
        self.accept()
        self.assertEqual(self.person['name'], '小舟')
        self.assertEqual(self.index['anchors'][0]['name'], '林舟')

    def test_substring_similarity_cannot_rewrite_current_name(self):
        self.person['name'] = '舟'; self.accept()
        self.assertEqual(self.person['name'], '舟')

    def test_alias_list_without_relationship_cannot_override_conflict(self):
        self.person['aliases'] = ['林舟']; self.accept()
        self.assertEqual(self.person['name'], '小舟')

    def test_model_relationship_without_explicit_local_alias_statement_is_rejected(self):
        self.match['nameRelation'] = relation()
        self.facts['evidence'][1]['text'] = '小舟，门已打开'
        self.reject()

    def test_unknown_reference_cannot_carry_same_person_relationship(self):
        self.match.update(status='unknown', anchorId='', visualEvidenceIds=[], basis='', nameRelation=relation()); self.reject()

    def test_relationship_for_empty_current_name_rejected(self):
        self.person.update(name='', nameStatus='unknown', nameEvidence='')
        self.match['nameRelation'] = relation(); self.reject()

    def test_relationship_for_identical_name_rejected(self):
        self.person['name'] = '林舟'; self.match['nameRelation'] = relation(); self.reject()

    def test_canonical_and_addressed_originals_must_exactly_bind(self):
        for key, value in (('canonicalName', '林宏'), ('addressedName', '阿舟')):
            self.match['nameRelation'] = relation(); self.match['nameRelation'][key] = value
            with self.subTest(key=key): self.reject()

    def test_empty_model_relationship_reason_is_rejected(self):
        self.match['nameRelation'] = relation(); self.match['nameRelation']['basis'] = ' '; self.reject()

    def test_relationship_needs_nonempty_unique_current_evidence(self):
        for refs in ([], ['address', 'address'], ['previous-episode-address']):
            self.match['nameRelation'] = relation(); self.match['nameRelation']['evidenceIds'] = refs
            with self.subTest(refs=refs): self.reject()

    def test_name_proof_cannot_just_be_a_face_observation(self):
        self.match['nameRelation'] = relation(); self.match['nameRelation']['evidenceIds'] = ['look']; self.reject()

    def test_total_participation_without_typed_name_owner_is_not_proof(self):
        self.match['nameRelation'] = relation()
        self.facts['evidence'][1].update(mentionedPersonIds=[], visiblePersonIds=['q']); self.reject()

    def test_other_person_name_cannot_be_applied_to_current_face(self):
        self.match['nameRelation'] = relation()
        self.facts['evidence'][1].update(mentionedPersonIds=['q'], visiblePersonIds=['q'], personIds=['q']); self.reject()

    def test_name_evidence_original_quote_must_be_preserved(self):
        self.match['nameRelation'] = relation(); self.person['nameEvidence'] = '不存在的原句'; self.reject()

    def test_relation_kind_and_extra_fields_are_closed(self):
        for change in ({'kind': 'string_similarity'}, {'correctedName': '林舟'}):
            self.match['nameRelation'] = relation(); self.match['nameRelation'].update(change)
            with self.subTest(change=change): self.reject()

    def test_voice_only_proof_cannot_claim_visible_spelling(self):
        self.match['nameRelation'] = relation(); self.facts['evidence'][1]['kind'] = 'speech'; self.reject()
        self.person['nameStatus'] = 'spoken_only'; self.accept()

    def test_visible_name_card_must_attach_to_person(self):
        self.match['nameRelation'] = relation()
        self.facts['evidence'][1].update(kind='visual', text='', observation='姓名字卡：本名林舟，别名小舟，门已打开',
            speakerId='', visiblePersonIds=['p'], mentionedPersonIds=[])
        self.accept()
        self.facts['evidence'][1]['visiblePersonIds'] = ['q']; self.reject()

    def test_address_relationship_does_not_replace_real_visual_match(self):
        self.match['nameRelation'] = relation(); self.match['visualEvidenceIds'] = ['address']; self.reject()

    def test_two_current_people_cannot_claim_same_anchor(self):
        self.match['nameRelation'] = relation()
        other = deepcopy(self.person); other['id'] = 'q'; self.facts['persons'].append(other)
        self.facts['evidence'][0]['visiblePersonIds'].append('q')
        self.facts['evidence'][1]['mentionedPersonIds'].append('q'); self.reject()

    def test_prompt_contains_model_relationship_contract_without_drama_names(self):
        prompt = cast.source_prompt(self.index)
        self.assertIn('不填写nameRelation', prompt)
        self.assertIn('本片字幕或附着本人的姓名字卡独立逐字读取', prompt)
        self.assertNotIn('林舟', prompt)
        self.assertNotIn('小舟', prompt)
        self.assertIn('不能按字面包含', prompt)


class RequiredPropertiesContracts(unittest.TestCase):
    def setUp(self):
        self.schema = v.obj({'requiredText': v.TEXT})
        self.schema['properties']['optionalCount'] = v.INTEGER

    def test_optional_property_can_be_absent_or_present_with_right_type(self):
        v.conform({'requiredText': 'a'}, self.schema)
        v.conform({'requiredText': 'a', 'optionalCount': 1}, self.schema)

    def test_missing_required_wrong_optional_type_and_extra_are_rejected(self):
        for raw in ({'optionalCount': 1}, {'requiredText': 'a', 'optionalCount': True},
                    {'requiredText': 'a', 'extra': 'no'}):
            with self.subTest(raw=raw), self.assertRaises(v.InvalidOutput): v.conform(raw, self.schema)

    def test_invalid_required_contracts_rejected(self):
        for required in ('requiredText', ['unknown'], [1], ['requiredText', 'requiredText']):
            contract = deepcopy(self.schema); contract['required'] = required
            with self.subTest(required=required), self.assertRaises(v.InvalidOutput): v.conform({}, contract)

    def test_additional_properties_cannot_be_enabled(self):
        for value in (True, {}, None):
            contract = deepcopy(self.schema); contract['additionalProperties'] = value
            with self.subTest(value=value), self.assertRaises(v.InvalidOutput): v.conform({'requiredText': 'a'}, contract)

    def test_existing_v_obj_still_requires_all_fields(self):
        contract = v.obj({'left': v.TEXT, 'right': v.TEXT})
        with self.assertRaises(v.InvalidOutput): v.conform({'left': 'a'}, contract)

    def test_existing_body_schema_cannot_omit_notes(self):
        with self.assertRaises(v.InvalidOutput):
            v.conform({'kind': 'episode_body', 'episode': 1, 'summary': 'a', 'synopsis': 'b', 'content': 'c'}, v.schema('body'))

    def test_reference_optional_relation_does_not_make_original_fields_optional(self):
        match = {'status': 'unknown', 'anchorId': '', 'visualEvidenceIds': [], 'basis': ''}
        v.conform(match, cast.reference_schema())
        for key in match:
            changed = deepcopy(match); changed.pop(key)
            with self.subTest(key=key), self.assertRaises(v.InvalidOutput): v.conform(changed, cast.reference_schema())


if __name__ == '__main__': unittest.main(verbosity=2)
