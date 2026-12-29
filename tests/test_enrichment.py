import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

from myapply import access, sources
from myapply.automation.generation import generate
from myapply.data import JobIssue
from myapply.discovery import enrich_run, enrichment, registry
from myapply.discovery.acquisition import Network, extract
from myapply.discovery.cli import dispatch, parser
from myapply.discovery.description import quality
from myapply.discovery.employers import scan
from myapply.discovery.matching import evaluate, evidence_index
from myapply.discovery.profile import Search
from myapply.discovery.providers import Failure, Limits, Provider, Vacancy, retrieve
from myapply.discovery.store import Ledger
from myapply.discovery.verification import verify

BODY = (
    "Deine Aufgaben\nDu entwickelst Prüfungen für unsere CSV-Dateien.\n"
    "Du erstellst Berichte für unsere Entwickler.\nDu analysierst Fehler in den Quelldaten."
)
BOARD = "https://www.workingstudentjobs.de"
OFFICIAL = "https://careers.example.org/jobs/a"


class EnrichmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = Ledger(self.root / ".private/discovery/ledger.sqlite3")
        self.db = self.ledger.db
        self.addCleanup(self.db.close)
        self.search = Search(name="test", enrichment={"mode": "local"}, mandatory={"max_hours": 20})
        self.settings = self.search.enrichment
        self.board = Vacancy(
            title="Working Student Data",
            company="Example GmbH",
            external_id="w",
            url=BOARD + "/jobs/a?ref=myapply",
            apply_url="https://careers.example.org/human/123",
            description="SQL",
            employment="working_student",
            location="Berlin",
            hours="16",
            published="2026-12-01",
        )
        self.key, _ = self.ledger.record("workingstudentjobs", self.board)
        self.employer = self.board.model_copy(
            update={
                "external_id": "j",
                "description": BODY,
                "apply_url": None,
                "url": OFFICIAL,
                "hours": "40",
            }
        )
        with self.db:
            enrichment.synchronize(self.ledger, self.settings)
        self.org = enrichment.original(self.ledger, self.key)[1]

    def confirm(self, **fields):
        record = registry.EmployerInput(id=self.org, **fields)
        with self.db, access.human_only(access.recorded(self.db)):
            registry.confirm(self.db, record, self.search.expansion, self.search.name)

    def add_document(self, job, **fields):
        with self.db:
            return enrichment.document(self.db, self.org, job, "api", time.time(), 1, **fields)

    def associate(self):
        with self.db:
            (item,) = enrichment.plan(self.ledger, self.search, {self.key})
            return enrichment.associate(self.ledger, item, self.settings)

    def test_quality_levels_and_repetition(self):
        for text, expected in (
            ("", "missing"),
            ("Standort: Berlin", "metadata"),
            ("SQL, Excel", "keywords"),
            ("This small team is growing.", "summary"),
            ("Build tools for our lab.", "partial"),
            (BODY, "substantive"),
            ("Build tools for our lab.\n" * 8, "partial"),
            ("About us\nWe build great products.\nWe develop cutting tools.", "summary"),
        ):
            with self.subTest(text=text):
                result = quality(text)
                self.assertEqual(expected, result["level"])
                self.assertTrue(result["reasons"])

    def test_visible_html_sections_preserve_passages(self):
        body = """<main><h1>Werkstudent</h1><h2>Deine Aufgaben</h2><ul><li>Prüfe unsere Daten.</li></ul>
        <h2>Dein Profil</h2><p>Erfahrung mit SQL.</p><footer>Cookie policy</footer></main>"""
        title, text, fields, method = extract(OFFICIAL, body)
        self.assertEqual((title, method), ("Werkstudent", "html"))
        self.assertEqual(
            fields,
            {"responsibilities": "Prüfe unsere Daten.", "required_qualifications": "Erfahrung mit SQL."},
        )
        self.assertEqual(text.count("Prüfe unsere Daten."), 1)
        self.assertNotIn("Cookie policy", text)

    def test_reopen_migration_and_manual_rejection(self):
        self.confirm(careers=["https://jobs.lever.co/example", "https://jobs.ashbyhq.com/example"])
        with self.db:
            self.db.execute("UPDATE organizations SET decision='rejected' WHERE id=?", (self.org,))
        reopened = Ledger(self.root / ".private/discovery/ledger.sqlite3")
        self.addCleanup(reopened.db.close)
        enrichment.synchronize(reopened, self.settings)
        self.assertEqual(2, reopened.db.execute("SELECT count(DISTINCT feed) FROM org_sites").fetchone()[0])
        self.assertEqual([], registry.unresolved(reopened.db))
        with self.assertRaises(ValueError):
            self.confirm(careers=["https://jobs.lever.co/example"])

    def test_opaque_apply_url_zero_requests_through_backends_and_import(self):
        bad = self.board.apply_url
        settings = self.settings.model_copy(update={"hosts": ["careers.example.org"], "daily_requests": 10})
        network = Network(self.ledger, settings)
        with patch("myapply.sources._public_destination") as dns, access.workspace(self.root):
            self.assertEqual(
                verify(self.board.model_copy(update={"employer_url": bad})),
                ("verification_failed", "restricted_source"),
            )
            for operation in (
                lambda: scan(bad),
                lambda: network.get(bad),
                lambda: network.render(bad, ""),
                lambda: self.confirm(postings={self.key: bad}),
                lambda: sources._download(bad),
                lambda: sources._download(BOARD + "/jobs/a?ref=myapply"),
            ):
                with self.assertRaises(JobIssue):
                    operation()
            dns.assert_not_called()
        with patch("myapply.sources._public_destination") as dns, self.assertRaises(Failure):
            network.get(bad)
        dns.assert_not_called()

    def test_redirect_is_blocked_before_second_dns_and_robots(self):
        network = Network(self.ledger, self.settings.model_copy(update={"hosts": ["careers.example.org"]}))
        with (
            patch.object(network, "reserve"),
            patch.object(network, "rules"),
            patch(
                "myapply.sources._public_destination", return_value=(httpx.URL(OFFICIAL), ["8.8.8.8"])
            ) as dns,
            patch(
                "myapply.sources._download_ip",
                side_effect=[
                    (OFFICIAL, "", "text/plain"),
                    (BOARD + "/apply/a", None, None),
                    (BOARD + "/apply/a", None, None),
                ],
            ) as wire,
        ):
            for operation in (lambda: sources._download(OFFICIAL), lambda: network.get(OFFICIAL)):
                with self.assertRaises(JobIssue):
                    operation()
            self.assertEqual([x.args[0] for x in dns.call_args_list], [OFFICIAL, OFFICIAL])
            self.assertEqual(wire.call_count, 3)

    def test_provider_worker_and_manual_confirm_do_not_activate_apply_target(self):
        def adapter(get, *unused):
            get(self.board.apply_url)

        wire = Mock()
        with access.workspace(self.root):
            result = retrieve(
                Provider(adapter, "test", "test", "single"),
                [{}],
                Limits(),
                transport=httpx.MockTransport(wire),
            )
        wire.assert_not_called()
        self.assertEqual(result.errors, ["restricted_source"])
        job = dict(
            id="draft",
            position=self.board.title,
            source_id="discovery-" + self.key,
            url=self.board.apply_url,
            attempts=1,
        )
        with patch("myapply.sources.socket.getaddrinfo") as dns:
            outcome = generate(self.root, self.root, job, 1)
            self.assertEqual(outcome.code, "verification_required")
            dns.assert_not_called()

    def test_one_feed_for_multiple_jobs_and_no_write_transaction(self):
        other = self.board.model_copy(
            update={"external_id": "b", "title": "Working Student Research", "url": BOARD + "/jobs/b"}
        )
        self.ledger.record("workingstudentjobs", other)
        self.search.expansion = "monitor"
        self.settings.mode, self.settings.daily_requests = "active", 5
        self.confirm(careers=["https://jobs.lever.co/example"])
        network = Mock()

        def feed(name):
            self.assertFalse(self.db.in_transaction)
            return [
                self.employer,
                self.employer.model_copy(update={"title": other.title, "url": OFFICIAL + "b"}),
            ]

        network.feed.side_effect = feed
        first = enrich_run.execute(self.ledger, self.search, network=network, local_only=False)
        self.assertEqual(first["associations"], {"confirmed": 2})
        network.feed.assert_called_once_with("lever:example")
        for _ in range(2):
            enrich_run.execute(self.ledger, self.search, network=network, local_only=False)
        network.feed.assert_called_once()
        network.get.assert_not_called()
        self.assertFalse(self.db.execute("SELECT 1 FROM jobs WHERE status='verified_open'").fetchone())

    def test_cli_round_trip_and_review_is_reversible(self):
        self.add_document(self.employer, feed="lever:example")
        search_path = self.root / ".private/search.yaml"
        search_path.write_text(self.search.model_dump_json())

        def call(*args):
            return dispatch(parser().parse_args(["--root", str(self.root), *args]), self.ledger)

        self.assertEqual(call("enrich", "status")["vacancies"], 1)
        file = self.root / "export.json"
        call("employers", "export", str(file))
        self.assertEqual(call("employers", "import", str(file)), {"confirmed": 0})
        self.assertEqual(call("enrich", "run")["associations"], {"possible": 1})
        details = call("enrich", "show", self.key)
        doc = details["associations"][0]["doc"]
        call("enrich", "confirm", self.key, doc)
        (result,) = call("enrich", "compare")
        self.assertTrue(result["provenance"])
        call("enrich", "reject", self.key, doc)
        call("enrich", "run")
        self.assertIsNone(call("enrich", "show", self.key)["effective"])

    def test_robots_budget_failures_and_retry_after(self):
        settings = self.settings.model_copy(update={"hosts": ["careers.example.org"], "daily_requests": 2})
        network = Network(self.ledger, settings)

        def response(target, *args, **kwargs):
            if target.path == "/robots.txt":
                return str(target), "User-agent: *\nDisallow: /jobs/*secret", "text/plain"
            raise httpx.HTTPStatusError(
                "rate",
                request=httpx.Request("GET", target),
                response=httpx.Response(429, headers={"Retry-After": "100"}),
            )

        with (
            patch("myapply.sources._public_destination", side_effect=lambda u: (httpx.URL(u), ["8.8.8.8"])),
            patch("myapply.sources._download_ip", side_effect=response) as wire,
            patch("time.sleep"),
        ):
            with self.assertRaises(JobIssue) as blocked:
                network.get(OFFICIAL + "secret")
            self.assertEqual(blocked.exception.code, "robots_disallow")
            with self.assertRaisesRegex(Failure, "retry_after"):
                network.get(OFFICIAL)
            self.assertGreater(
                self.db.execute("SELECT until FROM enrichment_cache").fetchone()[0], time.time() + 90
            )
            with self.assertRaisesRegex(Failure, "request_budget"):
                network.get(OFFICIAL)
            self.assertEqual(wire.call_count, 2)

    def test_browser_subrequests_never_continue(self):
        host = "careers.example.org"
        settings = self.settings.model_copy(
            update={"hosts": [host], "browser_hosts": [host], "daily_browser_pages": 1}
        )
        network = Network(self.ledger, settings)
        network.browser = Mock()
        context = network.browser.new_context.return_value
        page = context.new_page.return_value
        page.content.return_value = "<main>Rendered</main>"

        def navigate(*args, **kwargs):
            route = context.route.call_args.args[1]
            for method, url, resource in (
                ("GET", self.board.apply_url, "script"),
                ("GET", BOARD + "/jobs/1", "document"),
                ("POST", OFFICIAL, "xhr"),
                ("GET", "https://elsewhere.org/a.js", "script"),
            ):
                req = Mock()
                req.request.method, req.request.url, req.request.resource_type = method, url, resource
                route(req)
                req.abort.assert_called_once()
                req.continue_.assert_not_called()

        page.goto.side_effect = navigate
        with (
            patch.dict(sys.modules, {"playwright.sync_api": Mock()}),
            patch.object(network, "reserve"),
            patch.object(network, "rules"),
            patch.object(network, "get") as wire,
        ):
            network.render(OFFICIAL, "<main/>")
            wire.assert_not_called()
            context.close.assert_called_once()

    def test_name_or_duplicate_role_does_not_confirm(self):
        self.add_document(self.employer, feed="lever:example")
        self.assertEqual("possible", self.associate())
        self.confirm(careers=["https://jobs.lever.co/example"])
        self.assertEqual("confirmed", self.associate())
        self.add_document(self.employer.model_copy(update={"url": OFFICIAL + "2"}), feed="lever:example")
        self.assertEqual("possible", self.associate())
        self.assertIsNone(enrichment.effective(self.ledger, self.key, self.board, self.settings)[1])
        other = self.employer.model_copy(update={"url": OFFICIAL + "3", "location": "Essen"})
        wrong = self.add_document(other, feed="lever:example")
        self.associate()
        self.assertFalse(self.db.execute("SELECT 1 FROM vacancy_links WHERE doc=?", (wrong,)).fetchone())

    def test_local_shadow_conflicts_expiry_and_source_isolation(self):
        doc = self.add_document(self.employer, linked_job=self.key)
        self.search.matching.mode = "shadow"
        evidence = evidence_index(self.search)
        with (
            patch("myapply.sources.socket.getaddrinfo", side_effect=AssertionError),
            patch("myapply.discovery.enrich_run.Network", side_effect=AssertionError),
        ):
            enrich_run.execute(self.ledger, self.search, local_only=False)
            base = evaluate(self.ledger, self.board, self.search, evidence)
            self.settings.mode = "shadow"
            shadow = enrichment.assessment(self.ledger, self.key, self.board, self.search, evidence)
            self.assertEqual({k: v for k, v in shadow.items() if k != "enrichment"}, base)
            self.assertIn("hours", shadow["enrichment"]["conflicts"])
            self.settings.mode = "active"
            result = enrichment.assessment(self.ledger, self.key, self.board, self.search, evidence)
            self.assertIn("hours_above_maximum", result["reasons"])
            self.assertFalse(result["comparison"]["enhanced"]["shortlist"])
        row, stored = self.ledger.get(self.key)
        self.assertEqual((row["status"], stored), ("unverified", self.board))
        with self.db:
            self.db.execute("UPDATE employer_documents SET expires=0 WHERE id=?", (doc,))
        self.assertIsNone(enrichment.effective(self.ledger, self.key, stored, self.settings)[1])

    def test_independent_page_json_ld_and_negative_cache(self):
        self.settings.mode, self.settings.daily_requests = "shadow", 4
        self.confirm(postings={self.key: OFFICIAL})
        data = {
            "@type": "JobPosting",
            "title": self.board.title,
            "description": BODY,
            "workHours": "40",
            "hiringOrganization": {"name": self.board.company},
        }
        html = '<nav>Ignore menu</nav><script type="application/ld+json">' + json.dumps(data) + "</script>"
        network = Mock()

        def read(url):
            self.assertFalse(self.db.in_transaction)
            return url, html, "text/html"

        network.get.side_effect = read
        report = enrich_run.execute(self.ledger, self.search, local_only=False, network=network)
        self.assertEqual(report["associations"], {"confirmed": 1})
        detail = enrich_run.details(self.ledger, self.key, self.settings)
        self.assertEqual(detail["effective"]["method"], "json-ld")
        self.assertNotIn("Ignore menu", detail["effective"]["extracted"]["description"])
        network.get.assert_called_once_with(OFFICIAL)
        for html, code in (
            ("<title>Access denied</title>", "access_gate"),
            (
                '<script type="application/ld+json">'
                + json.dumps(dict(data, validThrough="2000-01-01"))
                + "</script>",
                "posting_expired",
            ),
        ):
            with self.assertRaisesRegex(Failure, code):
                extract(OFFICIAL, html)
        op = Mock(side_effect=Failure("robots_disallow"))
        for reason in ("robots_disallow", "cached"):
            self.assertEqual(reason, enrich_run.cached(self.ledger, "sample", self.settings, op))
        op.assert_called_once()
