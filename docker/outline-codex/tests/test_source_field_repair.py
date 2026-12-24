import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

import source_field_repair as repair
import validation as v


VIDEO = {'episode': 1, 'durationSeconds': 10.0, 'sha256': 'a' * 64}


def _facts():
    evidence = {
        'ev1': {
            'id': 'ev1', 'sceneId': 's1', 'start': 1.0, 'end': 2.0,
            'kind': 'subtitle', 'personIds': ['p1'], 'visiblePersonIds': [],
            'mentionedPersonIds': [], 'speakerId': 'p1',
            'speechMode': 'dialogue', 'text': '张三来了', 'observation': '',
        }
    }
    return {
        'episode': 1,
        'persons': [{
            'id': 'p1', 'name': '张三', 'nameStatus': 'visible_spelling',
            'nameEvidence': '张三来了', 'role': '主角', 'aliases': [],
            'referenceMatch': {'status': 'unknown', 'anchorId': '',
                               'visualEvidenceIds': [], 'basis': ''},
            'relations': [],
        }],
        'scenes': [{'id': 's1', 'start': 0.0, 'end': 5.0, 'mode': 'present'}],
        'events': [{
            'id': 'e1', 'sceneId': 's1', 'start': 1.0, 'end': 2.0,
            'mode': 'present', 'subjects': ['p1'], 'speakerId': 'p1',
            'speechMode': 'dialogue', 'action': '张三到来', 'cause': '',
            'result': '众人注意到他', 'evidenceIds': ['ev1'],
        }],
        'evidence': [evidence['ev1']], 'ending': '张三到来。',
        'endingEvidenceIds': ['ev1'], 'notes': ['source fixture'],
        'evidenceRequests': [],
    }


def _contract(raw):
    issue = repair._issue('event', 'e1', 'cause', '原因需补证', 0.0, 5.0)
    return {
        'profile': repair.PROFILE, 'episode': 1, 'videoSha256': VIDEO['sha256'],
        'durationSeconds': VIDEO['durationSeconds'],
        'sourceRawSha256': v.digest(raw), 'projectedSha256': v.digest(raw),
        'projected': copy.deepcopy(raw), 'projectionLog': [], 'issues': [issue],
        'issueSetSha256': v.digest([issue]),
    }, issue


def _patch(contract, issue, proof):
    return {
        'protocol': repair.PROTOCOL, 'kind': repair.PATCH_KIND, 'episode': 1,
        'sourceRawSha256': contract['sourceRawSha256'],
        'issueSetSha256': contract['issueSetSha256'],
        'answers': {
            issue['id']: {'resolved': True, 'value': '因为张三收到邀请',
                          'existingEvidenceIds': [proof['id']], 'newEvidence': [],
                          'notes': ['same source proof']}
        },
    }


def _patch_with_value(contract, issue, value, proof):
    patch = _patch(contract, issue, proof)
    patch['answers'][issue['id']]['value'] = value
    return patch


