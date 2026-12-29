"""Opt-in employer reads. Browser assets, APIs, robots and redirects share one transport."""

import json
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from .. import access, sources
from ..data import JobIssue
from .employers import FEEDS
from .providers import Batch, Failure
from .stellenpilot.text import strip_html

HTML = ("text/html", "application/xhtml+xml", "text/plain", "")
API = ("application/json", "application/xml", "text/xml", "text/plain")
JS = ("text/javascript", "application/javascript")
CAREERS = re.compile(
    r"karriere|stellenangebote|offene stellen|arbeiten bei|careers?|join us|open positions|"
    r"vacancies|\bjobs\b",
    re.I,
)
CHALLENGE = re.compile(
    r"captcha|verify (?:that )?you are human|access denied|just a moment|"
    r"checking your browser|anmeldung erforderlich|please sign in",
    re.I,
)


class Network:
    def __init__(self, ledger, settings):
        self.db = ledger.db
        self.settings = settings
        self.robots = {}
        self.manager = self.browser = None
        self.blocked = {access.destination(u) for u in access.recorded(self.db)}

    def allowed(self, url):
        access.check(sources.public_http_url(url))
        if access.destination(url) in self.blocked:
            raise Failure("restricted_source")
        p = urlsplit(url)
        if p.scheme != "https" or p.hostname not in self.settings.hosts:
            raise Failure("host_not_enabled")
        return p.hostname

    def reserve(self, host, kind, delay=0):
        if self.db.in_transaction:
            raise RuntimeError("End the write transaction before network acquisition")
        now = time.time()
        start = now - now % 86400
        total, domain, pages = self.db.execute(
            """SELECT count(*),coalesce(sum(host=?),0),
            coalesce(sum(kind='browser'),0) FROM enrichment_requests WHERE at>=?""",
            (host, start),
        ).fetchone()
        if (
            not self.settings.max_concurrent_requests
            or total >= self.settings.daily_requests
            or domain >= self.settings.domain_requests
        ):
            raise Failure("request_budget")
        if kind == "browser" and pages >= self.settings.daily_browser_pages:
            raise Failure("browser_budget")
        cooldown = self.db.execute(
            "SELECT until FROM enrichment_cache WHERE key=?", ("origin:" + host,)
        ).fetchone()
        if cooldown and cooldown[0] > now:
            raise Failure("retry_after")
        last = self.db.execute("SELECT max(at) FROM enrichment_requests WHERE host=?", (host,)).fetchone()[
            0
        ]
        wait = (last or 0) + max(delay, self.settings.interval_seconds) - now
        if wait > 30:
            raise Failure("domain_interval")
        if wait > 0:
            time.sleep(wait)
        with self.db:
            self.db.execute("INSERT INTO enrichment_requests VALUES(?,?,?)", (host, time.time(), kind))

    def rules(self, url):
        origin = "https://" + self.allowed(url)
        if origin not in self.robots:
            try:
                _, text, _ = self.get(origin + "/robots.txt", ("text/plain", ""), robots=True)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    raise Failure("robots_unavailable") from None
                text = ""
            self.robots[origin] = access.Robots(text)
        return self.robots[origin].delay(url)

    def get(self, url, accepted=HTML, *, robots=False):
        host = self.allowed(url)
        for _ in range(5):
            if self.allowed(url) != host:
                raise Failure("cross_origin_redirect")
            delay = 0 if robots else self.rules(url)
            for attempt in range(self.settings.retries + 1):
                self.reserve(host, "robots" if robots else "get", delay)
                target, ips = sources._public_destination(url)
                try:
                    final, body, mime = sources._download_ip(
                        target,
                        ips[0],
                        time.monotonic() + 15,
                        limit=self.settings.response_bytes,
                        accepted=accepted,
                    )
                    break
                except httpx.HTTPStatusError as exc:
                    status = exc.response.status_code
                    retry = exc.response.headers.get("Retry-After")
                    if status == 429 or retry:
                        try:
                            until = (
                                time.time() + int(retry)
                                if retry and retry.isdigit()
                                else parsedate_to_datetime(retry).timestamp()
                            )
                        except (TypeError, ValueError, OverflowError):
                            until = time.time() + 3600
                        with self.db:
                            self.db.execute(
                                "INSERT OR REPLACE INTO enrichment_cache VALUES(?,?,1,'retry_after',0)",
                                ("origin:" + host, until),
                            )
                        raise Failure("retry_after") from None
                    if status < 500 or attempt == self.settings.retries:
                        raise
                except httpx.TransportError:
                    if attempt == self.settings.retries:
                        raise
                time.sleep(2**attempt)
            if body is not None:
                return final, body, mime
            if robots:
                raise Failure("robots_unavailable")
            url = final
        raise Failure("redirect_limit")

    def feed(self, feed):
        name, tenant = feed.split(":")
        batch = Batch()

        def read(url, *, params=None, xml=False):
            target = str(httpx.URL(url, params=params)) if params else url
            try:
                _, text, _ = self.get(target, API)
            except httpx.HTTPStatusError as exc:
                raise Failure(f"http_{exc.response.status_code}") from None
            return text if xml else json.loads(text)

        cursor = None
        for _ in range(3):
            cursor = FEEDS[name].fetch(read, batch, {"tenant": tenant}, cursor, {})
            if batch.errors:
                raise Failure("invalid_feed_record")
            if cursor is None:
                break
        if cursor is not None or batch.pending:
            raise Failure("incomplete_feed")
        return batch.jobs

    def render(self, url, shell):
        host = self.allowed(url)
        if (
            host not in self.settings.browser_hosts
            or not self.settings.daily_browser_pages
            or not self.settings.max_concurrent_pages
        ):
            raise Failure("browser_disabled")
        self.rules(url)
        self.reserve(host, "browser")
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise Failure("browser_unavailable") from None
        if self.browser is None:
            self.manager = sync_playwright().start()
            self.browser = self.manager.chromium.launch(
                proxy={"server": "http://127.0.0.1:9"},
                args=[
                    "--disable-background-networking",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                ],
            )
        context = self.browser.new_context(service_workers="block", offline=True, accept_downloads=False)
        try:
            context.route_web_socket("**/*", lambda ws: ws.close())
            page = context.new_page()

            # Never continue a browser request onto the network. Only replay the inspected
            # document and same-origin public script files through our pinned HTTP client.
            def route(request_route):
                req = request_route.request
                try:
                    if req.method == "GET" and self.allowed(req.url) == host:
                        if (
                            req.url == url
                            and req.resource_type == "document"
                            and req.frame == page.main_frame
                        ):
                            return request_route.fulfill(
                                body=shell,
                                headers={
                                    "Content-Type": "text/html",
                                    "Content-Security-Policy": "default-src 'none'; script-src 'self' 'unsafe-inline'; "
                                    "form-action 'none'; frame-src 'none'; connect-src 'none'",
                                },
                            )
                        if req.resource_type == "script" and urlsplit(req.url).path.endswith(
                            (".js", ".mjs")
                        ):
                            _, text, mime = self.get(req.url, JS)
                            return request_route.fulfill(body=text, content_type=mime)
                except (Failure, JobIssue, httpx.HTTPError, ValueError):
                    pass
                request_route.abort()

            context.route("**/*", route)
            page.set_default_timeout(self.settings.browser_timeout_ms)
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_selector(
                "main li, article p, [itemprop=description], script[type='application/ld+json']",
                state="attached",
            )
            body = page.content()
            if len(body.encode()) > self.settings.response_bytes:
                raise Failure("response_too_large")
            return body
        finally:
            context.close()

    def close(self):
        try:
            if self.browser:
                self.browser.close()
        finally:
            if self.manager:
                self.manager.stop()


