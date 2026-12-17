from contextlib import nullcontext
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from myapply.automation.config import Settings
from myapply.automation.generation import generate
from myapply.automation.service import create_app
from myapply.automation.store import Store
from myapply.data import ApplyError
from myapply.discovery.cli import dispatch, parser
from myapply.discovery.engine import run, shortlist, tasks
from myapply.discovery.profile import Search
from myapply.discovery.providers import Batch, Vacancy
from myapply.discovery.store import Ledger


class DiscoveryWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = Ledger(self.root / "ledger.db")
        self.addCleanup(self.ledger.db.close)
        self.job = Vacancy(title="Working Student Python", external_id="x", url="https://jobs.lever.co/test/x",
                           description="Python. 16 hours/week.")
        self.search = Search(name="test", preferences={"interests": ["Python"]},
                             providers={"adzuna": {}, "arbeitnow": {}, "lever": {}},
                             mandatory={"countries": ["DE"]})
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
        with TestClient(create_app(settings, start_workers=False),
                        headers={"Authorization": "Bearer " + settings.token}) as client:
            with patch("myapply.discovery.cli.Settings.from_env", return_value=settings), \
                 patch("myapply.discovery.cli.httpx.Client", return_value=nullcontext(client)):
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

        search = Search(name="first", providers={"theirstack": {"requests": 3, "credits": 5,
                                                                "daily_requests": 4, "monthly_credits": 6}})
        run(self.ledger, search, {}, fetch=fetch)
        search.name = "second"
        job, = tasks(self.ledger, search)[0]
        self.assertEqual((job.limits.requests, job.limits.credits), (1, 1))
        run(self.ledger, search, {}, fetch=fetch)
        self.assertEqual(tasks(self.ledger, search, refresh=True)[1], {"theirstack": "budget_exhausted"})

    @patch("myapply.sources._download")
    def test_scan_and_escape_html(self, download):
        download.return_value = ("https://example.org/careers",
                                 '<iframe src="https://jobs.lever.co/firm"></iframe>', "text/html")
        self.assertEqual(self.call("watch", "https://example.org", "--scan")["suggestions"], ["lever:firm"])
        self.assertEqual(self.call("employers")[0]["active"], 0)
        self.job.title += "<script>alert(1)</script>"
        run(self.ledger, self.search, {}, only="arbeitnow", fetch=lambda *a: Batch(jobs=[self.job]))
        html = Path(self.call("shortlist", "--html")["file"]).read_text()
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn('href="https://jobs.lever.co/test/x"', html)
