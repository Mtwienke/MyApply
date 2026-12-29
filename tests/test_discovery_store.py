import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from myapply.data import JobIssue
from myapply.discovery.providers import Batch, Vacancy
from myapply.discovery.store import Ledger
from myapply.discovery.verification import verify


def job(**fields):
    return Vacancy(
        **dict(
            {
                "external_id": "1",
                "title": "Dev",
                "company": "Acme",
                "location": "Essen",
                "url": "https://jobs.lever.co/acme/1",
                "employment": "student",
                "description": " ".join(str(i) for i in range(60)),
            },
            **fields,
        )
    )


class History(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Ledger(Path(folder.name) / "test.db")
        self.addCleanup(self.store.db.close)

    def test_identity_provenance_and_versions(self):
        s = self.store
        key, new = s.record("a", job(), expansion="suggest")
        self.assertTrue(new)
        self.assertEqual(s.db.execute("SELECT active FROM employers").fetchone()[0], 0)
        self.assertEqual(s.record("b", job(url=job().url + "?utm_source=test")), (key, False))
        self.assertEqual(s.record("a", job(description="Changed")), (key, False))
        self.assertEqual(len(s.sources(key)), 2)
        self.assertEqual(s.db.execute("SELECT count(*) FROM versions").fetchone()[0], 3)
        self.assertTrue(s.record("c", job(url="https://jobs.lever.co/acme/2"))[1])
        self.assertTrue(s.record("d", job(location="Berlin", url="https://other.example/job"))[1])

    def test_conservative_similarity(self):
        s = self.store
        key, _ = s.record("a", job(url="https://example.org/a"))
        self.assertEqual(s.record("b", job(url="https://example.org/b")), (key, False))
        self.assertTrue(s.record("b", job(url="https://example.org/c", external_id="2"))[1])

    def test_shared_landing_page(self):
        for i in ("1", "2"):
            _, new = self.store.record("a", job(url="https://example.org/careers", external_id=i))
            self.assertTrue(new)

    def test_only_complete_feeds_affect_absence(self):
        s = self.store
        feed = "lever:acme"
        key, _ = s.record(feed, job(employer_url=job().url))
        for batch in (Batch(pending=1), Batch(errors=["network"]), Batch(errors=["bad"], jobs=[job()])):
            s.reconcile(feed, set(), batch)
            self.assertEqual(s.get(key)[0]["status"], "verified_open")
        s.reconcile(feed, set(), Batch(pages=1))
        self.assertEqual(s.get(key)[0]["status"], "possibly_closed")
        s.record(feed, job(deadline="2020-01-01"))
        self.assertEqual(s.get(key)[0]["status"], "closed")


class Verification(unittest.TestCase):
    @patch("myapply.sources._download")
    def test_evidence(self, download):
        for fragment, state in [
            ("<h1>Careers</h1>", "possibly_closed"),
            ("<h1>Dev</h1>", "unverified"),
            ("<h1>Dev</h1><button disabled>Apply now</button>", "possibly_closed"),
            ("<h1>Dev</h1><a href='/apply'>Apply now</a>", "verified_open"),
            ("<h1>Dev</h1><p>This position is closed</p>", "closed"),
            ("<h1>Access denied</h1>", "verification_failed"),
        ]:
            download.return_value = (job().url, fragment + "<p>" + "x" * 150 + "</p>", "text/html")
            self.assertEqual(verify(job())[0], state, fragment)
        download.return_value = (
            "https://jobs.lever.co/acme/2",
            "<h1>Dev</h1><button>Apply now</button>" + "x" * 150,
            "text/html",
        )
        self.assertEqual(verify(job())[0], "possibly_closed")
        download.side_effect = JobIssue("fetch_failed", "timeout")
        self.assertEqual(verify(job())[0], "verification_failed")
        download.side_effect = JobIssue("posting_not_found", "gone")
        self.assertEqual(verify(job())[0], "possibly_closed")
        self.assertEqual(verify(job(url="https://example.org/1"))[0], "unverified")
