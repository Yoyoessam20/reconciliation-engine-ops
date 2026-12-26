"""Checks the scoring arithmetic on a tiny SYNTHETIC example."""
import unittest

from evaluate import metrics, score


def row(kind, record_id, difficulty=None):
    return {"anomaly_type": kind, "table_name": "t", "record_id": record_id,
            "difficulty": difficulty}


class ScoreTest(unittest.TestCase):
    def test_wrong_type_on_right_record_is_not_correct(self):
        truth = [row("a", 1, "obvious"), row("a", 2, "hidden")]
        findings = [row("a", 1), row("b", 2), row("a", 3)]
        by_type, by_tier = score([(truth, findings)])
        self.assertEqual(by_type["a"], {"planted": 2, "reported": 2, "correct": 1})
        self.assertEqual(by_type["b"], {"planted": 0, "reported": 1, "correct": 0})
        self.assertEqual(by_tier["hidden"], {"planted": 1, "correct": 0})
        self.assertEqual(metrics(by_type["a"]), (0.5, 0.5, 0.5))


if __name__ == "__main__":
    unittest.main()
