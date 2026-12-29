"""Network boundary, applied before DNS and again at every redirect."""

import posixpath
import re
import sqlite3
from contextlib import closing, contextmanager
from contextvars import ContextVar
from urllib.parse import unquote, urlsplit
from urllib.robotparser import RobotFileParser

from .data import JobIssue

_forbidden = ContextVar("human_only_destinations", default=None)
BOARD = "workingstudentjobs.de"


def destination(url):
    p = urlsplit(url)
    host = (p.hostname or "").rstrip(".").lower().encode("idna").decode()
    path = unquote(unquote(p.path)).replace("\\", "/").lower()
    return host, posixpath.normpath("/" + path.lstrip("/"))


@contextmanager
def human_only(urls):
    token = _forbidden.set((_forbidden.get() or frozenset()) | {destination(u) for u in urls if u})
    try:
        yield
    finally:
        _forbidden.reset(token)


def recorded(db):
    # Include historical values: a changed referral target remains human-only.
    return [
        r[0]
        for r in db.execute("""SELECT json_extract(data,'$.apply_url') FROM versions
        UNION SELECT json_extract(data,'$.apply_url') FROM sources""")
        if r[0]
    ]


@contextmanager
def workspace(root):
    path = root / ".private/discovery/ledger.sqlite3"
    urls = []
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            urls = recorded(db)
    with human_only(urls):
        yield


def scoped():
    return _forbidden.get() is not None


def check(url, *, board_api=False):
    host, path = destination(url)
    restricted = (host, path) in (_forbidden.get() or ())
    if host == BOARD or host.endswith("." + BOARD):
        restricted |= not (
            board_api
            and host == "www." + BOARD
            and urlsplit(url).scheme == "https"
            and urlsplit(url).path in {"/api/v1/cities", "/api/v1/jobs"}
        )
    restricted |= bool(
        re.search(
            r"/(?:apply|application|applications/new|bewerben|bewerbung|referral|"
            r"redirect|track|tracking|click)(?:/|\.|$)",
            path,
        )
    )
    restricted |= bool(
        re.search(
            r"(?:^|&)(?:redirect(?:_url)?|apply_url|referral|"
            r"(?:action|mode)=(?:apply|application))\b",
            unquote(urlsplit(url).query).lower(),
        )
    )
    if restricted:
        raise JobIssue(
            "restricted_source",
            "This destination is for deliberate human interaction only.",
            needs_input=True,
        )


def permitted(url):
    try:
        check(url)
        return True
    except (JobIssue, ValueError, UnicodeError):
        return False


class Robots:
    """Conservative path matching including wildcard rules on older Python versions."""

    def __init__(self, text):
        self.rules = RobotFileParser()
        self.rules.parse(text.splitlines())
        self.forbidden = []
        agents, directives = [], False
        for line in text.splitlines():
            key, _, value = line.partition("#")[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                if directives:
                    agents = []
                agents.append(value.lower())
                directives = False
            elif key:
                directives = True
                if key == "disallow" and value and any(a == "*" or a in "myapply" for a in agents):
                    pattern = re.escape(unquote(value.rstrip("$"))).replace(r"\*", ".*")
                    self.forbidden.append(re.compile("^" + pattern + ("$" if value.endswith("$") else "")))

    def delay(self, url):
        parts = urlsplit(url)
        path = unquote(parts.path + ("?" + parts.query if parts.query else ""))
        if not self.rules.can_fetch("MyApply", url) or any(p.match(path) for p in self.forbidden):
            raise JobIssue(
                "robots_disallow", "The site's robots policy excludes this page.", needs_input=True
            )
        rate = self.rules.request_rate("MyApply")
        return max(
            self.rules.crawl_delay("MyApply") or 0, rate.seconds / max(1, rate.requests) if rate else 0
        )
