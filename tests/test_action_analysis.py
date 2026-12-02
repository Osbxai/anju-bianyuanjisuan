import unittest

from device_agent.vision.action_analysis import analyze_actions


class ActionTests(unittest.TestCase):
    def points(self):
        p = [[0.5, 0.5, 0.9] for _ in range(17)]
        p[9] = [0.3, 0.8, 0.9]
        p[10] = [0.7, 0.8, 0.9]
        return p

    def test_raise_each_hand_and_both(self):
        for indices, expected in [
            ([9], "left_hand_up"),
            ([10], "right_hand_up"),
            ([9, 10], "both_hands_up"),
        ]:
            p = self.points()
            for i in indices:
                p[i][1] = 0.2
            self.assertEqual(analyze_actions([p])["code"], expected)

    def test_occlusion_not_negative(self):
        p = self.points()
        p[9][2] = 0.1
        self.assertEqual(analyze_actions([p])["code"], "unknown")

    def test_visible_lowered_hands(self):
        self.assertEqual(analyze_actions([self.points()])["code"], "hands_not_raised")

    def test_multiple_people_supported(self):
        lowered = self.points()
        raised = self.points()
        raised[9][1] = 0.2
        self.assertEqual(analyze_actions([lowered, lowered])["code"], "hands_not_raised")
        self.assertEqual(analyze_actions([lowered, raised])["code"], "left_hand_up")
