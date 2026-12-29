import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import httpx
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from myapply.automation.config import Settings
from myapply.automation.generation import generate
from myapply.automation.service import create_app
from myapply.automation.store import Store
from myapply.data import ApplyError
from myapply.discovery.cli import dispatch, parser
from myapply.discovery.engine import run, shortlist, tasks
from myapply.discovery.profile import Search, SignalGroup
from myapply.discovery.providers import Batch, Vacancy, retrieve
from myapply.discovery.store import Ledger


class DiscoveryWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = Ledger(self.root / "ledger.db")
        self.addCleanup(self.ledger.db.close)
        self.job = Vacancy(
            title="Working Student Python",
            external_id="x",
            url="https://jobs.lever.co/test/x",
            description="Python. 16 hours/week.",
        )
        self.search = Search(
            name="test",
            preferences={"interests": ["Python"]},
            providers={"adzuna": {}, "arbeitnow": {}, "lever": {}},
            mandatory={"countries": ["DE"]},
        )
        (self.root / ".private").mkdir()
        (self.root / ".private/search.yaml").write_text(self.search.model_dump_json())

    def call(self, *args):
        return dispatch(parser().parse_args(["--root", str(self.root), *args]), self.ledger)

    def test_isolation_reports_and_schedule(self):
        def fetch(provider, queries, limits):
            if provider.credentials:
                raise RuntimeError("secret")
            return Batch(jobs=[self.job], queries=1, requests=1, pages=1)

        result = run(self.ledger, self.search, {}, fetch=fetch)
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual((result["status"], result["new"]), ("partial", 1))
        self.assertEqual(result["sources"]["arbeitnow"]["marginal"], 1)
        self.assertEqual(run(self.ledger, self.search, {}, fetch=fetch)["status"], "skipped")
        self.assertEqual(len(shortlist(self.ledger, self.search, {})), 1)
        key = self.call("shortlist")[0]["id"]
        self.call("feedback", key, "dismiss")
        self.assertEqual(self.call("shortlist"), [])
        self.assertEqual(self.call("metrics")[0]["dismissed"], 1)
        self.call("feedback", key, "save")
        self.assertEqual(self.call("metrics")[0]["dismissed"], 0)
        self.assertEqual(self.call("metrics")[0]["saved"], 1)
        self.assertEqual(len(self.call("shortlist", "--all")), 1)
        self.assertFalse((self.root / ".private/automation").exists())
        self.assertEqual(self.call("employers")[0]["active"], 0)

    def test_employers_rotate_and_respect_profile(self):
        self.search.employer_limit = 1
        self.ledger.watch("lever:A", profile="other")
        self.ledger.watch("lever:B", priority=3)
        self.ledger.watch("lever:C")
        for expected in ["lever:B", "lever:C"]:
            todo, _ = tasks(self.ledger, self.search, only="lever")
            self.assertEqual(todo[0].source, expected)
            run(self.ledger, self.search, {}, only="lever", fetch=lambda *a: Batch(pages=1))

    def test_remote_inventory_revisits_older_roles_across_fields(self):
        profile = Search(
            name="remote",
            mandatory={
                "remote_only": True,
                "employment": ["student"],
                "countries": ["DE"],
                "max_hours": 20,
            },
            preferences={"hours": 15, "development": ["Training"]},
            providers={"workingstudentjobs": {"requests": 2, "pages": 2}},
            interest_points={"IT Governance": 15, "Prototyping": 15},
            skill_terms=["Wirtschaftsinformatik", "GDPR", "AI Coding Agents"],
            synonyms={
                "IT Governance": ["ISO 27001"],
                "Wirtschaftsinformatik": ["Business Informatics"],
                "GDPR": ["DSGVO"],
                "AI Coding Agents": ["Coding assistant"],
            },
            transferable={"Committee work": {"roles": ["IT Governance"], "evidence": ["Committee"]}},
        )
        evidence = {
            "course": ("academic", "Wirtschaftsinformatik"),
            "service": ("transferable", "Committee"),
            "tool": ("transferable", "Coding assistant"),
        }
        privacy = {
            "id": "p",
            "title": "Werkstudent Data Privacy",
            "url": "https://example.org/p",
            "field": "legal",
            "sub_field": "data-privacy",
            "skills": ["ISO 27001", "DSGVO"],
            "types": ["working_student"],
            "working_mode": "remote",
            "languages": {"german": "required"},
            "details": {"study_fields": ["law", "business_informatics"], "benefits": ["training"]},
        }
        tech = dict(
            privacy,
            id="t",
            title="Working Student Engineer",
            url="https://example.org/t",
            field="tech",
            sub_field="software-engineering",
            first_seen_at="2020-01-01T00:00:00Z",
            skills=["Prototyping", "AI Coding Agents"],
            details={"study_fields": ["business_informatics"], "hours_per_week": {"min": 12, "max": 20}},
        )
        params = []

        def respond(request):
            params.append(request.url.params)
            second = "cursor" in request.url.params
            return httpx.Response(
                200,
                json={
                    "data": [tech if second else privacy],
                    "links": {"next": None if second else "https://example.org/?cursor=two"},
                },
            )

        def fetch(provider, queries, limits):
            return retrieve(
                provider, queries, limits, transport=httpx.MockTransport(respond), sleep=lambda t: None
            )

        profile.providers["workingstudentjobs"].pages = 1
        self.assertEqual(run(self.ledger, profile, evidence, fetch=fetch)["status"], "limited")
        profile.providers["workingstudentjobs"].pages = 2
        result = run(self.ledger, profile, evidence, refresh=True, fetch=fetch)
        self.assertEqual((result["status"], result["new"], result["shortlisted"]), ("success", 1, 2))
        self.assertTrue(
            all(
                q["remote"] == "remote"
                and q["type"] == "working_student"
                and "since" not in q
                and "field" not in q
                for q in params
            )
        )
        first, second = shortlist(self.ledger, profile, evidence)
        self.assertEqual((first["score"], second["score"]), (68, 67))
        self.assertEqual(first["support"]["hours"], [[12, 20]])
        self.assertEqual(second["support"]["study_field"], "Wirtschaftsinformatik")
        self.assertEqual(second["support"]["unconfirmed_skills"], ["GDPR"])
        self.assertIn("Committee work", second["support"]["transferable"])
        self.assertIn("hours_unknown", second["review"])
        self.assertIn("remote_country_unclear", second["review"])

    def test_html_includes_all_matches_and_reports_explicit_limits(self):
        jobs = [
            self.job.model_copy(update={"external_id": str(i), "url": f"https://example.org/{i}"})
            for i in range(22)
        ]
        run(self.ledger, self.search, {}, only="arbeitnow", fetch=lambda *a: Batch(jobs=jobs))
        self.assertEqual(len(self.call("shortlist")), 20)
        self.assertEqual(self.call("shortlist", "--html")["shown"], 22)
        limited = self.call("shortlist", "--html", "--limit", "3")
        self.assertIn("3 of 22 shown", Path(limited["file"]).read_text())

    def test_latest_html_ranks_before_limiting_and_keeps_dated_snapshots(self):
        self.search.min_score = -100
        self.search.matching.activity["design"] = SignalGroup(weight=1, positive=["design models"])
        (self.root / ".private/search.yaml").write_text(self.search.model_dump_json())
        jobs = [
            self.job,
            self.job.model_copy(
                update={
                    "title": "Working Student Design",
                    "external_id": "design",
                    "url": "https://example.org/design",
                    "description": "Tasks: Design models.",
                }
            ),
        ]
        run(self.ledger, self.search, {}, only="arbeitnow", fetch=lambda *a: Batch(jobs=jobs))
        with patch("myapply.discovery.report.date") as clock:
            clock.today.return_value.isoformat.return_value = "2026-01-01"
            first = self.call("shortlist", "--html")
            latest = Path(first["latest"])
            snapshot = latest.read_bytes()
            clock.today.return_value.isoformat.return_value = "2026-01-02"
            second = self.call("--scoring", "enhanced", "shortlist", "--html", "--limit", "1")
        self.assertEqual(second["latest"], str(latest))
        self.assertEqual(Path(first["file"]).read_bytes(), snapshot)
        self.assertEqual(Path(second["file"]).read_bytes(), latest.read_bytes())
        page = BeautifulSoup(latest.read_text(), "html.parser")
        self.assertEqual(page.select_one(".ranking.default")["id"], "enhanced")
        expected = {}
        for mode in ("legacy", "enhanced"):
            expected[mode] = self.call("--scoring", mode, "shortlist")[0]["id"]
            self.assertEqual([x.text for x in page.select(f"#{mode} li code")], [expected[mode]])
            self.assertEqual(page.select_one(f"#{mode} a[aria-current]")["href"], "#" + mode)
        self.assertNotEqual(expected["legacy"], expected["enhanced"])

    @patch("myapply.discovery.cli.verify", return_value=("verified_open", "active"))
    def test_signed_shortlist_and_commute_gate(self, verify):
        search = Search(
            name="local",
            mandatory={"employment": ["student"], "local_or_remote": True},
            preferences={"locations": [{"city": "Hamburg"}], "interests": ["Python"]},
        )
        (self.root / ".private/search.yaml").write_text(search.model_dump_json())
        ids = {}
        for city in ("Hamburg", "Berlin"):
            path = self.root / "offer.json"
            job = self.job.model_copy(
                update={
                    "external_id": city,
                    "url": f"https://example.org/{city}",
                    "location": city,
                    "mode": "hybrid",
                }
            )
            path.write_text(job.model_dump_json())
            ids[city] = self.call("import", str(path))["id"]
        (row,) = self.call("shortlist")
        self.assertEqual((row["id"], row["score"], row["coverage"]), (ids["Hamburg"], 75, 75))
        self.assertEqual(row["support"]["employment"], "working_student")
        self.assertEqual(row["recommendation"], "strong")
        html = Path(self.call("shortlist", "--html")["file"]).read_text()
        self.assertIn("employment +40", html)
        self.assertIn("75% coverage", html)
        self.assertNotIn(ids["Berlin"], html)
        blocked = self.call("shortlist", "--all")[-1]
        self.assertEqual(blocked["recommendation"], "excluded")
        self.assertIn("outside_commute", self.call("show", ids["Berlin"])["match"]["reasons"])
        with self.assertRaisesRegex(ApplyError, "ineligible"):
            self.call("approve", ids["Berlin"])

    @patch("myapply.discovery.cli.verify")
    def test_explicit_verified_queue_handoff(self, verify):
        path = self.root / "manual.json"
        path.write_text(self.job.model_dump_json())
        key = self.call("import", str(path))["id"]
        verify.return_value = ("possibly_closed", "no_button")
        with self.assertRaises(ApplyError):
            self.call("approve", key)
        verify.return_value = ("verified_open", "active")
        self.call("verify", key, "--employer-url", "https://careers.example.org/jobs/x")
        self.assertEqual(self.ledger.get(key)[1].employer_url, "https://careers.example.org/jobs/x")
        self.assertEqual(self.ledger.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        settings = Settings(root=self.root, token="test" * 10)
        verify.return_value = ("verified_open", "active")
        with TestClient(
            create_app(settings, start_workers=False), headers={"Authorization": "Bearer " + settings.token}
        ) as client:
            with (
                patch("myapply.discovery.cli.Settings.from_env", return_value=settings),
                patch("myapply.discovery.cli.httpx.Client", return_value=nullcontext(client)),
            ):
                approved = self.call("approve", key)
            self.assertEqual(approved["automation_status"], "APPROVED")
            self.assertEqual(self.call("shortlist"), [])
            row = Store(settings).get(approved["job_id"])
            self.assertEqual(row["source_id"], "discovery-" + key)
            with patch("myapply.discovery.verification.verify", return_value=("closed", "expired")):
                outcome = generate(self.root, self.root, row, 30)
            self.assertEqual(outcome.code, "verification_required")

    def test_quota_is_shared_across_profiles(self):
        def fetch(provider, queries, limits):
            return Batch(requests=limits.requests, credits_reserved=limits.credits, pages=1)

        search = Search(
            name="first",
            providers={
                "theirstack": {"requests": 3, "credits": 5, "daily_requests": 4, "monthly_credits": 6}
            },
        )
        run(self.ledger, search, {}, fetch=fetch)
        search.name = "second"
        (job,) = tasks(self.ledger, search)[0]
        self.assertEqual((job.limits.requests, job.limits.credits), (1, 1))
        run(self.ledger, search, {}, fetch=fetch)
        self.assertEqual(tasks(self.ledger, search, refresh=True)[1], {"theirstack": "budget_exhausted"})

    @patch("myapply.sources._download")
    def test_scan_and_escape_html(self, download):
        download.return_value = (
            "https://example.org/careers",
            '<iframe src="https://jobs.lever.co/firm"></iframe>',
            "text/html",
        )
        self.assertEqual(self.call("watch", "https://example.org", "--scan")["suggestions"], ["lever:firm"])
        self.assertEqual(self.call("employers")[0]["active"], 0)
        self.job.title += "<script>alert(1)</script>"
        run(self.ledger, self.search, {}, only="arbeitnow", fetch=lambda *a: Batch(jobs=[self.job]))
        html = Path(self.call("shortlist", "--html")["file"]).read_text()
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn('href="https://jobs.lever.co/test/x"', html)
