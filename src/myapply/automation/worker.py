import hashlib
import json
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from time import monotonic

from ..data import ApplyError, load, save
from .config import Settings
from .store import Outcome, Store, output_dir

log = logging.getLogger("myapply.queue")
REQUIRED_FILES = (
    "job-offer.md",
    "job-metadata.json",
    "match-analysis.md",
    "quality.md",
    "generation.log",
    "lebenslauf.pdf",
    "motivationsschreiben.pdf",
)
PDF_FILES = ("lebenslauf.pdf", "motivationsschreiben.pdf")
MAX_PDF_BYTES = 25_000_000


def event(logger, name, **fields):
    logger.info(json.dumps({"event": name, **fields}, ensure_ascii=False))


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def result_manifest(folder):
    try:
        manifest = json.loads((folder / "validation.json").read_text(encoding="utf-8"))
        if manifest["valid"] is not True or not all(
            (folder / name).is_file() and (folder / name).stat().st_size > 0 for name in REQUIRED_FILES
        ):
            return None
        for name in PDF_FILES:
            path = folder / name
            info = manifest["pdfs"][name]
            if path.stat().st_size != info["bytes"] or info["bytes"] > MAX_PDF_BYTES:
                return None
            if file_hash(path) != info["sha256"]:
                return None
        return manifest
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _interrupted():
    return Outcome(
        code="interrupted", message="Processing was interrupted. Retry from the saved job.", retryable=True
    )


def _run_attempt(settings, row, stop, lock_fd):
    folder = settings.root / output_dir(row)
    if result_manifest(folder):
        return Outcome()

    # The child inherits the lock until it exits. Its stdin pipe closes if this service dies.
    env = os.environ.copy()
    env.pop("MYAPPLY_TOKEN", None)
    command = [
        sys.executable,
        "-m",
        "myapply.automation.worker",
        row["id"],
        str(settings.codex_timeout),
        settings.dns,
    ]
    with subprocess.Popen(
        command,
        cwd=settings.root,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        pass_fds=(lock_fd,),
    ) as child:
        deadline = monotonic() + settings.job_timeout
        while child.poll() is None:
            remaining = deadline - monotonic()
            if remaining <= 0 or stop.wait(min(remaining, 0.25)):
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if stop.is_set():
                    return _interrupted()
                return Outcome(
                    code="job_timeout",
                    message="Application generation exceeded the job timeout.",
                    retryable=True,
                )
        if child.returncode == 0:
            outcome = load(folder / f".attempt-{row['attempts']}.json", Outcome)
            if outcome.code or result_manifest(folder):
                return outcome
            return Outcome(
                code="validation_failed", message="Required application outputs did not pass validation."
            )
    return Outcome(
        code="worker_failed", message="The generation process exited unexpectedly.", retryable=True
    )


class Workers:
    def __init__(self, settings, store, lock_fd):
        self.settings = settings
        self.store = store
        self.lock_fd = lock_fd
        self.stop = threading.Event()
        self.threads = [
            threading.Thread(target=self.work, name=f"myapply-{i + 1}") for i in range(settings.concurrency)
        ]

    def start(self):
        for thread in self.threads:
            thread.start()

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join()

    def work(self):
        while not self.stop.is_set():
            try:
                job = self.store.claim()
            except sqlite3.Error as exc:
                event(log, "queue_read_failed", error=type(exc).__name__)
                self.stop.wait(2)
                continue
            if not job:
                self.stop.wait(0.5)
                continue
            event(log, "job_started", job_id=job["id"], attempt=job["attempts"])
            try:
                outcome = (
                    _interrupted()
                    if self.stop.is_set()
                    else _run_attempt(
                        self.settings,
                        job,
                        self.stop,
                        self.lock_fd,
                    )
                )
            except (OSError, ApplyError) as exc:
                event(log, "attempt_failed", job_id=job["id"], error=type(exc).__name__)
                outcome = Outcome(
                    code="worker_failed", message="The generation process could not finish.", retryable=True
                )
            while True:
                try:
                    result = self.store.finish(job, outcome)
                    event(log, "job_updated", job_id=job["id"], state=result["state"], code=outcome.code)
                    break
                except sqlite3.Error as exc:
                    event(log, "queue_write_failed", job_id=job["id"], error=type(exc).__name__)
                    if self.stop.wait(2):
                        break


def _stop_on_parent_exit():
    os.read(0, 1)
    os.killpg(os.getpgrp(), signal.SIGKILL)


def _child_main():
    from .generation import generate

    threading.Thread(target=_stop_on_parent_exit, daemon=True).start()
    job_id, codex_timeout, dns = sys.argv[1:]
    root = Path.cwd()
    job = Store(Settings(root=root, token="")).get(job_id)
    if not job or job["state"] != "PROCESSING":
        return 1
    folder = root / output_dir(job)
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.mkdir(mode=0o700, exist_ok=True)
    outcome = generate(root, folder, job, int(codex_timeout), doh=dns == "cloudflare")
    save(folder / f".attempt-{job['attempts']}.json", outcome)
    return 0


if __name__ == "__main__":
    sys.exit(_child_main())
