from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, os.environ.get('OUTLINE_IDENTITY_RUNTIME') or str(HERE.parent / 'candidate'))
import desktop_entity_conflicts as entities
import validation as v


def body(episode, name):
    prefix = f'她在{name}工作。'
    return {'kind': 'episode_body', 'episode': episode, 'notes': ['未核实的提示不作事实'],
        **{field: prefix + '事' * (target - v.count(prefix)) for field, target in
            (('summary', 50), ('synopsis', 200), ('content', 500))}}


class EntityConflictTests(unittest.TestCase):
    def setUp(self):
        self.bodies = {1: body(1, '宏盛集团'), 2: body(2, '宏胜集团')}
        self.sources = {ep: {'episode': ep, 'persons': [], 'scenes': [{'start': 1, 'end': 8,
            'description': f'她来到{name}。', 'dialogue': f'欢迎加入{name}。'}],
            'ending': '', 'uncertainties': []} for ep, name in ((1, '宏盛集团'), (2, '宏胜集团'))}
        self.videos = {ep: {'episode': ep, 'sha256': str(ep) * 64, 'durationSeconds': 10}
            for ep in self.sources}
        self.bindings = {str(ep): {'observationSha256': v.digest(source),
            'sourceReceiptSha256': 'b' * 64, 'videoSha256': self.videos[ep]['sha256']}
            for ep, source in self.sources.items()}
        self.frames = [{'frameId': f'f{ep}', 'episode': ep, 'timeSeconds': 3,
            'path': f'/synthetic/{ep}.png', 'sha256': 'c' * 64,
            'videoSha256': self.videos[ep]['sha256']} for ep in self.sources]

    def material(self):
        return entities.contract(entities.discover(self.sources, self.bodies, self.videos),
            self.bodies, self.bindings, self.frames)

    def decisions(self, material, mode='keep'):
        output = {'kind': entities.KIND, 'decisions': []}
        for group in material['groups']:
            rows = []
            candidate = next(row for row in group['candidates'] if row['name'] == '宏盛集团')
            for row in group['occurrences']:
                replace = mode == 'replace' and row['variant'] == '宏胜集团'
                rows.append({'occurrenceId': row['occurrenceId'],
                    'decision': 'replace' if replace else mode if mode == 'unresolved' else 'keep',
                    'candidateId': candidate['candidateId'] if replace else '', 'reason': 'synthetic visible evidence',
                    'evidence': [] if mode == 'unresolved' else [{'frameId': 'f1' if replace else f'f{row["episode"]}',
                        'quote': candidate['name'] if replace else row['variant']}]})
            output['decisions'].append({'groupId': group['id'], 'occurrences': rows})
        return output

    def test_suffix_candidates_are_exact_not_elected_by_frequency(self):
        groups = entities.discover(self.sources, self.bodies, self.videos)
        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual(group['variants'], ['宏盛集团', '宏胜集团'])
        self.assertEqual(len(group['occurrences']), 6)
        for row in group['occurrences']:
            self.assertEqual(self.bodies[row['episode']][row['field']][row['start']:row['end']], row['variant'])
        self.assertNotIn('canonicalName', group)

    def test_same_company_with_different_grammatical_prefixes_is_not_a_conflict(self):
        for left, right in [('她就职于宏盛集团。', '他来到宏盛集团。'),
                ('我看中宏盛集团。', '她看好宏盛集团。'),
                ('刚加入了宏盛集团。', '她在宏盛集团上班。'),
                ('他离开宏盛集团。', '她走进宏盛集团。')]:
            bodies = {1: {**self.bodies[1], 'summary': left}, 2: {**self.bodies[1], 'summary': right}}
            self.assertEqual(entities.discover({}, bodies, self.videos), [])
            with self.subTest(left=left):
                self.assertEqual([row['variant'] for row in entities._spans(left)], ['宏盛集团'])
                self.assertEqual([row['variant'] for row in entities._spans(right)], ['宏盛集团'])

    def test_generic_company_references_do_not_create_proper_names(self):
        for text in ('他的公司', '她的公司', '一家医院', '那家医院', '这家公司', '上市公司', '国有银行', '附近酒店',
                '将主人带入酒店', '将主人带进酒店', '主角入住酒店', '送朋友返回医院', '他们约在广场'):
            with self.subTest(text=text): self.assertEqual(entities._spans(text), [])

    def test_similar_but_distinct_entities_can_all_be_kept_with_original_evidence(self):
        material = self.material()
        result = entities.validate(self.decisions(material), material)
        self.assertEqual(result['plans'], [])
        self.assertEqual(result['unresolvedOccurrenceIds'], [])
        self.assertEqual(entities.apply([], self.bodies, 10)['bodies'], self.bodies)

    def test_no_majority_or_global_replacement_when_same_token_has_distinct_context(self):
        material = self.material()
        raw = self.decisions(material, 'replace')
        second = next(row for row in raw['decisions'][0]['occurrences'] if row['decision'] == 'replace')
        second.update(decision='keep', candidateId='', evidence=[{'frameId': 'f2', 'quote': '宏胜集团'}])
        checked = entities.validate(raw, material)
        result = entities.apply(checked['plans'], self.bodies, 10)
        self.assertEqual(len(result['patches']), 2)
        self.assertIn('宏胜集团', result['bodies'][2]['summary'])
        self.assertIn('宏盛集团', result['bodies'][2]['content'])
        self.assertEqual(result['bodies'][1], self.bodies[1])
        self.assertEqual(result['bodies'][2]['notes'], self.bodies[2]['notes'])

    def test_notes_and_ending_without_timestamp_cannot_create_source_windows(self):
        source = deepcopy(self.sources)
        for value in source.values(): value['scenes'] = []; value['ending'] = '她来到宏盛集团。'
        unresolved = entities.discover(source, self.bodies, self.videos)
        self.assertEqual(len(unresolved), 1)
        self.assertTrue(unresolved[0]['nameEvidenceMissing'])
        self.assertFalse(unresolved[0]['navigationAvailable'])
        self.assertEqual(unresolved[0]['windows'], [])
        bodies = {1: body(1, '宏盛集团')}
        bodies[1]['notes'] += ['第2集“宏胜集团”可能有错']
        self.assertEqual(entities.discover({1: self.sources[1]}, bodies, self.videos), [])

    def test_missing_source_name_keeps_suspicion_and_only_uses_marked_scene_navigation(self):
        sources = deepcopy(self.sources)
        for source in sources.values():
            source['scenes'][0].update(description='两人在走廊交谈。', dialogue='你好。')
        groups = entities.discover(sources, self.bodies, self.videos)
        self.assertEqual(len(groups), 1)
        self.assertTrue(groups[0]['nameEvidenceMissing'])
        self.assertTrue(groups[0]['navigationAvailable'])
        for window in groups[0]['windows']:
            self.assertTrue(window['navigationOnly'])
            self.assertFalse(window['nameObserved'])
            self.assertIsNone(window['variant'])

    def test_successful_patch_only_changes_authorized_slices_and_keeps_lengths(self):
        material = self.material()
        result = entities.apply(entities.validate(self.decisions(material, 'replace'), material)['plans'], self.bodies, 10)
        self.assertEqual(result['changedEpisodes'], [2])
        for field in entities.FIELDS:
            self.assertEqual(result['bodies'][2][field], self.bodies[2][field].replace('宏胜集团', '宏盛集团'))
            self.assertEqual(v.count(result['bodies'][2][field]), v.count(self.bodies[2][field]))
        self.assertEqual(result['bodies'][2]['notes'], self.bodies[2]['notes'])

    def test_unresolved_is_distinct_from_keep_and_contains_no_patch(self):
        material = self.material()
        result = entities.validate(self.decisions(material, 'unresolved'), material)
        self.assertEqual(len(result['unresolvedOccurrenceIds']), 6)
        self.assertEqual(result['plans'], [])

    def test_keep_without_original_spelling_evidence_is_not_resolution(self):
        material = self.material()
        for evidence in ([], [{'frameId': 'f1', 'quote': '没有原字形'}]):
            raw = self.decisions(material)
            raw['decisions'][0]['occurrences'][0]['evidence'] = evidence
            with self.assertRaises(ValueError): entities.validate(raw, material)

    def test_wrong_candidate_wrong_frame_or_missing_quote_rejects_replacement(self):
        material = self.material()
        for field, value in [('candidateId', 'invented'), ('evidence', []),
                ('evidence', [{'frameId': 'f1', 'quote': '宏胜集团'}]),
                ('evidence', [{'frameId': 'not-attached', 'quote': '宏盛集团'}])]:
            raw = self.decisions(material, 'replace')
            row = next(row for row in raw['decisions'][0]['occurrences'] if row['decision'] == 'replace')
            row[field] = value
            with self.subTest(field=field), self.assertRaises((ValueError, v.InvalidOutput)):
                entities.validate(raw, material)

    def test_missing_or_duplicate_occurrences_and_group_rejected(self):
        material = self.material()
        for mode in ('missing', 'duplicate', 'group'):
            raw = self.decisions(material)
            if mode == 'missing': raw['decisions'][0]['occurrences'].pop()
            if mode == 'duplicate': raw['decisions'][0]['occurrences'].append(deepcopy(raw['decisions'][0]['occurrences'][0]))
            if mode == 'group': raw['decisions'][0]['groupId'] = 'unknown'
            with self.subTest(mode=mode), self.assertRaises((ValueError, v.InvalidOutput)):
                entities.validate(raw, material)

    def test_contract_rejects_changed_source_receipt_video_time_or_body(self):
        groups = entities.discover(self.sources, self.bodies, self.videos)
        for mutation in ('source', 'receipt', 'video', 'time', 'body'):
            bindings, frames, bodies = deepcopy(self.bindings), deepcopy(self.frames), deepcopy(self.bodies)
            if mutation == 'source': bindings['1']['observationSha256'] = 'e' * 64
            if mutation == 'receipt': bindings['1']['sourceReceiptSha256'] = ''
            if mutation == 'video': frames[0]['videoSha256'] = 'f' * 64
            if mutation == 'time': frames[0]['timeSeconds'] = 9
            if mutation == 'body': bodies[1]['summary'] += '改'
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                entities.contract(groups, bodies, bindings, frames)

    def test_atomic_apply_rejects_changed_body_overlap_notes_and_length(self):
        material = self.material()
        plans = entities.validate(self.decisions(material, 'replace'), material)['plans']
        for mode in ('hash', 'overlap', 'notes', 'length'):
            changed = deepcopy(plans)
            if mode == 'hash': changed[0]['bodySha256'] = '0' * 64
            if mode == 'overlap': changed.append(deepcopy(changed[0]))
            if mode == 'notes': changed[0]['field'] = 'notes.0'
            if mode == 'length': changed[0]['canonicalName'] += '新'
            with self.subTest(mode=mode), self.assertRaises(ValueError): entities.apply(changed, self.bodies, 10)
        self.assertEqual(self.bodies[2], body(2, '宏胜集团'))

    def test_contract_tampering_cannot_be_silently_reused(self):
        material = self.material(); raw = self.decisions(material)
        material['originalFrames'][0]['sha256'] = 'f' * 64
        with self.assertRaises(ValueError): entities.validate(raw, material)

    def test_long_names_locations_and_sources_not_persons(self):
        bodies = {1: body(1, '星辰科技集团'), 2: body(2, '星晨科技集团')}
        sources = {1: {**self.sources[1], 'scenes': [{'start': 0, 'end': 8,
            'description': '她任职于星辰科技集团。', 'dialogue': ''}]}}
        groups = entities.discover(sources, bodies, self.videos)
        self.assertEqual(groups[0]['variants'], ['星晨科技集团', '星辰科技集团'])
        bodies = {1: body(1, '云峰山庄'), 2: body(2, '云锋山庄')}
        sources[1]['scenes'][0]['description'] = '她来到云峰山庄。'
        self.assertEqual(len(entities.discover(sources, bodies, self.videos)), 1)


if __name__ == '__main__': unittest.main(verbosity=2)