FIELDS = {
    "title": "title",
    "responsibilities": "responsibilities",
    "qualifications": "required_qualifications",
    "preferredQualifications": "preferred_qualifications",
    "jobBenefits": "benefits",
    "jobLocation": "location",
    "jobLocationType": "mode",
    "workHours": "hours",
    "employmentType": "employment",
    "baseSalary": "salary",
    "jobStartDate": "start",
    "validThrough": "deadline",
    "inLanguage": "languages",
    "educationRequirements": "study_requirements",
    "identifier": "reference",
    "experienceRequirements": "experience",
    "skills": "skills",
    "jobDuration": "duration",
    "occupationalCategory": "occupational_category",
    "department": "department",
}

SECTIONS = {
    "responsibilities": r"(?:deine |ihre |your )?(?:aufgaben|tätigkeiten|tasks|responsibilities)|what you.ll do",
    "required_qualifications": r"(?:dein |ihr |your )?(?:profil|anforderungen|requirements|qualifications)|das bringst du mit",
    "preferred_qualifications": r"preferred qualifications|nice to have|wünschenswert",
    "benefits": r"benefits|wir bieten|das bieten wir|what we offer",
}


def field_text(value):
    if isinstance(value, dict):
        keys = (
            "value",
            "name",
            "address",
            "addressLocality",
            "addressRegion",
            "addressCountry",
            "currency",
            "minValue",
            "maxValue",
            "unitText",
        )
        return " ".join(filter(None, (field_text(value[k]) for k in keys if k in value)))
    if isinstance(value, list):
        return "; ".join(map(field_text, value))
    return strip_html(str(value))[:4000]


