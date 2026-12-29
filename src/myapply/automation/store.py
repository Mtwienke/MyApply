import hashlib
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode
from uuid import uuid4

import httpx
from pydantic import AfterValidator, Field, StringConstraints

from ..data import Record, Short, slug
from ..sources import public_http_url

TRACKING_KEYS = {"fbclid", "gclid", "dclid", "msclkid", "gh_src", "mc_cid", "mc_eid"}
TERMINAL = ("READY_FOR_REVIEW", "NEEDS_INPUT", "ERROR", "SKIPPED")
TRACKER_HEADERS = (
    "job_id",
    "source_id",
    "company",
    "position",
    "job_url",
    "location",
    "remote",
    "automation_status",
    "updated_at",
    "output_directory",
    "error_code",
    "error_message",
    "attempts",
)


def canonical_url(value: str) -> str:
    url = httpx.URL(value)
    query = [
        (key, val)
        for key, val in parse_qsl(url.query.decode("ascii"), keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in TRACKING_KEYS
    ]
    query.sort(key=lambda pair: pair[0])  # Preserve the order of repeated keys.
    path = url.raw_path.partition(b"?")[0] or b"/"
    if query:
        path += b"?" + urlencode(query).encode("ascii")
    return str(url.copy_with(fragment=None, raw_path=path))


class Submission(Record):
    url: Annotated[str, StringConstraints(max_length=2048), AfterValidator(public_http_url)]
    source_id: Short | None = None
    company: Short | None = None
    position: Short | None = None
    location: Short | None = None
    remote: Short | None = None


class Approval(Record):
    description: Annotated[str, StringConstraints(min_length=30, max_length=24000)] | None = None
    language: Literal["de", "en"] | None = None
    retry_revision: int | None = Field(default=None, ge=1)


class Receipt(Record):
    job_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{24}$")]
    lease: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
    revision: int = Field(ge=1)


class Outcome(Record):
    code: str = ""
    message: str = ""
    needs_input: bool = False
    retryable: bool = False


def timestamp(now=None):
    return datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).isoformat(
        timespec="seconds"
    )


def output_dir(row, *, input_version=None):
    version = row["input_version"] if input_version is None else input_version
    suffix = f"-r{version}" if version > 1 else ""
    return row["output_base"] + suffix


def view(row):
    values = {
        key: row[key]
        for key in (
            "source_id",
            "company",
            "position",
            "location",
            "remote",
            "created_at",
            "updated_at",
            "started_at",
            "finished_at",
            "attempts",
            "error_code",
            "error_message",
            "revision",
            "processing_seconds",
            "duplicate_discoveries",
        )
    }
    return dict(
        values,
        job_id=row["id"],
        automation_status=row["state"],
        job_url=row["url"],
        output_directory=output_dir(row),
    )


class Conflict(Exception):
    pass


