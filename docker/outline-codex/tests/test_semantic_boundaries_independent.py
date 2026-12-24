"""Independent negative checks; synthetic HTTP only, never production repair."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

A = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(A / 'semantic-recovery-tests'))
import test_semantic_completion_native as fixture
import desktop_semantic_recovery_runtime as runtime
import desktop_semantic_recovery as pure
import desktop_identity_name_evidence as names
from run_store import RunnerError


class IndependentSemanticBoundaries(unittest.TestCase):
    def setUp(self):
        self.f = fixture.SemanticCompletionNative('test_name_completion_commits_and_receipt_restores')
        self.f.setUp()
    def tearDown(self):
        self.f.tearDown()

    def assert_bad_receipt(self, mutate):
        self.f.resolve()
        h = self.f.h
        receipt = deepcopy(h.flow.body_records[1])
        mutate(receipt['derivation']['adaptiveEvidence']['extension'][pure.KEY]['1']['requests'][0])
        self.assertFalse(h.flow.restore_session_valid(h.flow.sessions[receipt['session']], receipt,
            h.flow.bodies[1], h.ctx.run_id))
        h.no_http()

    def test_native_semantic_result_binding_cannot_be_changed(self):
        self.assert_bad_receipt(lambda record: record.update(sessionSha256='0' * 64))

    def test_requested_original_body_cannot_be_replaced(self):
        self.assert_bad_receipt(lambda record: record['beforeBody'].update(notes=['外加笔记']))

    def test_supported_mapping_cannot_be_resubmitted_in_response(self):
        self.f.relation = True
        def mutate(raw, material):
            frozen = next(row for row in material['parentDecision']['decisions'] if row['resolution'] == 'supported')
            raw['decisions'].append(self.f.supported(frozen, material))
        self.f.mutate = mutate
        with self.assertRaises((ValueError, RunnerError)):
            self.f.resolve()
        self.assertEqual(self.f.h.flow.bodies[1], self.f.h.base)
        self.f.h.no_http(fails=True)

    def test_relationship_edit_without_direct_scene_pointer_is_rejected(self):
        self.f.relation = True
        self.f.mutate = lambda raw, material: raw['attributionCorrections'][0].update(sceneEvidence=[])
        with self.assertRaises((ValueError, RunnerError)):
            self.f.resolve()
        self.assertEqual(self.f.h.flow.bodies[1], self.f.h.base)

    def test_duplicate_frozen_occurrence_token_is_rejected(self):
        self.f.relation = True
        def mutate(raw, material):
            token = pure.TOKEN.search(raw['edits'][0]['after']).group(0)
            raw['edits'][0]['after'] += token
        self.f.mutate = mutate
        with self.assertRaises((ValueError, RunnerError)):
            self.f.resolve()
        self.assertEqual(self.f.h.flow.bodies[1], self.f.h.base)

    def test_edit_without_target_scene_pointer_is_rejected(self):
        self.f.relation = True
        self.f.mutate = lambda raw, material: raw['edits'][0].update(sceneEvidence=[])
        with self.assertRaises((ValueError, RunnerError)):
            self.f.resolve()
        self.assertEqual(self.f.h.flow.bodies[1], self.f.h.base)

    def test_edit_without_unresolved_dependency_is_rejected(self):
        self.f.relation = True
        self.f.mutate = lambda raw, material: raw['edits'][0].update(dependencyOccurrenceIds=[])
        with self.assertRaises((ValueError, RunnerError)):
            self.f.resolve()
        self.assertEqual(self.f.h.flow.bodies[1], self.f.h.base)

    def test_relationship_without_actual_scene_quote_is_rejected(self):
        self.f.relation = True
        self.f.mutate = lambda raw, material: raw['attributionCorrections'][0]['sceneEvidence'][0].update(quote=' ')
        with self.assertRaises((ValueError, RunnerError)):
            self.f.resolve()
        self.assertEqual(self.f.h.flow.bodies[1], self.f.h.base)

    def test_more_than_48_authenticated_catalog_images_never_silently_drop(self):
        frame = self.f.h.frame(1, .25)
        rows = []
        for index in range(49):
            original = {**frame, 'episode': index + 1, 'timeSeconds': index + .25,
                'frameId': 'global-' + str(index), 'videoSha256': str(index).zfill(64)}
            rows.append({'frame': original, 'visibleTexts': ['独立目录姓名'], 'reference': {}})
        with self.assertRaises(RunnerError):
            runtime.select_frames({'frames': [], 'targetEpisode': 80}, {'decisions': []}, rows)

    def test_actual_r9_catalog_and_three_field_scope_come_from_business_inputs(self):
        report = json.loads((Path(__file__).resolve().parent / 'real-r9-projection-report.json').read_text())
        for target in (68, 70):
            projection = json.loads((Path(__file__).resolve().parent / f'real-r9-{target}-request-projection-private.json').read_text())
            record = projection['record']
            catalog_keys = {names.frame_key(row['frame']) for row in record['nameCatalog']}
            selected_keys = {names.frame_key(row) for row in record['frames']}
            self.assertTrue(catalog_keys <= selected_keys)
            self.assertTrue(any(row['frame']['episode'] < target - 2 for row in record['nameCatalog']))
            self.assertEqual(len(record['frames']), report['targets'][str(target)]['attachedFrames'])
            scopes = pure.scoped_sentences(record['beforeBody'], record['group'])
            self.assertTrue(all(scopes[field] for field in ('summary', 'synopsis', 'content')))
            self.assertNotIn('notes', scopes)
            raw_ids = {row['occurrenceId'] for row in record['parentDecision']['decisions'] if row['resolution'] == 'unresolved'}
            response_ids = set(pure.schema(record)['properties']['decisions']['items']['properties']['occurrenceId']['enum'])
            self.assertEqual(response_ids, raw_ids)


if __name__ == '__main__':
    unittest.main()
