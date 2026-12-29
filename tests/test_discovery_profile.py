import unittest
from datetime import date
from pathlib import Path

import yaml

from myapply.discovery.profile import Search, plan


class Planning(unittest.TestCase):
    def setUp(self):
        self.profile = Search.model_validate(yaml.safe_load(Path("examples/search.yaml").read_text()))

    def test_independent_queries_and_rotation(self):
        queries = plan("adzuna", self.profile)
        self.assertEqual([q["what"] for q in queries[:3]], ["Werkstudent", "Data Science", "Simulation"])
        self.assertIn("where", queries[0])
        self.assertIn("what_and", queries[1])
        self.assertIn("Working Student", [q["what"] for q in queries])
        self.assertIn("Softwareentwicklung", [q["what"] for q in queries])
        self.assertEqual(plan("adzuna", self.profile, 3)[0], queries[3])
        self.assertEqual(len(queries), len({str(x) for x in queries}))

    def test_active_student_jobs_ignore_publication_window_and_previous_run(self):
        expected = [
            {"remote": "remote", "type": "working_student"},
            {"cities": ["Hamburg", "Norderstedt"], "remote": "onsite,hybrid", "type": "working_student"},
        ]
        self.assertEqual(plan("workingstudentjobs", self.profile), expected)
        queries = plan(
            "workingstudentjobs", self.profile, today=date(2026, 9, 15), last_success=date(2026, 9, 14)
        )
        self.assertEqual(queries, expected)
        self.assertEqual(plan("workingstudentjobs", self.profile, 1), expected[::-1])
        self.profile.mandatory.remote_only = True
        self.assertEqual(plan("workingstudentjobs", self.profile), expected[:1])
        self.profile.mandatory.employment = ["internship"]
        self.assertEqual(
            plan("workingstudentjobs", self.profile), [{"remote": "remote", "type": "internship"}]
        )
        self.profile.mandatory.employment.append("student")
        self.assertEqual(plan("workingstudentjobs", self.profile), [{"remote": "remote"}])

    def test_incremental_overlap_and_feeds(self):
        self.profile.mandatory.local_or_remote = False
        queries = plan(
            "workingstudentjobs", self.profile, today=date(2026, 9, 15), last_success=date(2026, 9, 14)
        )
        self.assertEqual(queries[-1], {"since": "2026-09-11", "type": "working_student"})
        self.assertTrue(all("since" not in q for q in queries[:-1]))
        self.assertEqual(plan("arbeitnow", self.profile), [{}])
        self.assertNotIn("job_title_pattern_or", plan("theirstack", self.profile)[0])

    def test_reject_invalid_hours(self):
        with self.assertRaises(ValueError):
            Search(name="test", mandatory={"max_hours": 20}, preferences={"hours": 30})