class Store:
    def __init__(self, settings):
        self.settings = settings
        self.path = settings.state_dir / "queue.sqlite3"

    @contextmanager
    def _connection(self, *, write=False):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        finally:
            db.close()  # Rolls back an interrupted transaction.

    def initialize(self):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, url TEXT NOT NULL, url_key TEXT NOT NULL UNIQUE, source_id TEXT UNIQUE,
                    company TEXT NOT NULL, position TEXT NOT NULL, location TEXT NOT NULL, remote TEXT NOT NULL,
                    output_base TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('NEW','APPROVED','QUEUED','PROCESSING',
                        'READY_FOR_REVIEW','NEEDS_INPUT','ERROR','SKIPPED')),
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    started_at TEXT, finished_at TEXT, last_started REAL, available_at REAL NOT NULL,
                    processing_seconds REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
                    duplicate_discoveries INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT NOT NULL DEFAULT '', error_message TEXT NOT NULL DEFAULT '',
                    manual_text TEXT, language TEXT, input_version INTEGER NOT NULL DEFAULT 1,
                    revision INTEGER NOT NULL DEFAULT 1, reported_revision INTEGER NOT NULL DEFAULT 0,
                    report_token TEXT, report_revision INTEGER, report_until REAL
                );
                CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(state, available_at);
                CREATE TABLE IF NOT EXISTS daily_budget (
                    day TEXT NOT NULL, job_id TEXT NOT NULL, PRIMARY KEY (day, job_id)
                );
            """)

    def _get(self, db, job_id):
        return db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()

    def get(self, job_id):
        with self._connection() as db:
            return self._get(db, job_id)

    def list(self, limit, offset):
        with self._connection() as db:
            return db.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC, id LIMIT ? OFFSET ?", (limit, offset)
            ).fetchall()

    def accept(self, submission, legacy):
        key = canonical_url(submission.url)
        job_id = hashlib.sha256(key.encode()).hexdigest()[:24]
        now = time.time()
        with self._connection(write=True) as db:
            matches = db.execute(
                "SELECT * FROM jobs WHERE url_key=? OR source_id=?",
                (key, submission.source_id),
            ).fetchall()
            if len(matches) > 1:
                raise Conflict("Source ID and posting URL already identify different jobs.")
            if matches:
                row = matches[0]
                db.execute(
                    "UPDATE jobs SET duplicate_discoveries=duplicate_discoveries+1 WHERE id=?", (row["id"],)
                )
                return self._get(db, row["id"]), False

            name = slug("-".join(filter(None, (submission.company, submission.position)))) or "bewerbung"
            previous = legacy.get(key)
            state = "APPROVED" if self.settings.mode == "automatic" else "NEW"
            base = f"output/automated/{name}-{job_id}"
            error = ""
            if previous:
                state, base = "SKIPPED", previous
                error = "An existing MyApply CLI run already completed for this posting."
            db.execute(
                """
                INSERT INTO jobs (id,url,url_key,source_id,company,position,location,remote,
                    output_base,state,created_at,updated_at,finished_at,available_at,error_message)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
                (
                    job_id,
                    submission.url,
                    key,
                    submission.source_id,
                    submission.company or "",
                    submission.position or "",
                    submission.location or "",
                    submission.remote or "",
                    base,
                    state,
                    timestamp(now),
                    timestamp(now),
                    timestamp(now) if previous else None,
                    now,
                    error,
                ),
            )
            return self._get(db, job_id), True

    def approve(self, job_id, approval):
        now = time.time()
        with self._connection(write=True) as db:
            row = self._get(db, job_id)
            if not row:
                return None
            description = approval.description or row["manual_text"]
            language = approval.language or row["language"]
            changed = description != row["manual_text"] or language != row["language"]
            retry = approval.retry_revision is not None
            if retry and row["revision"] != approval.retry_revision:
                raise Conflict("Job changed since it was read. Check the current state before retrying.")
            can_reapprove = row["state"] == "NEEDS_INPUT" and (changed or retry)
            can_rerun = row["state"] in {"READY_FOR_REVIEW", "ERROR"} and retry
            if not (row["state"] == "NEW" or can_reapprove or can_rerun):
                if retry or changed:
                    raise Conflict("Job cannot be changed in its current state. Check its status.")
                return row
            new_version = int(row["state"] != "NEW")
            db.execute(
                """
                UPDATE jobs SET state='APPROVED', manual_text=?, language=?, updated_at=?, available_at=?,
                attempts=0, input_version=input_version+?, revision=revision+1, started_at=NULL, finished_at=NULL,
                error_code='', error_message='' WHERE id=?
            """,
                (description, language, timestamp(now), now, new_version, job_id),
            )
            return self._get(db, job_id)

    def claim(self):
        now = time.time()
        day = datetime.fromtimestamp(now, self.settings.timezone).date().isoformat()
        with self._connection(write=True) as db:
            row = db.execute(
                """
                SELECT * FROM jobs WHERE state IN ('APPROVED','QUEUED') AND available_at<=? AND
                    ((SELECT count(*) FROM daily_budget WHERE day=?) < ? OR
                     EXISTS (SELECT 1 FROM daily_budget WHERE day=? AND job_id=jobs.id))
                ORDER BY available_at, created_at, id LIMIT 1
            """,
                (now, day, self.settings.daily_limit, day),
            ).fetchone()
            if not row:
                return None
            db.execute("INSERT OR IGNORE INTO daily_budget VALUES (?,?)", (day, row["id"]))
            db.execute(
                """
                UPDATE jobs SET state='PROCESSING', updated_at=?, started_at=COALESCE(started_at,?), last_started=?,
                    attempts=attempts+1, revision=revision+1, error_code='', error_message='' WHERE id=?
            """,
                (timestamp(now), timestamp(now), now, row["id"]),
            )
            return self._get(db, row["id"])

    def _finish(self, db, row, outcome, delay):
        state = "READY_FOR_REVIEW"
        now = time.time()
        if outcome.code:
            if outcome.retryable and row["attempts"] < self.settings.max_attempts:
                state = "QUEUED"
            else:
                state = "NEEDS_INPUT" if outcome.needs_input else "ERROR"
        db.execute(
            """
            UPDATE jobs SET state=?, updated_at=?, available_at=?, finished_at=?, error_code=?, error_message=?,
                processing_seconds=processing_seconds+?, revision=revision+1 WHERE id=? AND state='PROCESSING'
        """,
            (
                state,
                timestamp(now),
                now + delay,
                timestamp(now) if state in TERMINAL else None,
                outcome.code,
                outcome.message,
                round(max(0, now - row["last_started"]), 2),
                row["id"],
            ),
        )
        return self._get(db, row["id"])

    def finish(self, row, outcome):
        delay = self.settings.retry_delay * 2 ** (row["attempts"] - 1)
        with self._connection(write=True) as db:
            return self._finish(db, row, outcome, delay)

    def recover(self, result_available=None):
        with self._connection(write=True) as db:
            rows = db.execute("SELECT * FROM jobs WHERE state='PROCESSING'").fetchall()
            for row in rows:
                outcome = (
                    Outcome()
                    if result_available and result_available(row)
                    else Outcome(
                        code="interrupted",
                        message="Processing was interrupted. Retry from the saved job.",
                        retryable=True,
                    )
                )
                self._finish(db, row, outcome, 0)
            return len(rows)

    def claim_reports(self):
        now = time.time()
        with self._connection(write=True) as db:
            if db.execute("SELECT 1 FROM jobs WHERE report_until>? LIMIT 1", (now,)).fetchone():
                return []  # Only one monitor may write the automation worksheet at a time.
            rows = db.execute(
                """
                SELECT * FROM jobs WHERE reported_revision<revision AND (report_until IS NULL OR report_until<=?)
                ORDER BY updated_at, id LIMIT 20
            """,
                (now,),
            ).fetchall()
            lease = uuid4().hex
            db.executemany(
                "UPDATE jobs SET report_token=?, report_revision=revision, report_until=? WHERE id=?",
                [(lease, now + 300, row["id"]) for row in rows],
            )
            reports = []
            for row in rows:
                data = view(row)
                reports.append(
                    {
                        "row": {key: "" if data[key] is None else data[key] for key in TRACKER_HEADERS},
                        "revision": row["revision"],
                        "lease": lease,
                    }
                )
            return reports

    def acknowledge(self, receipt):
        """Only acknowledge the revision that was written, even if the worker has since advanced."""
        with self._connection(write=True) as db:
            row = self._get(db, receipt.job_id)
            if (
                not row
                or row["report_token"] != receipt.lease
                or row["report_revision"] != receipt.revision
            ):
                return False, None
            db.execute(
                """
                UPDATE jobs SET reported_revision=?, report_token=NULL, report_revision=NULL, report_until=NULL WHERE id=?
            """,
                (receipt.revision, row["id"]),
            )
            notify = (
                row["state"] in TERMINAL
                and row["state"] != "SKIPPED"
                and row["revision"] == receipt.revision
            )
            return True, view(row) if notify else None

    def metrics(self):
        with self._connection() as db:
            states = {
                row["state"]: row["n"]
                for row in db.execute("SELECT state, count(*) n FROM jobs GROUP BY state")
            }
            totals = db.execute("""
                SELECT COALESCE(sum(attempts),0) AS attempts,
                    COALESCE(sum(duplicate_discoveries),0) AS duplicate_discoveries,
                    round(avg(CASE WHEN finished_at IS NOT NULL AND attempts>0 THEN processing_seconds END),2)
                    AS mean_processing_seconds FROM jobs
            """).fetchone()
            return dict(totals, states=states)
