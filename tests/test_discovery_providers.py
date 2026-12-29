import unittest
from unittest.mock import patch

import httpx

from myapply.discovery.boards import BOARDS
from myapply.discovery.providers import Limits, retrieve


def run(name, replies, queries=None, **options):
    calls = []

    def respond(request):
        calls.append(request)
        value = replies.pop(0)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, int):
            return httpx.Response(value)
        if isinstance(value, str):
            return httpx.Response(200, text=value)
        return httpx.Response(200, json=value)

    return retrieve(
        BOARDS[name],
        queries or [{}],
        Limits(**options),
        transport=httpx.MockTransport(respond),
        sleep=lambda t: None,
    ), calls


class ProviderTests(unittest.TestCase):
    def test_partial_and_rate_limit(self):
        page = {
            "data": [
                {
                    "slug": "one",
                    "title": "Engineer",
                    "company_name": "A",
                    "url": "https://example.org/a",
                    "description": "<p>Use SQL</p>",
                }
            ],
            "links": {"next": "https://untrusted.example/"},
        }
        result, calls = run("arbeitnow", [page, 429])
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.jobs[0].description, "Use SQL")
        self.assertEqual(result.errors, ["http_429"])
        self.assertEqual(calls[-1].url.host, "www.arbeitnow.com")
        self.assertEqual(calls[-1].url.params["page"], "2")

    def test_failures_are_distinct_from_empty(self):
        for bad in [{}, "<html>", {"jobs": {}}, {"jobs": [], "success": False}, 403]:
            self.assertEqual(run("jobicy", [bad])[0].status, "failed")
        self.assertEqual(run("jobicy", [{"jobs": []}])[0].status, "success")
        self.assertEqual(run("jobicy", [{"jobs": [{}]}])[0].status, "failed")

    def test_retries_charge_budget(self):
        result, _ = run("arbeitnow", [httpx.ReadTimeout("private"), {"data": [], "links": {"next": None}}])
        self.assertEqual((result.status, result.requests), ("success", 2))
        self.assertEqual(run("arbeitnow", [503], requests=1)[0].status, "failed")

    @patch.dict("os.environ", {}, clear=True)
    def test_missing_credentials(self):
        for provider in ("adzuna", "theirstack", "arbeitsagentur"):
            result, calls = run(provider, [])
            self.assertEqual((result.errors, calls), (["missing_credentials"], []))

    @patch.dict("os.environ", {"THEIRSTACK_API_KEY": "sensitive"})
    def test_credits(self):
        result, calls = run("theirstack", [{"data": []}, 500], [{}, {}, {}], credits=4)
        self.assertLessEqual(result.credits_reserved, 4)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("sensitive", str(result.report()))

    def test_cursor_breadth_first(self):
        result, calls = run(
            "jobicy",
            [{"jobs": [], "nextCursor": "abc"}, {"jobs": []}, {"jobs": []}],
            [{"geo": "germany"}, {"geo": "europe"}],
        )
        self.assertEqual([r.url.params["geo"] for r in calls], ["germany", "europe", "germany"])
        self.assertEqual(calls[2].url.params["cursor"], "abc")
        self.assertEqual(result.queries, 2)

    def test_active_city_batches_share_budget_and_preserve_remote_cursor(self):
        names = ["München", "Gütersloh", "Schloß Holte-Stukenbrock", *[f"Town {i}" for i in range(18)]]
        directory = {
            "data": [
                {"name": "Munich", "slug": "munich"},
                {"name": "Gütersloh", "slug": "guetersloh"},
                {"name": "Schloß Holte-Stukenbrock", "slug": "schloss-holte-stukenbrock"},
                *[{"name": name, "slug": f"t{i}"} for i, name in enumerate(names[3:])],
            ]
        }
        queries = [
            {"type": "working_student", "remote": "remote"},
            {
                "cities": [*names, "No live jobs", "Munich"],
                "remote": "onsite,hybrid",
                "type": "working_student",
            },
        ]
        first = {"data": [], "links": {"next": "https://unknown.example/?cursor=a%2Bb&field=tech"}}
        end = {"data": [], "links": {"next": None}}
        result, calls = run("workingstudentjobs", [first, directory, end, end, end], queries, requests=5)
        self.assertEqual(
            (result.status, result.queries, result.pages, result.requests), ("success", 2, 4, 5)
        )
        self.assertTrue(
            all(
                r.url.host == "www.workingstudentjobs.de" and r.url.params["ref"] == "myapply"
                for r in calls
            )
        )
        self.assertEqual(calls[1].url.path, "/api/v1/cities")
        params = [r.url.params for r in calls if r.url.path == "/api/v1/jobs"]
        self.assertTrue(
            all(
                p["type"] == "working_student"
                and p["limit"] == "300"
                and "field" not in p
                and "cities" not in p
                and "since" not in p
                for p in params
            )
        )
        self.assertEqual(len(params[1]["city"].split(",")), 20)
        self.assertTrue(params[1]["city"].startswith("munich,guetersloh,schloss-holte-stukenbrock,"))
        self.assertEqual(params[2]["city"], "t17")
        self.assertEqual((params[3]["remote"], params[3]["cursor"]), ("remote", "a+b"))
        limited, _ = run("workingstudentjobs", [first, directory], queries, requests=2)
        self.assertEqual((limited.status, limited.pending), ("limited", 3))

    def test_empty_directory_match_never_falls_back_to_unfiltered_jobs(self):
        queries = [{"cities": ["Absent"]}]
        result, calls = run("workingstudentjobs", [{"data": [{"name": "Other", "slug": "other"}]}], queries)
        self.assertEqual((result.status, len(calls), result.pages), ("success", 1, 0))
        self.assertEqual(run("workingstudentjobs", [{}], queries)[0].status, "failed")
        self.assertEqual(run("workingstudentjobs", [429], queries)[0].errors, ["http_429"])

    def test_working_student_details_and_nullable_records(self):
        row = {
            "id": "1",
            "url": "https://example.org/job",
            "title": "Werkstudent",
            "company": None,
            "types": ["working_student"],
            "field": "tech",
            "sub_field": "software-engineering",
            "working_mode": "hybrid",
            "first_seen_at": "2025-01-05T00:00:00Z",
            "location": {"city": "Berlin", "country_code": "DE", "latitude": 52.52, "longitude": 13.41},
            "skills": ["Prototyping", "AI Coding Agents"],
            "languages": {"german": "required"},
            "details": {
                "study_fields": ["business_informatics", "data_science"],
                "study_levels": ["master"],
                "min_semester": 2,
                "enrolment": "required",
                "study_fields_or_comparable": True,
                "benefits": ["mentor", "training"],
                "start": {"date": "2027-02"},
                "remote_days_max": 1,
                "hours_per_week": {"min": 12, "max": 20},
            },
        }
        other = dict(row, id="2", working_mode="remote", location=None, details=None)
        third = dict(row, id="3", working_mode="remote", details={"hours_per_week": {"max": 20}})
        fourth = dict(row, id="4", details={"hours_per_week": {"min": 24}, "start": {"asap": True}})
        page = {"data": [row, other, third, fourth], "links": {"next": None}}
        result, _ = run("workingstudentjobs", [page])
        self.assertEqual(result.status, "success")
        local, unknown, remote, high = result.jobs
        self.assertEqual(
            (local.hours, local.start, local.benefits), ("12-20", "2027-02", ["mentor", "training"])
        )
        self.assertEqual(local.study_fields, ["business_informatics", "data_science"])
        self.assertEqual(
            (local.study_levels, local.min_semester, local.enrolment, local.study_fields_or_comparable),
            (["master"], 2, "required", True),
        )
        self.assertEqual(
            (local.latitude, local.longitude, local.country_code, local.countries), (52.52, 13.41, "DE", [])
        )
        self.assertEqual(local.remote_days_max, 1)
        self.assertIn("software engineering", local.description)
        self.assertNotIn("data_science", local.description)
        self.assertNotIn("training", local.description)
        self.assertEqual(local.published, row["first_seen_at"])
        self.assertEqual(
            (unknown.hours, unknown.company, unknown.study_fields, unknown.countries), ("", "", [], [])
        )
        self.assertEqual((remote.countries, remote.hours), (["DE"], "<=20"))
        self.assertEqual((high.hours, high.start), ("24+", "asap"))
