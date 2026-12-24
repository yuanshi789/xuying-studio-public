from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME')
    or os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME') or HERE.parent)
sys.path.insert(0, str(RUNTIME))

import desktop_identity_safe_continuity as continuity
import validation as v


def fixture():
    previous = {'episode': 7, 'persons': [
        {'name': '林小雨', 'description': '额头有白绷带的短发女子，穿绿色开衫。',
            'nameEvidence': '00:03男子对白及字幕：“林小雨”'},
        {'name': '小明', 'description': '黑发西装男子，戴蓝色领带。',
            'nameEvidence': '00:05女子对白及字幕：“小明”'}],
        'scenes': [{'mode': '当下', 'description': '病房里，小明向林小雨解释旧照片的来源。'}],
        'ending': '小明坐在林小雨身旁，开始解释留学时的旧照片。', 'uncertainties': []}
    target = {'episode': 8, 'persons': [
        {'name': '短发女子（女主角）', 'description': '短发，额头缠白色绷带，身穿绿色开衫。',
            'nameEvidence': '本集未出现姓名。'},
        {'name': '西装男子（男主角）', 'description': '黑发男子，黑西装和蓝色领带。',
            'nameEvidence': '本集未出现姓名。'}],
        'scenes': [{'mode': '当下', 'description': '病房里，西装男子继续向短发女子解释照片来自留学时期。'}],
        'ending': '两人继续交谈。', 'uncertainties': []}
    base = '西装男子向短发女子解释往事，短发女子提及赵思思。'
    body = {'kind': 'episode_body', 'episode': 8,
        **{field: base + '情' * (size - v.count(base)) for field, size in v.TARGETS.items()},
        'notes': ['备注中的短发女子及赵思思保持原样。']}
    def source_receipt(source):
        return {'episode': source['episode'], 'observationSha256': v.digest(source),
            'videoSha256': str(source['episode']) * 64, 'nativeMediaReceiptSHA256': 'a' * 64,
            'session': f'desktop-read-{source["episode"]}'}
    previous_receipt, target_receipt = source_receipt(previous), source_receipt(target)
    session_name = 'gemini-write-safe-summary-8-abcdef123456'
    checkpoint = {'profile': 'desktop-agent-v1', 'contentKey': 'b' * 64, 'body': body,
        'receipt': {'episode': 8,
            'bodySha256': v.digest({key: body[key] for key in ('episode', *v.TARGETS)}),
            'counts': {key: v.count(body[key]) for key in v.TARGETS}, 'session': session_name,
            'sourceRecovery': {'kind': 'safe-source-summary', 'session': session_name,
                'sourceObservationSha256': v.digest(target), 'sourceVideoSha256': target_receipt['videoSha256'],
                'factualAccuracyVerified': False, 'videoSent': False, 'imagesSent': False}},
        'session': {'status': 'completed', 'quiescent': True, 'transport': 'gemini-native-text',
            'profile': 'desktop-gemini-writer-v1', 'httpRequests': 1, 'finishReason': 'STOP',
            'candidateCount': 1, 'resultSha256': v.digest(body), 'callResultSha256': v.digest(body),
            'nativeReceiptSHA256': 'c' * 64}}
    return dict(body_checkpoint=checkpoint, previous_source=previous, target_source=target,
        previous_receipt=previous_receipt, target_receipt=target_receipt)


def verdict(candidate, resolve=True):
    decisions = []
    for occurrence in candidate['occurrences']:
        if not resolve:
            decisions.append({'occurrenceId': occurrence['occurrenceId'], 'resolution': 'unresolved',
                'sourcePersonId': '', 'reason': '仅有原读文字，缺少足够连续性依据。', 'evidenceRefs': []})
            continue
        # Synthetic fixture verdict only; no production episode/name mapping.
        index = 0 if occurrence['original'] == '短发女子' else 1
        person = candidate['candidatePersons'][index]
        target = next(row for row in candidate['targetPersons']
            if row['targetPersonId'] == occurrence['targetPersonId'])
        refs = [person['nameEvidenceRef'], person['descriptionRef'], target['descriptionRef'],
            candidate['boundaryRefs']['previous'][0], candidate['boundaryRefs']['target']]
        decisions.append({'occurrenceId': occurrence['occurrenceId'], 'resolution': 'same_person',
            'sourcePersonId': person['sourcePersonId'], 'reason': '合成文本描述、前尾后首对话连续。',
            'evidenceRefs': refs})
    return {'kind': continuity.PROTOCOL, 'candidateId': candidate['candidateId'], 'decisions': decisions}