class SourceFieldRepairEvidenceReuseTests(unittest.TestCase):
    def test_source_patch_reuses_existing_evidence_without_appending_or_mutating(self):
        raw = _facts()
        contract, issue = _contract(raw)
        proof = copy.deepcopy(raw['evidence'][0])

        merged, receipt = repair.merge(raw, contract, _patch(contract, issue, proof), VIDEO)

        self.assertEqual(merged['events'][0]['cause'], '因为张三收到邀请')
        self.assertEqual(merged['evidence'], raw['evidence'])
        self.assertTrue(receipt['programValidationPassed'])

    def test_legacy_row_copy_and_unknown_id_cannot_enter_id_protocol(self):
        raw = _facts()
        contract, issue = _contract(raw)
        proof = copy.deepcopy(raw['evidence'][0])
        legacy = _patch(contract, issue, proof)
        legacy['answers'][issue['id']]['evidence'] = [proof]
        with self.assertRaisesRegex(repair.ProtocolError, '新协议字段'):
            repair.merge(raw, contract, legacy, VIDEO)
        unknown = _patch(contract, issue, proof)
        unknown['answers'][issue['id']]['existingEvidenceIds'] = ['ev-does-not-exist']
        with self.assertRaisesRegex(repair.ProtocolError, '不存在'):
            repair.merge(raw, contract, unknown, VIDEO)

    def test_new_evidence_cannot_reuse_or_mutate_existing_id(self):
        for mutation in ({'text': '被篡改的原话'}, {'personIds': []}, {'speakerId': ''}):
            with self.subTest(mutation=mutation):
                raw = _facts()
                contract, issue = _contract(raw)
                patch = _patch(contract, issue, raw['evidence'][0])
                patch['answers'][issue['id']]['newEvidence'] = [{**raw['evidence'][0], **mutation}]
                before = copy.deepcopy(raw)
                with self.assertRaisesRegex(repair.ProtocolError, '不能复用已有'):
                    repair.merge(raw, contract, patch, VIDEO)
                self.assertEqual(raw, before)

    def test_existing_evidence_id_cannot_be_repeated_in_one_answer(self):
        raw = _facts()
        contract, issue = _contract(raw)
        proof = copy.deepcopy(raw['evidence'][0])
        patch = _patch(contract, issue, proof)
        patch['answers'][issue['id']]['existingEvidenceIds'].append(proof['id'])

        with self.assertRaisesRegex(repair.ProtocolError, 'existingEvidenceIds不能重复'):
            repair.merge(raw, contract, patch, VIDEO)

    def test_event_evidence_ids_may_reuse_an_immutable_existing_row(self):
        raw = _facts()
        issue = repair._issue('event', 'e1', 'evidenceIds', '事件需要已有来源', 0.0, 5.0)
        contract = {
            'profile': repair.PROFILE, 'episode': 1, 'videoSha256': VIDEO['sha256'],
            'durationSeconds': VIDEO['durationSeconds'],
            'sourceRawSha256': v.digest(raw), 'projectedSha256': v.digest(raw),
            'projected': copy.deepcopy(raw), 'projectionLog': [], 'issues': [issue],
            'issueSetSha256': v.digest([issue]),
        }
        proof = copy.deepcopy(raw['evidence'][0])
        merged, receipt = repair.merge(
            raw, contract, _patch_with_value(contract, issue, ['ev1'], proof), VIDEO)

        self.assertEqual(merged['events'][0]['evidenceIds'], ['ev1'])
        self.assertEqual(merged['evidence'], raw['evidence'])
        self.assertTrue(receipt['programValidationPassed'])

    def test_reference_match_may_reuse_an_existing_visual_row(self):
        raw = _facts()
        visual = {
            'id': 'evv', 'sceneId': 's1', 'start': 3.0, 'end': 4.0,
            'kind': 'visual', 'personIds': ['p1'], 'visiblePersonIds': ['p1'],
            'mentionedPersonIds': [], 'speakerId': '', 'speechMode': 'none',
            'text': '', 'observation': '红衣人物正面，短发。',
        }
        raw['evidence'].append(visual)
        issue = repair._issue('person', 'p1', 'referenceMatch', '跨集外观需要匹配', 0.0, 5.0)
        contract = {
            'profile': repair.PROFILE, 'episode': 1, 'videoSha256': VIDEO['sha256'],
            'durationSeconds': VIDEO['durationSeconds'],
            'sourceRawSha256': v.digest(raw), 'projectedSha256': v.digest(raw),
            'projected': copy.deepcopy(raw), 'projectionLog': [], 'issues': [issue],
            'issueSetSha256': v.digest([issue]),
        }
        value = {'status': 'matched', 'anchorId': 'a1',
                 'visualEvidenceIds': ['evv'], 'basis': '外观与索引一致。'}
        merged, receipt = repair.merge(
            raw, contract, _patch_with_value(contract, issue, value, copy.deepcopy(visual)), VIDEO)

        self.assertEqual(merged['persons'][0]['referenceMatch'], value)
        self.assertEqual(merged['evidence'], raw['evidence'])
        self.assertTrue(receipt['programValidationPassed'])

    def test_patch_prompt_explains_immutable_existing_evidence_reuse(self):
        prompt = repair.patch_prompt(_contract(_facts())[0], VIDEO)
        self.assertIn('existingEvidenceIds只能列合同existingEvidence中的ID', prompt)
        self.assertIn('禁止用旧ID伪造新事实', prompt)
