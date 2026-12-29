import unittest
from pathlib import Path

from myapply.claim_review import classify
from myapply.data import Profile, load_yaml
from myapply.experiments import simple_cv


class ClaimReview(unittest.TestCase):
    def setUp(self):
        self.evidence = {
            "thesis": dict(section="education", text="Python optimization in a bachelor thesis."),
            "work": dict(
                section="roles", text="Three years of professional experience with SQL. 2022-2025."
            ),
            "student": dict(section="education", text="Master's degree in progress"),
            "language": dict(section="skills", text="English C1, German B2"),
            "de": dict(section="skills", text="German B2"),
        }

    def check(self, claim, *ids):
        return classify(claim, ids, self.evidence)[0]

    def test_scope_and_duration_cannot_be_combined(self):
        self.assertEqual(self.check("I implemented Python optimization in my thesis.", "thesis"), "linked")
        self.assertEqual(
            self.check("Three years of professional Python experience.", "work", "thesis"), "unsupported"
        )
        self.assertEqual(self.check("Three years of professional SQL experience.", "work"), "linked")
        self.assertEqual(self.check("I compiled SQL queries.", "work"), "linked")
        self.assertEqual(self.check("I led a Python project.", "thesis"), "unsupported")
        self.assertEqual(self.check("I developed in SQL in 2020.", "work"), "unsupported")
        self.assertEqual(self.check("I managed 20 people.", "work"), "unsupported")
        self.assertEqual(self.check("I developed SQL research tools.", "work"), "unsupported")

    def test_degree_language_and_prose(self):
        self.assertEqual(self.check("I graduated with a master's degree.", "student"), "contradiction")
        self.assertEqual(self.check("German C1", "de"), "contradiction")
        self.assertEqual(self.check("German C1", "language"), "contradiction")
        self.assertEqual(self.check("I would like to learn SQL."), "style")
        self.assertEqual(self.check("I implemented the workflow.", "work"), "ambiguous")

    def test_simplified_cv_reuses_scoped_facts(self):
        profile = load_yaml(Path("examples/profile.yaml"), Profile)
        evidence = profile.evidence(application_only=True)
        cv = simple_cv(profile, evidence, list(reversed(evidence)))
        self.assertEqual(cv.roles[0].bullets[0].evidence_ids, ["check-documentation"])
        self.assertEqual(cv.summary.evidence_ids, ["automation-interest"])
        self.assertNotIn("private-fixture", cv.model_dump_json())
