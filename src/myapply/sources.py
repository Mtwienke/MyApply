import ipaddress
import json
import re
import socket
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from .data import ApplyError, Source, Sources, public_web_url

MAX_PAGE = 2_500_000
MAX_TEXT = 24000
ABOUT_LINK = re.compile(
    r"ueber[- /]uns|über[- /]uns|about[- /]us|/about/?$|/unternehmen/?$", re.IGNORECASE,
)
EMPLOYER_LINK = re.compile(
    r"unternehmenswebseite|unternehmenswebsite|firmenseite|company website", re.IGNORECASE,
)
BOARD_TITLE = re.compile(r"Job Application for (.+) at (.+)")


@dataclass
class Page:
    url: str
    text: str
    company: str = ""
    title: str = ""
    official: list[str] = field(default_factory=list)
    reviews: list[str] = field(default_factory=list)


def _check_destination(url):
    try:
        parts = urlsplit(public_web_url(url))
        if parts.port not in (None, 80, 443):
            raise ValueError
        addresses = socket.getaddrinfo(parts.hostname, parts.port, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(record[4][0]).is_global for record in addresses):
            raise ValueError
    except (ValueError, OSError):
        raise ApplyError("Source URL does not resolve to a public HTTP(S) destination.") from None


def _download(url):
    try:
        with httpx.Client(
            timeout=httpx.Timeout(15, connect=8),
            headers={"User-Agent": "MyApply/0.1 (job application assistant)"},
            trust_env=False,
        ) as client:
            for _ in range(6):
                _check_destination(url)
                with client.stream("GET", url) as response:
                    if response.is_redirect and response.next_request:
                        url = str(response.next_request.url)
                        continue
                    location = response.headers.get("location")
                    if response.is_redirect and location:
                        url = urljoin(url, location)
                        continue
                    response.raise_for_status()
                    mime = response.headers.get("content-type", "").split(";")[0].lower()
                    if mime not in ("text/html", "application/xhtml+xml", "text/plain", ""):
                        raise ApplyError(f"Unsupported source type ({mime}).")
                    buffer = bytearray()
                    for chunk in response.iter_bytes():
                        buffer.extend(chunk)
                        if len(buffer) > MAX_PAGE:
                            raise ApplyError("Source page exceeds the download limit.")
                    return url, buffer.decode(response.encoding or "utf-8", errors="replace"), mime
    except httpx.HTTPStatusError as exc:
        raise ApplyError(f"Source returned HTTP {exc.response.status_code}.") from None
    except httpx.HTTPError:
        raise ApplyError("Could not retrieve the source.") from None
    raise ApplyError("Too many redirects for the source URL.")


def _job_records(data):
    if isinstance(data, dict):
        types = data.get("@type", [])
        if types == "JobPosting" or isinstance(types, list) and "JobPosting" in types:
            yield data
        for child in data.values():
            if isinstance(child, (list, dict)):
                yield from _job_records(child)
    elif isinstance(data, list):
        for child in data:
            yield from _job_records(child)


def _links(url, candidates):
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            try:
                yield public_web_url(urljoin(url, candidate.strip()))
            except ValueError:
                pass


def _text(markup):
    return BeautifulSoup(markup, "html.parser").get_text(" ", strip=True)