class SafeContinuityTests(unittest.TestCase):
    def setUp(self):
        self.inputs = fixture()
        self.before = deepcopy(self.inputs)
        self.candidate = continuity.build_candidate(**self.inputs)

    def validate(self, raw=None, candidate=None):
        return continuity.validate_response(raw or verdict(self.candidate), candidate or self.candidate,
            **self.inputs)

    def rebind_sources(self):
        for side in ('previous', 'target'):
            self.inputs[side + '_receipt']['observationSha256'] = v.digest(self.inputs[side + '_source'])
        self.inputs['body_checkpoint']['receipt']['sourceRecovery']['sourceObservationSha256'] = v.digest(
            self.inputs['target_source'])

    def test_candidate_is_only_source_person_references_and_does_not_mutate_inputs(self):
        self.assertEqual(self.inputs, self.before)
        self.assertEqual([row['name'] for row in self.candidate['candidatePersons']], ['林小雨', '小明'])
        self.assertEqual(len(self.candidate['occurrences']), 9)
        self.assertEqual({row['field'] for row in self.candidate['occurrences']}, set(v.TARGETS))
        self.assertNotIn('canonicalName', json.dumps(self.candidate, ensure_ascii=False))
        request = continuity.request(self.candidate)
        self.assertEqual(request['images'], [])
        self.assertIsNone(request['video'])
        self.assertEqual(request['semanticResponseLimit'], 1)

    def test_exact_occurrence_patch_preserves_notes_and_third_person_and_never_commits(self):
        result = self.validate()
        self.assertEqual(result['status'], 'pending-native-receipt-validation')
        self.assertTrue(result['requiresNativeReceiptValidation'])
        self.assertFalse(result['factualAccuracyVerified'])
        self.assertEqual(len(result['patches']), 9)
        self.assertEqual(result['body']['notes'], self.before['body_checkpoint']['body']['notes'])
        for field in v.TARGETS:
            expected = self.before['body_checkpoint']['body'][field].replace('西装男子', '小明').replace('短发女子', '林小雨')
            self.assertEqual(result['body'][field], expected)
            self.assertEqual(result['body'][field].count('赵思思'), 1)
        self.assertEqual(self.inputs, self.before)

    def test_all_unresolved_and_partial_resolution_are_allowed(self):
        raw = verdict(self.candidate, False)
        result = self.validate(raw)
        self.assertEqual(result['body'], self.before['body_checkpoint']['body'])
        self.assertEqual(len(result['unresolvedOccurrenceIds']), 9)
        raw['decisions'][0] = verdict(self.candidate)['decisions'][0]
        result = self.validate(raw)
        self.assertEqual(len(result['patches']), 1)
        self.assertEqual(len(result['unresolvedOccurrenceIds']), 8)

    def test_ordinary_completed_body_is_not_eligible(self):
        self.inputs['body_checkpoint']['receipt'].pop('sourceRecovery')
        self.assertIsNone(continuity.build_candidate(**self.inputs))

    def test_missing_adjacent_source_or_unnamed_previous_people_does_not_start_review(self):
        self.inputs['previous_source'] = None
        self.assertIsNone(continuity.build_candidate(**self.inputs))
        self.inputs = fixture()
        for person in self.inputs['previous_source']['persons']:
            person['nameEvidence'] = '本集未出现姓名。'
        self.rebind_sources()
        self.assertIsNone(continuity.build_candidate(**self.inputs))

    def test_future_and_skipped_episode_are_rejected(self):
        for episode in (6, 9):
            with self.subTest(episode=episode):
                self.inputs = fixture()
                self.inputs['previous_source']['episode'] = episode
                self.inputs['previous_receipt']['episode'] = episode
                self.rebind_sources()
                with self.assertRaises(continuity.InvalidContinuity):
                    continuity.build_candidate(**self.inputs)

    def test_flashback_boundary_and_ambiguous_duplicate_labels_are_not_reviewed(self):
        for mode in ('回忆', '转述'):
            self.inputs = fixture()
            self.inputs['target_source']['scenes'][0]['mode'] = mode
            self.rebind_sources()
            self.assertIsNone(continuity.build_candidate(**self.inputs))
        self.inputs = fixture()
        self.inputs['target_source']['persons'].append(deepcopy(self.inputs['target_source']['persons'][0]))
        self.rebind_sources()
        self.assertIsNone(continuity.build_candidate(**self.inputs))

    def test_forged_success_or_media_safe_binding_is_rejected(self):
        mutations = [('status', 'failed'), ('quiescent', False), ('transport', 'gemini-native-video'),
            ('httpRequests', 0), ('finishReason', 'SAFETY'), ('resultSha256', '0' * 64)]
        for field, value in mutations:
            self.inputs = fixture()
            self.inputs['body_checkpoint']['session'][field] = value
            with self.subTest(field=field), self.assertRaises(continuity.InvalidContinuity):
                continuity.build_candidate(**self.inputs)
        for field in ('videoSent', 'imagesSent'):
            self.inputs = fixture()
            self.inputs['body_checkpoint']['receipt']['sourceRecovery'][field] = True
            with self.subTest(field=field), self.assertRaises(continuity.InvalidContinuity):
                continuity.build_candidate(**self.inputs)

    def test_changed_body_source_receipt_and_candidate_fail_closed(self):
        for part in ('body', 'source', 'receipt', 'candidate'):
            self.inputs = fixture()
            candidate = deepcopy(self.candidate)
            if part == 'body': self.inputs['body_checkpoint']['body']['summary'] += '新'
            elif part == 'source': self.inputs['previous_source']['ending'] += '新'
            elif part == 'receipt': self.inputs['previous_receipt']['videoSha256'] = '0' * 64
            else: candidate['candidatePersons'][0]['name'] = '新名字'
            with self.subTest(part=part), self.assertRaises((ValueError, KeyError)):
                self.validate(candidate=candidate)

    def test_no_new_name_surname_or_body_fields_can_be_returned(self):
        for field, value in [('canonicalName', '王小明'), ('body', {'content': '改写'})]:
            raw = verdict(self.candidate)
            raw['decisions'][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError): self.validate(raw)
        raw = verdict(self.candidate)
        raw['decisions'][0]['sourcePersonId'] = '王小明'
        with self.assertRaises(ValueError): self.validate(raw)

    def test_missing_duplicate_wrong_occurrence_and_unresolved_name_are_rejected(self):
        for kind in ('missing', 'duplicate', 'wrong', 'unresolved'):
            raw = verdict(self.candidate)
            if kind == 'missing': raw['decisions'].pop()
            elif kind == 'duplicate': raw['decisions'][-1] = deepcopy(raw['decisions'][0])
            elif kind == 'wrong': raw['decisions'][0]['occurrenceId'] = 'another-span'
            else: raw['decisions'][0]['resolution'] = 'unresolved'
            with self.subTest(kind=kind), self.assertRaises(ValueError): self.validate(raw)

    def test_missing_boundary_name_or_description_and_invented_quote_are_rejected(self):
        for index in range(5):
            raw = verdict(self.candidate)
            raw['decisions'][0]['evidenceRefs'].pop(index)
            with self.subTest(index=index), self.assertRaises(ValueError): self.validate(raw)
        raw = verdict(self.candidate)
        raw['decisions'][0]['evidenceRefs'][0] = 'not-a-source-field'
        with self.assertRaises(ValueError): self.validate(raw)

    def test_name_only_patch_cannot_trigger_general_rewrite_when_length_becomes_invalid(self):
        inputs = fixture()
        body = inputs['body_checkpoint']['body']
        body['summary'] = body['summary'][:45]
        cp = inputs['body_checkpoint']
        cp['receipt']['bodySha256'] = v.digest({key: body[key] for key in ('episode', *v.TARGETS)})
        cp['receipt']['counts'] = {key: v.count(body[key]) for key in v.TARGETS}
        cp['session']['resultSha256'] = cp['session']['callResultSha256'] = v.digest(body)
        # Use character counting rather than raw string slicing to sit on the
        # exact lower bound, leaving no room for shorter observed names.
        missing = 45 - v.count(body['summary'])
        body['summary'] += '情' * missing
        cp['receipt']['bodySha256'] = v.digest({key: body[key] for key in ('episode', *v.TARGETS)})
        cp['receipt']['counts']['summary'] = v.count(body['summary'])
        cp['session']['resultSha256'] = cp['session']['callResultSha256'] = v.digest(body)
        candidate = continuity.build_candidate(**inputs)
        with self.assertRaises(continuity.InvalidContinuity):
            continuity.validate_response(verdict(candidate), candidate, **inputs)


if __name__ == '__main__': unittest.main()
