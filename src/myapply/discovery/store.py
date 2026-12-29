"""Private discovery ledger. Only explicit handoff calls the automation service."""

import hashlib
import json
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from .. import access
from ..automation.store import canonical_url, timestamp
from .employers import entry, identity, recognize
from .providers import Vacancy
from .verification import closed, normalized


def digest(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


def urls(job):
    return [u for u in (job.url, job.employer_url) if u and u != job.apply_url and access.permitted(u)]


def similar(a, b):
    # Only use description shingles to corroborate a strong cross-source match.
    if not a.location or not a.company or not a.employment:
        return False
    for field in ("company", "title", "location", "employment"):
        if normalized(getattr(a, field)) != normalized(getattr(b, field)):
            return False
    if a.mode and b.mode and a.mode != b.mode:
        return False

    def shingles(text):
        words = normalized(text).split()
        return set(zip(words, words[1:], words[2:]))

    x, y = shingles(a.description), shingles(b.description)
    return len(x & y) >= max(25, 0.95 * len(x | y))


class Ledger:
    def __init__(self, path: Path, *, read_only=False):
        self.read_only = read_only
        if read_only:
            self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            self.db.row_factory = sqlite3.Row
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS employers(
            feed TEXT PRIMARY KEY, priority INTEGER, active INTEGER, profile TEXT, last_success TEXT);
        CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, data TEXT, content_hash TEXT, label TEXT, first_seen TEXT, last_seen TEXT,
            status TEXT DEFAULT 'unverified', verified TEXT, queue_id TEXT);
        CREATE INDEX IF NOT EXISTS labels ON jobs(label);
        CREATE TABLE IF NOT EXISTS sources(
            provider TEXT, external_id TEXT, job TEXT, url TEXT, canonical TEXT, ats TEXT, data TEXT,
            last_seen TEXT, PRIMARY KEY(provider,external_id));
        CREATE INDEX IF NOT EXISTS urls ON sources(canonical);
        CREATE INDEX IF NOT EXISTS ats ON sources(ats);
        CREATE INDEX IF NOT EXISTS job_sources ON sources(job);
        CREATE TABLE IF NOT EXISTS versions(job TEXT, provider TEXT, at TEXT, hash TEXT, data TEXT);
        CREATE TABLE IF NOT EXISTS checks(job TEXT, at TEXT, state TEXT, reason TEXT);
        CREATE TABLE IF NOT EXISTS feedback(profile TEXT, job TEXT, at TEXT, decision TEXT);
        CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, result TEXT);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, profile TEXT, started TEXT, report TEXT);
        CREATE TABLE IF NOT EXISTS hits(run TEXT, job TEXT, provider TEXT, PRIMARY KEY(run,job,provider));
        CREATE TABLE IF NOT EXISTS schedules(
            profile TEXT, provider TEXT, attempted REAL, last_success TEXT, offset INTEGER,
            retry_at REAL, report TEXT, PRIMARY KEY(profile,provider));
        """)
        from .registry import migrate

        migrate(self.db)

    def watch(self, value, priority=0, active=True, profile=None, *, suggestion=False):
        name, tenant = entry(value)
        feed = f"{name}:{tenant}"
        sql = "INSERT OR IGNORE INTO employers(feed,priority,active,profile) VALUES(?,?,?,?)"
        self.db.execute(sql, (feed, priority, active, profile))
        if not suggestion:
            self.db.execute(
                "UPDATE employers SET priority=?,active=?,profile=? WHERE feed=?",
                (priority, active, profile, feed),
            )
        return feed

    def get(self, job_id):
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise ValueError("Unknown discovery ID")
        return row, Vacancy.model_validate_json(row["data"])

    def check(self, job_id, state, reason):
        at = timestamp()
        self.db.execute("INSERT INTO checks VALUES(?,?,?,?)", (job_id, at, state, reason))
        self.db.execute(
            """UPDATE jobs SET status=?,verified=CASE WHEN ? IN ('verified_open','closed')
                           THEN ? ELSE verified END WHERE id=?""",
            (state, state, at, job_id),
        )

    def resolve(self, provider, job, label, canonical, ats):
        existing = self.db.execute(
            "SELECT job FROM sources WHERE provider=? AND external_id=?", (provider, job.external_id)
        ).fetchone()
        if existing:
            return existing["job"]
        # Multiple positions can share a generic landing page. Conflicting IDs on
        # the same board or different explicit ATS IDs outweigh a URL match.
        strong = self.db.execute(
            "SELECT job,provider,ats FROM sources WHERE canonical=? OR ats=?", (canonical, ats)
        ).fetchall()
        matches = {
            r["job"]
            for r in strong
            if r["provider"] != provider and not (ats and r["ats"] and ats != r["ats"])
        }
        if strong:
            if len(matches) != 1:
                return None
            candidate = matches.pop()
            if self.db.execute(
                "SELECT 1 FROM sources WHERE job=? AND provider=?", (candidate, provider)
            ).fetchone():
                return None
            if ats and any(r["ats"] == ats for r in strong):
                return candidate
            prior = self.get(candidate)[1]
            if normalized(job.title) == normalized(prior.title) or urlsplit(canonical).path not in {
                "",
                "/",
                "/jobs",
                "/careers",
                "/jobs/",
                "/careers/",
            }:
                return candidate
            return None
        candidates = []
        for row in self.db.execute("SELECT id,data FROM jobs WHERE label=? AND status!='closed'", (label,)):
            prior = self.db.execute("SELECT provider,ats FROM sources WHERE job=?", (row["id"],)).fetchall()
            if any(s["provider"] == provider or (ats and s["ats"] and s["ats"] != ats) for s in prior):
                continue
            if similar(job, Vacancy.model_validate_json(row["data"])):
                candidates.append(row["id"])
        return candidates[0] if len(candidates) == 1 else None

    def record(self, provider, job, *, expansion="off"):
        now = timestamp()
        links = urls(job)
        canonical = canonical_url(job.employer_url or job.url)
        ats = next((identity(u) for u in links if identity(u)), None)
        label = normalized(job.company) + "|" + normalized(job.title)
        # A user-confirmed employer page augments the reviewed job even if its
        # title or tracking URL differs from the original aggregator.
        key = (
            job.external_id
            if provider == "confirmed"
            else self.resolve(provider, job, label, canonical, ats)
        )
        new = key is None
        if new:
            key = uuid4().hex[:16]
            self.db.execute("INSERT INTO jobs(id,first_seen) VALUES(?,?)", (key, now))
        data = job.model_dump_json()
        previous = self.db.execute(
            "SELECT data FROM sources WHERE provider=? AND external_id=?", (provider, job.external_id)
        ).fetchone()
        if not previous or previous["data"] != data:
            self.db.execute(
                "INSERT INTO versions VALUES(?,?,?,?,?)", (key, provider, now, job.digest, data)
            )
        self.db.execute(
            "INSERT OR REPLACE INTO sources VALUES(?,?,?,?,?,?,?,?)",
            (provider, job.external_id, key, job.url, canonical, ats, data, now),
        )
        records = [
            Vacancy.model_validate_json(s[0])
            for s in self.db.execute("SELECT data FROM sources WHERE job=? ORDER BY rowid DESC", (key,))
        ]
        best = max(records, key=lambda x: (bool(x.employer_url), len(x.description)))
        if not best.description:
            rich = max(records, key=lambda x: len(x.description))
            best = best.model_copy(update={"description": rich.description, "original": rich.original})
        self.db.execute(
            "UPDATE jobs SET data=?,content_hash=?,label=?,last_seen=? WHERE id=?",
            (best.model_dump_json(), best.digest, label, now, key),
        )
        if ":" in provider:
            if closed(job):
                self.check(key, "closed", "feed_expiry:" + provider)
            else:
                self.check(key, "verified_open", "published:" + provider)
        elif closed(job) and not best.employer_url:
            self.check(key, "possibly_closed", "advertised_expiry")
        if expansion != "off":
            for url in links:
                if recognize(url):
                    self.watch(url, active=expansion == "monitor", suggestion=True)
        return key, new

    def reconcile(self, feed, seen, batch):
        if batch.status != "success":
            return
        previous = self.db.execute("SELECT DISTINCT job FROM sources WHERE provider=?", (feed,))
        for (key,) in previous:
            if key not in seen and self.get(key)[0]["status"] not in {"closed", "possibly_closed"}:
                self.check(key, "possibly_closed", "absent_from_complete_feed:" + feed)

    def sources(self, key):
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT provider,external_id,url,last_seen FROM sources WHERE job=?", (key,)
            )
        ]

    def cached(self, key, compute):
        if self.read_only:
            return compute()
        row = self.db.execute("SELECT result FROM cache WHERE key=?", (key,)).fetchone()
        if row:
            return json.loads(row[0])
        result = compute()
        self.db.execute("INSERT OR REPLACE INTO cache VALUES(?,?)", (key, json.dumps(result)))
        return result
