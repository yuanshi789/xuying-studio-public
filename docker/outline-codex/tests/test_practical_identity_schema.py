import unittest

from desktop_practical_identity import PROTOCOL, response_schema


class PracticalIdentitySchemaTests(unittest.TestCase):
    def material(self):
        return {'protocol': PROTOCOL, 'groups': [{'id': 'group-1'}],
            'maxVideoTargets': 3}

    def test_text_review_can_request_one_video_episode(self):
        properties = response_schema(self.material())['properties']['decisions']['items']['properties']
        self.assertEqual(properties['action']['enum'], ['retain', 'patch', 'needs_video'])
        self.assertEqual(properties['episodes']['maxItems'], 3)

    def test_bound_video_review_must_end_with_retain_or_patch(self):
        properties = response_schema(self.material(), video_episode=101)['properties']['decisions']['items']['properties']
        self.assertEqual(properties['action']['enum'], ['retain', 'patch'])
        self.assertEqual(properties['episodes']['maxItems'], 0)


if __name__ == '__main__':
    unittest.main()
