"""New witness pixels must survive ordinal collisions and a full old page."""
from copy import deepcopy
import os
import sys
from pathlib import Path
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME',
    str(Path(__file__).resolve().parents[1] / 'candidate')))
from desktop_agent_workflow import DesktopWorkflow
import validation as v


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.flow = DesktopWorkflow.__new__(DesktopWorkflow)
        self.flow.active = lambda: None
        self.flow.videos = {ep: {'episode': ep, 'durationSeconds': 120, 'sha256': str(ep) * 64}
            for ep in (1, 2, 3)}
        self.flow.preloaded_frame = lambda ep, time: {'episode': ep, 'timeSeconds': time,
            'sha256': v.digest((ep, time)), 'videoSha256': self.flow.videos[ep]['sha256'],
            'path': f'/original/{ep}-{time}.png'}

    def group(self, ident='a', ep=1, times='1秒、3秒、5秒'):
        return {'id': ident, 'sourcePersons': [{'episode': ep,
            'person': {'name': '林清', 'nameEvidence': times}}]}

    def test_scope_does_not_change_pixel_id(self):
        a, _ = self.flow.identity_evidence_frames([self.group()], prefix='first-')
        b, _ = self.flow.identity_evidence_frames([self.group()], prefix='second-')
        self.assertEqual(a, b)
        self.assertTrue(all(r['frameId'].startswith('identity-pixel-') for r in a))

    def test_new_round_no_longer_shadows_previous_round(self):
        first, _ = self.flow.identity_evidence_frames([self.group()], prefix='identity-retry-frame-')
        second, _ = self.flow.identity_evidence_frames([self.group(ep=2)], existing=first,
            prefix='identity-retry-frame-')
        self.assertTrue({r['frameId'] for r in first}.isdisjoint(r['frameId'] for r in second))
        rows = first + second
        attached = self.flow.identity_attached_frames([{'id':'a','allowedFrameIds':[r['frameId'] for r in rows]}],
            rows, preferred=second)
        self.assertEqual(second, attached[:len(second)])

    def test_different_pixels_with_same_legacy_id_fail_closed(self):
        a = {'frameId': 'retry-1', **self.flow.preloaded_frame(1, 1.)}
        b = {'frameId': 'retry-1', **self.flow.preloaded_frame(2, 1.)}
        with self.assertRaisesRegex(v.InvalidOutput, '禁止静默丢弃'):
            self.flow.identity_attached_frames([{'id':'a','allowedFrameIds':['retry-1']}], [a,b])

    def test_new_images_prioritized_with_fairness_and_cap(self):
        rows, fresh, groups = [], [], []
        for ep in (1, 2, 3):
            old = [{'frameId':f'{ep}-old-{n}', **self.flow.preloaded_frame(ep, float(n))} for n in range(15)]
            new = {'frameId':f'{ep}-new', **self.flow.preloaded_frame(ep, 30.)}
            rows.extend(old + [new]); fresh.append(new)
            groups.append({'id':str(ep), 'allowedFrameIds':[r['frameId'] for r in old+[new]]})
        before = deepcopy(rows)
        attached = self.flow.identity_attached_frames(groups, rows, preferred=fresh)
        self.assertEqual(fresh, attached[:3]); self.assertEqual(24, len(attached))
        self.assertEqual(24, len({r['frameId'] for r in attached})); self.assertEqual(rows, before)
        self.assertEqual({1:8,2:8,3:8}, {ep:sum(r['episode']==ep for r in attached) for ep in (1,2,3)})

    def test_duplicate_identical_frame_attached_once(self):
        row={'frameId':'same', **self.flow.preloaded_frame(1,1.)}
        result=self.flow.identity_attached_frames([{'id':'a','allowedFrameIds':['same']}], [row,deepcopy(row)])
        self.assertEqual([row], result)


if __name__ == '__main__':
    unittest.main()
