"""Employer observations are source-scoped. Name similarity is a lookup hint, not identity."""

import re
import unicodedata
from typing import Callable, Protocol
from urllib.parse import urlsplit

from .. import access
from ..data import Record, Short
from ..sources import public_http_url
from .description import quality
from .employers import FEEDS, recognize
from .store import digest


def migrate(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS organizations(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, normalized TEXT NOT NULL, decision TEXT DEFAULT 'observed',
        attempted REAL, verified REAL, failures INTEGER DEFAULT 0, retry REAL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS org_normal ON organizations(normalized);
    CREATE TABLE IF NOT EXISTS org_names(org TEXT,name TEXT, normalized TEXT,PRIMARY KEY(org,name));
    CREATE INDEX IF NOT EXISTS org_alias ON org_names(normalized,org);
    CREATE TABLE IF NOT EXISTS org_sites(org TEXT,kind TEXT,url TEXT,feed TEXT,platform TEXT,
        provenance TEXT,trusted INTEGER,PRIMARY KEY(org,kind,url));
    CREATE TABLE IF NOT EXISTS org_jobs(provider TEXT,external_id TEXT,job TEXT,org TEXT,seen TEXT,source_row INTEGER,quality TEXT,
        PRIMARY KEY(provider,external_id));
    CREATE INDEX IF NOT EXISTS org_job ON org_jobs(job);
    CREATE INDEX IF NOT EXISTS org_count ON org_jobs(org);
    CREATE TABLE IF NOT EXISTS employer_documents(
        id TEXT PRIMARY KEY,org TEXT,url TEXT,method TEXT,feed TEXT,linked_job TEXT,source_job TEXT,
        retrieved REAL,expires REAL,hash TEXT,data TEXT,quality TEXT,version TEXT);
    CREATE INDEX IF NOT EXISTS doc_org ON employer_documents(org);
    CREATE INDEX IF NOT EXISTS doc_url ON employer_documents(org,url,method,retrieved);
    CREATE INDEX IF NOT EXISTS doc_feed ON employer_documents(feed);
    CREATE TABLE IF NOT EXISTS vacancy_links(job TEXT,doc TEXT,decision TEXT,reason TEXT,base_hash TEXT,
        PRIMARY KEY(job,doc));
    CREATE TABLE IF NOT EXISTS link_reviews(job TEXT,doc TEXT,decision TEXT,PRIMARY KEY(job,doc));
    CREATE TABLE IF NOT EXISTS enrichment_work(job TEXT PRIMARY KEY,stamp TEXT,attempted REAL,retry REAL,reason TEXT);
    CREATE TABLE IF NOT EXISTS enrichment_checks(job TEXT PRIMARY KEY,seen TEXT,checked REAL,decision TEXT);
    CREATE TABLE IF NOT EXISTS enrichment_requests(host TEXT,at REAL,kind TEXT);
    CREATE INDEX IF NOT EXISTS enrichment_day ON enrichment_requests(at);
    CREATE TABLE IF NOT EXISTS enrichment_cache(key TEXT PRIMARY KEY,until REAL,failures INTEGER,
        reason TEXT,hits INTEGER DEFAULT 0);
    """)
    if "quality" not in {row[1] for row in db.execute("PRAGMA table_info(org_jobs)")}:
        db.execute("ALTER TABLE org_jobs ADD COLUMN quality TEXT")


def name_key(name):
    value = unicodedata.normalize("NFKC", name).casefold()
    value = re.sub(r"[\W_]+", " ", value).strip()
    return re.sub(
        r"(?:\s+(?:gmbh(?: (?:und |co )*kg)?|co kg|mbh|ug|haftungsbeschränkt|ag|kg|se|"
        r"inc|incorporated|llc|ltd|limited|corp|corporation|plc|sarl|bv))+$",
        "",
        value,
    )


def platform(url):
    feed = recognize(url)
    if feed:
        return feed.split(":")[0]
    host = urlsplit(url).hostname or ""
    for suffix, name in (
        ("myworkdayjobs.com", "workday"),
        ("successfactors.eu", "successfactors"),
        ("successfactors.com", "successfactors"),
        ("softgarden.io", "softgarden"),
        ("softgarden.de", "softgarden"),
        ("recruitee.com", "recruitee"),
        ("teamtailor.com", "teamtailor"),
    ):
        if host == suffix or host.endswith("." + suffix):
            return name
    return ""


def site(db, org, kind, url, provenance, trusted):
    public_http_url(url)
    access.check(url)
    db.execute(
        """INSERT INTO org_sites VALUES(?,?,?,?,?,?,?) ON CONFLICT(org,kind,url) DO UPDATE SET
               trusted=max(trusted,excluded.trusted),
               provenance=CASE WHEN excluded.trusted>trusted THEN excluded.provenance ELSE provenance END""",
        (org, kind, url, recognize(url), platform(url), provenance, trusted),
    )


def forbidden(db):
    return access.recorded(db)


def observe(db, row, job):
    name = job.company.strip()
    if not name:
        return None
    provider = row["provider"]
    # Exact spellings within an observation source form review buckets. A separate
    # feed tenant/domain cannot inherit the bucket's trust by a normalized-name match.
    org = digest(provider, name.casefold(), urlsplit(job.corporate_url or "").hostname or "")[:20]
    db.execute(
        "INSERT OR IGNORE INTO organizations(id,name,normalized) VALUES(?,?,?)", (org, name, name_key(name))
    )
    db.execute("INSERT OR IGNORE INTO org_names VALUES(?,?,?)", (org, name, name_key(name)))
    db.execute(
        "INSERT OR REPLACE INTO org_jobs VALUES(?,?,?,?,?,?,?)",
        (
            provider,
            row["external_id"],
            row["job"],
            org,
            row["last_seen"],
            row["rowid"],
            quality(job.description, provider)["level"],
        ),
    )
    official = provider.partition(":")[0] in FEEDS or provider == "confirmed"
    posting = job.employer_url or job.url
    if official and posting != job.apply_url and access.permitted(posting):
        site(db, org, "posting:" + row["job"], posting, provider, True)
    if provider.partition(":")[0] in FEEDS and recognize(job.url) == provider:
        # Store a tenant URL, not a particular opening or an application button.
        p = urlsplit(job.url)
        root = p._replace(
            path="/" if provider.startswith("personio:") else "/" + provider.partition(":")[2],
            query="",
            fragment="",
        ).geturl()
        if access.permitted(root):
            site(db, org, "careers", root, provider, True)
    elif provider != "workingstudentjobs" and job.corporate_url and access.permitted(job.corporate_url):
        site(db, org, "corporate", job.corporate_url, provider, False)
    return org


class EmployerInput(Record):
    id: Short
    corporate: list[str] = []
    careers: list[str] = []
    aliases: list[Short] = []
    postings: dict[str, str] = {}  # job ID -> independently confirmed original posting


def confirm(db, record, expansion, profile):
    from time import time

    if not (record.corporate or record.careers or record.postings):
        raise ValueError("Confirm at least one independently identified employer URL.")
    org = db.execute("SELECT decision FROM organizations WHERE id=?", (record.id,)).fetchone()
    if not org or org[0] == "rejected":
        raise ValueError("Unknown or rejected employer; import cannot override a rejection.")
    for alias in record.aliases:
        db.execute("INSERT OR IGNORE INTO org_names VALUES(?,?,?)", (record.id, alias, name_key(alias)))
    for kind, urls in (("corporate", record.corporate), ("careers", record.careers)):
        for url in urls:
            site(db, record.id, kind, url, "manual", True)
            feed = recognize(url)
            if feed and expansion != "off":
                db.execute(
                    "INSERT OR IGNORE INTO employers(feed,priority,active,profile) VALUES(?,0,?,?)",
                    (feed, expansion == "monitor", profile),
                )
    for key, url in record.postings.items():
        if not db.execute("SELECT 1 FROM org_jobs WHERE org=? AND job=?", (record.id, key)).fetchone():
            raise ValueError("Posting confirmation must refer to an observed job for this employer.")
        site(db, record.id, "posting:" + key, url, "manual", True)
    db.execute(
        "UPDATE organizations SET decision='confirmed',verified=?,retry=0 WHERE id=?", (time(), record.id)
    )


class EmployerSearch(Protocol):
    """Optional licensed API adapter. Use the supplied GET transport, return suggestions only."""

    def suggest(self, company_name: str, get_json: Callable[[str], object]) -> list[str]: ...


def unresolved(db):
    rows = db.execute("""SELECT o.id,o.name,o.normalized,count(DISTINCT j.job) vacancies,o.failures,o.retry,
        count(DISTINCT CASE WHEN j.quality!='substantive' AND v.status NOT IN ('closed','possibly_closed')
        THEN j.job END) needing_text, max(j.seen) last_seen
        FROM organizations o JOIN org_jobs j ON j.org=o.id JOIN jobs v ON v.id=j.job WHERE o.decision!='rejected'
        AND NOT EXISTS(SELECT 1 FROM org_sites s WHERE s.org=o.id AND s.trusted)
        GROUP BY o.id ORDER BY needing_text DESC,vacancies DESC,last_seen DESC,o.name,o.id""")
    results = []
    for row in rows:
        suggestions = db.execute(
            """SELECT url,provenance FROM org_sites WHERE org=? AND NOT trusted
            UNION SELECT DISTINCT s.url,'similar name in verified registry; check identity'
            FROM org_names n JOIN org_sites s ON s.org=n.org JOIN organizations o ON o.id=n.org
            WHERE n.normalized=? AND o.decision!='rejected' AND s.kind IN ('careers','corporate') AND s.trusted
            ORDER BY url LIMIT 10""",
            (row["id"], row["normalized"]),
        )
        results.append(
            dict(
                row,
                query=f'"{row["name"]}" Karriere Careers',
                verified=False,
                corporate=[],
                careers=[],
                suggestions=[dict(s) for s in suggestions],
            )
        )
    return results


def import_records(data):
    if not isinstance(data, list):
        raise ValueError("Expected a JSON array of employer confirmations")
    records = []
    for row in data:
        if "verified" in row:
            if row["verified"] is not True:
                continue
            row = {k: v for k, v in row.items() if k in EmployerInput.model_fields}
        record = EmployerInput.model_validate(row)
        if not (record.corporate or record.careers or record.postings):
            raise ValueError("A verified import needs an independently confirmed URL")
        records.append(record)
    return records
