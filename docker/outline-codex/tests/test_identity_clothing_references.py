"""Clothing references are navigation labels, not typo name anchors."""
import os
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE.parent/'candidate')))
from desktop_identity_conflicts import discover_conflicts


def source(*names):
    return {1: {'persons': [{'name': name, 'description': '在场人物。',
        'nameEvidence': '00:01可见人物。'} for name in names]}}


def body(text):
    return {1: {'episode': 1, 'summary': text, 'synopsis': text, 'content': text,
        'notes': ['旧备注保持原样']}}


class ClothingReferenceTests(unittest.TestCase):
    def test_clothing_label_does_not_anchor_adjacent_prose_fragments(self):
        sources = source('浅蓝衬衫男')
        bodies = body('浅蓝衬衫男来到门前。浅蓝衬衫与深色外套并排，浅蓝衬衫的男子走开。')
        self.assertEqual(discover_conflicts(sources, bodies), [])

    def test_other_clothing_labels_do_not_seed_name_fragments(self):
        for item in ('黑夹克男', '白外套女', '灰马甲男', '绿背心女', '蓝制服男', '红礼服女', '白汗衫男'):
            with self.subTest(label=item):
                prefix = item[:-1]
                self.assertEqual(discover_conflicts(source(item), body(item+'站定，'+prefix+'与同伴离开，'+prefix+'的身影消失。')), [])

    def test_actual_names_containing_clothing_character_remain_suspects(self):
        groups = discover_conflicts(source('林衫', '林杉'), body('林衫来到门前，林杉随后离开。'))
        self.assertEqual([row['variants'] for row in groups], [['林杉', '林衫']])

    def test_shared_surname_suspicions_are_not_silently_removed(self):
        groups = discover_conflicts(source('方晴', '方倩'), body('方晴来到门前，方倩随后离开。'))
        self.assertEqual([row['variants'] for row in groups], [['方倩', '方晴']])

    def test_short_address_suspicions_remain_for_model_resolution(self):
        groups = discover_conflicts(source('小乔', '小桥'), body('小乔来到门前，小桥随后离开。'))
        self.assertEqual([row['variants'] for row in groups], [['小乔', '小桥']])

    def test_input_bodies_and_notes_are_not_changed_by_filter(self):
        from copy import deepcopy
        sources = source('浅蓝衬衫男', '林衫', '林杉')
        bodies = body('浅蓝衬衫男经过。浅蓝衬衫的男子与林衫交谈，林杉离开。')
        before = deepcopy((sources, bodies))
        discover_conflicts(sources, bodies)
        self.assertEqual((sources, bodies), before)


if __name__ == '__main__':
    unittest.main()