def public_page(body):
    soup = BeautifulSoup(body, "html.parser")
    if CHALLENGE.search(
        (soup.title.get_text() if soup.title else "") + " " + soup.get_text(" ", strip=True)[:350]
    ):
        raise Failure("access_gate")
    return soup


def extract(url, body):
    soup = public_page(body)
    records = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            records.extend(sources._job_records(json.loads(script.get_text())))
        except (ValueError, RecursionError):
            continue
    if len(records) > 1:
        records = [r for r in records if r.get("url") == url]
        if len(records) != 1:
            raise Failure("ambiguous_page")
    r = records[0] if records else {}
    fields = {dest: field_text(r[src]) for src, dest in FIELDS.items() if r.get(src)}
    if isinstance(r.get("hiringOrganization"), dict) and r["hiringOrganization"].get("name"):
        fields["company"] = field_text(r["hiringOrganization"]["name"])
    for node in soup.select(
        "header nav, nav, aside, footer, form, script, style, noscript, svg, [role=navigation], "
        "[role=dialog], .cookie-banner, .related-jobs"
    ):
        node.decompose()
    container = (
        soup.select_one("[itemprop=description], .job-description, #job-description")
        or soup.find("article")
        or soup.find("main")
        or soup
    )
    for subheading in container.select("h2,h3,h4"):
        label = subheading.get_text(" ", strip=True).rstrip(":")
        key = next((k for k, pattern in SECTIONS.items() if re.fullmatch(pattern, label, re.I)), None)
        if key and key not in fields:
            passages = []
            for sibling in subheading.find_next_siblings():
                if sibling.name in {"h1", "h2", "h3", "h4"} or sibling.select_one("h1,h2,h3,h4"):
                    break
                passages.append(sibling.get_text("\n", strip=True))
            if any(passages):
                fields[key] = "\n".join(filter(None, passages))[:4000]
    heading = soup.find("h1")
    title = fields.get("title") or (heading.get_text(" ", strip=True) if heading else "")
    text = strip_html(r.get("description", "")) if isinstance(r.get("description"), str) else ""
    text = text or container.get_text("\n", strip=True)
    if sources.EXPIRED.search(text) or sources._expired(fields.get("deadline"), datetime.now(timezone.utc)):
        raise Failure("posting_expired")
    parts = [text, *(f"{k}: {v}" for k, v in fields.items() if k != "title" and v not in text)]
    description = "\n".join(
        dict.fromkeys(line.strip() for line in "\n".join(parts).splitlines() if line.strip())
    )
    return title, description[: sources.MAX_TEXT], fields, "json-ld" if r else "html"


def career_links(url, body):
    soup = public_page(body)
    for a in soup.select("a[href]"):
        label = a.get_text(" ", strip=True)
        if sources.APPLY_LINK.search(label):
            continue
        dest = urljoin(url, a["href"])
        if access.permitted(dest) and urlsplit(dest).scheme == "https":
            yield dest, label
