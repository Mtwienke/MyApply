import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from myapply.automation.config import Settings
from myapply.automation.generation import Snapshot, _snapshot
from myapply.automation.store import Approval, Conflict, Outcome, Store, Submission, output_dir
from myapply.data import save


class RerunTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = Store(Settings(root=self.root, token="fixture", notify=False))
        self.store.initialize()
        self.submission = Submission(url="https://example.com/job/123")
        job, _ = self.store.accept(self.submission, {})
        self.store.approve(job["id"], Approval())
        self.ready = self.store.finish(self.store.claim(), Outcome())
        folder = self.root / output_dir(self.ready)
        folder.mkdir(parents=True)
        (folder / "complete").touch()
        self.posting_path = folder / ".posting.json"
        self.posting = Snapshot(
            original_url=self.submission.url,
            resolved_url=self.submission.url,
            retrieved_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
            method="json-ld",
            text="The original posting describes a student software role.",
            truncated=False,
        )
        save(self.posting_path, self.posting)

    def test_explicit_rerun_preserves_identity_and_uses_the_captured_posting(self):
        job_id = self.ready["id"]
        duplicate, created = self.store.accept(self.submission, {})
        self.assertFalse(created)
        self.assertEqual(duplicate["state"], "READY_FOR_REVIEW")
        self.assertEqual(self.store.approve(job_id, Approval())["state"], "READY_FOR_REVIEW")
        self.assertIsNone(self.store.claim())

        approval = Approval(retry_revision=self.ready["revision"])
        rerun = self.store.approve(job_id, approval)
        self.assertEqual((rerun["id"], rerun["state"], rerun["input_version"]), (job_id, "APPROVED", 2))
        with self.assertRaises(Conflict):
            self.store.approve(job_id, approval)

        folder = self.root / output_dir(self.store.claim())
        folder.mkdir()
        with patch("myapply.automation.generation.extract_posting") as fetch:
            copied = _snapshot(self.root, folder, rerun, doh=False)
        fetch.assert_not_called()
        self.assertEqual(copied, self.posting)
        self.assertTrue(folder.name.endswith("-r2"))
        self.assertEqual((folder / self.posting_path.name).read_bytes(), self.posting_path.read_bytes())

    def test_rerun_with_new_manual_text_does_not_use_the_old_posting(self):
        replacement = "Corrected job posting provided by the applicant."
        job = self.store.approve(
            self.ready["id"],
            Approval(
                retry_revision=self.ready["revision"],
                description=replacement,
            ),
        )
        folder = self.root / output_dir(job)
        folder.mkdir()
        snapshot = _snapshot(self.root, folder, job, doh=False)
        self.assertEqual((snapshot.method, snapshot.text), ("manual", replacement))