def _extract(url, content, mime, *, posting=False):
    if mime == "text/plain":
        return Page(url, content.strip())
    soup = BeautifulSoup(content, "html.parser")
    page = Page(url, "")
    description = []
    if posting:
        if soup.title:
            match = BOARD_TITLE.fullmatch(soup.title.get_text(" ", strip=True))
            if match:
                page.title, page.company = match.groups()
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                job = next(_job_records(json.loads(script.get_text())), None)
            except (ValueError, RecursionError):
                continue
            if job:
                org = job.get("hiringOrganization")
                org = org if isinstance(org, dict) else {}
                page.title = str(job.get("title") or page.title)
                page.company = str(org.get("name") or page.company)
                same_as = org.get("sameAs")
                aliases = same_as if isinstance(same_as, list) else [same_as]
                for candidate in _links(url, [org.get("url"), *aliases]):
                    host = (urlsplit(candidate).hostname or "").removeprefix("www.")
                    if host == "kununu.com" or host.endswith(".kununu.com"):
                        page.reviews.append(candidate)
                    elif not host.endswith(("linkedin.com", "facebook.com", "xing.com", "wikipedia.org")):
                        page.official.append(candidate)
                for name in (
                    "title", "description", "responsibilities", "qualifications", "skills",
                    "experienceRequirements", "educationRequirements", "employmentType",
                    "jobLocation", "jobLocationType", "validThrough",
                ):
                    if job.get(name):
                        description.append(f"{name}: {_text(str(job[name]))}")
                break

        posting_host = (urlsplit(url).hostname or "").removeprefix("www.")
        if posting_host.endswith((".jobs.personio.de", ".jobs.personio.com")):
            # Personio's employer metadata can include the career site's tagline.
            page.company = page.company.partition(": ")[0].strip()
        if page.company:
            description.insert(0, f"Arbeitgeber: {page.company}")
        for link in soup.find_all("a", href=True):
            candidate = next(_links(url, [link["href"]]), None)
            if not candidate:
                continue
            target = urlsplit(candidate)
            host = (target.hostname or "").removeprefix("www.")
            label = link.get_text(" ", strip=True)
            company_home = (
                page.company and host != posting_host and target.path in ("", "/")
                and host.partition(".")[0] == re.sub(r"[^a-z0-9-]", "", page.company.lower())
            )
            if host == "kununu.com" or host.endswith(".kununu.com"):
                page.reviews.append(candidate)
            elif company_home or EMPLOYER_LINK.search(label) or (
                host == posting_host and ABOUT_LINK.search(f"{target.path} {label}".strip())
            ):
                page.official.append(candidate)

    heading = soup.find("h1")
    if posting and not page.title and heading:
        page.title = heading.get_text(" ", strip=True)
    for element in soup(["script", "style", "noscript", "nav", "footer", "svg", "form", "aside"]):
        element.decompose()
    body = soup.find("main") or soup.find("article") or soup.body or soup
    visible = "\n".join(body.stripped_strings)
    page.text = "\n\n".join(filter(None, ("\n".join(description), visible)))
    return page


def collect(url, *, offer_text=None, company_urls=(), review_urls=()):
    warnings = []
    if offer_text is None:
        posting = _extract(*_download(url), posting=True)
        if len(posting.text) < 140:
            raise ApplyError("The page did not expose a readable job description.")
    else:
        posting = Page(url, offer_text.strip())
    if not posting.text:
        raise ApplyError("Provide the text of the job posting.")

    def source(page, source_id, kind):
        if len(page.text) > MAX_TEXT:
            warnings.append(f"{source_id}: Quellentext auf {MAX_TEXT} Zeichen gekürzt.")
        return Source(id=source_id, kind=kind, url=page.url, text=page.text[:MAX_TEXT])

    results = [source(posting, "angebot", "posting")]
    seen = {posting.url, url}
    for kind, prefix, urls in (
        ("official", "unternehmen", [*company_urls, *posting.official]),
        ("review", "bewertung", [*review_urls, *posting.reviews]),
    ):
        attempted = 0
        for candidate in urls:
            candidate = urlsplit(candidate)._replace(fragment="").geturl()
            if candidate in seen:
                continue
            seen.add(candidate)
            attempted += 1
            try:
                page = _extract(*_download(candidate))
                if page.url not in (posting.url, url) and page.text:
                    results.append(source(page, f"{prefix}-{attempted}", kind))
                elif not page.text:
                    warnings.append(f"{candidate}: Kein lesbarer Text.")
            except ApplyError as exc:
                warnings.append(f"{candidate}: {exc}")
            if attempted >= (2 if kind == "official" else 1):
                break

    if not any(item.kind == "official" for item in results):
        warnings.append("Keine offizielle Unternehmensquelle zusätzlich zur Ausschreibung verfügbar.")
    return Sources(sources=results, warnings=warnings), posting
