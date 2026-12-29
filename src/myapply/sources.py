import ipaddress
import json
import re
import socket
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from html import unescape
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from . import access
from .data import ApplyError, JobIssue, Source, Sources, public_web_url

MAX_PAGE = 2_500_000
MAX_TEXT = 24000
PROXY_DNS_RANGE = ipaddress.ip_network("198.18.0.0/15")
ABOUT_LINK = re.compile(
    r"ueber[- /]uns|über[- /]uns|about[- /]us|/about/?$|/unternehmen/?$",
    re.IGNORECASE,
)
EMPLOYER_LINK = re.compile(
    r"unternehmenswebseite|unternehmenswebsite|firmenseite|company website",
    re.IGNORECASE,
)
BOARD_TITLE = re.compile(r"Job Application for (.+) at (.+)")
APPLY_LINK = re.compile(
    r"(?:jetzt bewerben|online bewerben|zur bewerbung|apply now|apply for this job)", re.IGNORECASE
)
EXPIRED = re.compile(
    r"^(?:this (?:job|position|posting|vacancy) (?:is (?:no longer (?:available|active)|closed)|has (?:expired|been filled))"
    r"|applications (?:are closed|are no longer (?:open|accepted))"
    r"|(?:diese|die|dieses|das) (?:stelle|ausschreibung|stellenanzeige|stellenangebot) ist nicht mehr (?:verfügbar|aktuell)"
    r"|(?:diese|die) stelle (?:ist bereits besetzt|wurde (?:bereits )?besetzt))\b",
    re.IGNORECASE | re.MULTILINE,
)
ACCESS_GATE = re.compile(
    r"^(?:access denied|just a moment|verify (?:that )?you are human|captcha required"
    r"|enable javascript to (?:continue|view)|bitte (?:anmelden|javascript aktivieren))\b",
    re.IGNORECASE,
)


@dataclass
class Page:
    url: str
    text: str
    company: str = ""
    title: str = ""
    official: list[str] = field(default_factory=list)
    reviews: list[str] = field(default_factory=list)
    method: str = "html"
    valid_through: str | None = None
    title_heading: str = ""


@dataclass(frozen=True)
class Posting:
    page: Page
    original_url: str
    retrieved_at: datetime


def public_http_url(value: str) -> str:
    public_web_url(value)
    parts = urlsplit(value)
    if "\\" in value or any(ord(char) < 33 or ord(char) == 127 for char in value):
        raise ValueError("URL contains an invalid character")
    if "%" in parts.hostname or parts.port not in (None, 443 if parts.scheme == "https" else 80):
        raise ValueError("URL must use a hostname and the default HTTP(S) port")
    try:
        httpx.URL(value)
    except httpx.InvalidURL:
        raise ValueError("URL is not a valid web address") from None
    return value


def _doh_addresses(hostname):
    ips = []
    # This optional fallback is only for DNS setups that return benchmark-range
    # proxy addresses. TLS authenticates the resolver at a fixed public address.
    with httpx.Client(
        timeout=5,
        trust_env=False,
        headers={
            "Host": "cloudflare-dns.com",
            "Accept": "application/dns-json",
        },
    ) as client:
        for kind in (1, 28):
            response = client.get(
                "https://1.1.1.1/dns-query",
                params={"name": hostname, "type": kind},
                extensions={"sni_hostname": "cloudflare-dns.com"},
            )
            response.raise_for_status()
            payload = response.json()
            if payload["Status"] == 0:
                ips.extend(
                    ipaddress.ip_address(record["data"])
                    for record in payload.get("Answer", [])
                    if record["type"] == kind
                )
    return list(dict.fromkeys(ips))


def _public_destination(url, *, doh=False):
    try:
        target = httpx.URL(public_http_url(url))
        hostname = target.raw_host.decode("ascii").lower().rstrip(".")
        if hostname == "localhost" or hostname.endswith(
            (".localhost", ".local", ".internal", ".home.arpa")
        ):
            raise ValueError
        addresses = socket.getaddrinfo(
            target.raw_host.decode("ascii"),
            target.port or (443 if target.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
        ips = list(dict.fromkeys(ipaddress.ip_address(record[4][0]) for record in addresses))
        if doh and ips and all(ip in PROXY_DNS_RANGE for ip in ips):
            try:
                ipaddress.ip_address(hostname)
            except ValueError:
                ips = _doh_addresses(hostname)
        if not ips or any(
            not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or isinstance(ip, ipaddress.IPv6Address)
            and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.scope_id)
            for ip in ips
        ):
            raise ValueError
    except ValueError:
        raise JobIssue(
            "invalid_destination",
            "Posting URL must resolve exclusively to public HTTP(S) addresses.",
            needs_input=True,
        ) from None
    except (OSError, httpx.HTTPError, KeyError, TypeError):
        raise JobIssue(
            "dns_failed", "Could not resolve the public posting URL.", needs_input=True, retryable=True
        ) from None
    return target, ips


def _download_ip(target, ip, deadline, *, limit=MAX_PAGE, accepted=None):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise httpx.ReadTimeout("Source retrieval timed out.")
    records = {
        "Host": target.netloc.decode("ascii"),
        "Accept-Encoding": "identity",
        "User-Agent": "MyApply/0.1 (job application assistant)",
    }
    # Connect to the checked address, with the original Host and TLS certificate name.
    # Use a fresh client so a redirect cannot reuse another hostname's TLS connection.
    with httpx.Client(
        timeout=httpx.Timeout(min(12, remaining), connect=min(5, remaining)),
        trust_env=False,
        headers=records,
    ) as client:
        with client.stream(
            "GET",
            target.copy_with(host=str(ip)),
            extensions={"sni_hostname": target.raw_host.decode("ascii")},
        ) as response:
            if response.is_redirect and response.headers.get("location"):
                return urljoin(str(target), response.headers["location"]), None, None
            response.raise_for_status()
            mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if mime not in (accepted or ("text/html", "application/xhtml+xml", "text/plain", "")):
                raise JobIssue(
                    "unsupported_source", "Posting URL did not return HTML or text.", needs_input=True
                )
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise JobIssue(
                    "unsupported_encoding",
                    "Posting server did not honor a plain download.",
                    needs_input=True,
                )
            buffer = bytearray()
            for chunk in response.iter_raw():
                if monotonic() >= deadline:
                    raise httpx.ReadTimeout("Source retrieval timed out.")
                buffer.extend(chunk)
                if len(buffer) > limit:
                    raise JobIssue(
                        "source_too_large", "Posting page exceeded the download limit.", needs_input=True
                    )
            return str(target), buffer.decode(response.encoding or "utf-8", errors="replace"), mime


def _download(url, *, doh=False):
    if not access.scoped():
        with access.workspace(Path.cwd()):
            return _download(url, doh=doh)
    deadline = monotonic() + 40
    origins = {}
    try:
        for _ in range(6):
            access.check(url)
            target, ips = _public_destination(url, doh=doh)
            origin = (target.scheme, target.netloc)
            if origin not in origins:
                robots = target.copy_with(path="/robots.txt", query=None, fragment=None)
                access.check(str(robots))
                try:
                    _, text, _ = _download_ip(
                        robots, ips[0], deadline, limit=500_000, accepted=("text/plain", "")
                    )
                    if text is None:
                        raise JobIssue(
                            "robots_unavailable",
                            "Could not verify redirected robots policy.",
                            needs_input=True,
                        )
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in {404, 410}:
                        raise JobIssue(
                            "robots_unavailable",
                            "Could not verify the site's robots policy.",
                            needs_input=True,
                        ) from None
                    text = ""
                origins[origin] = access.Robots(text)
            delay = origins[origin].delay(url)
            if delay > deadline - monotonic():
                raise JobIssue(
                    "domain_interval", "Site crawl delay exceeds the retrieval window.", needs_input=True
                )
            if delay:
                sleep(delay)
            for ip in ips[:3]:
                try:
                    url, content, mime = _download_ip(target, ip, deadline)
                    break
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if ip == ips[:3][-1]:
                        raise
            if content is not None:
                return url, content, mime
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        code = {404: "posting_not_found", 410: "posting_expired"}.get(status, "posting_inaccessible")
        raise JobIssue(
            code,
            f"Posting returned HTTP {status}. Provide the job text if it is still current.",
            needs_input=True,
            retryable=status >= 500,
        ) from None
    except httpx.HTTPError:
        raise JobIssue(
            "fetch_failed",
            "Could not retrieve the public posting. Check the URL or supply the text.",
            needs_input=True,
            retryable=True,
        ) from None
    except ValueError:
        raise JobIssue(
            "invalid_destination", "Posting returned an invalid redirect URL.", needs_input=True
        ) from None
    raise JobIssue("redirect_limit", "Posting redirected too many times.", needs_input=True)


def _job_records(data):
    if isinstance(data, dict):
        types = data.get("@type", [])
        if not isinstance(types, list):
            types = [types]
        if any(isinstance(kind, str) and kind.rsplit("/", 1)[-1] == "JobPosting" for kind in types):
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
    if "<" not in markup:
        return unescape(markup).strip()
    return BeautifulSoup(markup, "html.parser").get_text(" ", strip=True)


def _extract(url, content, mime, *, posting=False):
    if mime == "text/plain":
        return Page(url, content.strip(), method="text")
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
                records = list(_job_records(json.loads(script.get_text())))
            except (ValueError, RecursionError):
                continue
            if len(records) > 1:
                matching = [job for job in records if url in _links(url, [job.get("url"), job.get("@id")])]
                records = matching if len(matching) == 1 else []
            job = records[0] if records else None
            if job:
                org = job.get("hiringOrganization")
                org = org if isinstance(org, dict) else {}
                page.title = str(job.get("title") or page.title)
                page.company = str(org.get("name") or page.company)
                valid_through = job.get("validThrough")
                page.valid_through = valid_through if isinstance(valid_through, str) else None
                if isinstance(job.get("description"), str) and _text(job["description"]):
                    page.method = "json-ld"
                same_as = org.get("sameAs")
                aliases = same_as if isinstance(same_as, list) else [same_as]
                for candidate in _links(url, [org.get("url"), *aliases]):
                    host = (urlsplit(candidate).hostname or "").removeprefix("www.")
                    if host == "kununu.com" or host.endswith(".kununu.com"):
                        page.reviews.append(candidate)
                    elif not host.endswith(("linkedin.com", "facebook.com", "xing.com", "wikipedia.org")):
                        page.official.append(candidate)
                for name in (
                    "title",
                    "description",
                    "responsibilities",
                    "qualifications",
                    "skills",
                    "experienceRequirements",
                    "educationRequirements",
                    "employmentType",
                    "jobLocation",
                    "jobLocationType",
                    "validThrough",
                    "inLanguage",
                    "applicationInstructions",
                    "directApply",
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
        apply_links = set()
        for link in soup.find_all("a", href=True):
            candidate = next(_links(url, [link["href"]]), None)
            if not candidate:
                continue
            target = urlsplit(candidate)
            host = (target.hostname or "").removeprefix("www.")
            label = link.get_text(" ", strip=True)
            if APPLY_LINK.fullmatch(label) and len(apply_links) < 3 and candidate not in apply_links:
                description.append(f"Bewerbungslink ({label}): {candidate}")
                apply_links.add(candidate)
            company_home = (
                page.company
                and host != posting_host
                and target.path in ("", "/")
                and host.partition(".")[0] == re.sub(r"[^a-z0-9-]", "", page.company.lower())
            )
            if host == "kununu.com" or host.endswith(".kununu.com"):
                page.reviews.append(candidate)
            elif (
                company_home
                or EMPLOYER_LINK.search(label)
                or (host == posting_host and ABOUT_LINK.search(f"{target.path} {label}".strip()))
            ):
                page.official.append(candidate)

    heading = soup.find("h1") or soup.title
    page.title_heading = heading.get_text(" ", strip=True) if heading else ""
    if posting and not page.title:
        page.title = page.title_heading
    for element in soup(["script", "style", "noscript", "nav", "footer", "svg", "form", "aside"]):
        element.decompose()
    body = soup.find("main") or soup.find("article") or soup.body or soup
    visible = "\n".join(body.stripped_strings)
    page.text = "\n\n".join(filter(None, ("\n".join(description), visible)))
    return page


def _expired(valid_through, now):
    if not valid_through:
        return False
    try:
        if len(valid_through) == 10:
            return date.fromisoformat(valid_through) < now.date()
        deadline = datetime.fromisoformat(valid_through.replace("Z", "+00:00"))
        if deadline.tzinfo is None:
            return deadline < now.replace(tzinfo=None)
        return deadline < now
    except ValueError:
        return False


def extract_posting(url, *, offer_text=None, doh=False):
    """Fetch one public posting, or treat user-supplied text as the complete source."""
    if offer_text is not None:
        if not offer_text.strip():
            raise JobIssue("description_missing", "Provide the text of the job posting.", needs_input=True)
        return Posting(Page(url, offer_text.strip(), method="manual"), url, datetime.now(timezone.utc))
    page = _extract(*_download(url, doh=doh), posting=True)
    now = datetime.now(timezone.utc)
    if _expired(page.valid_through, now) or EXPIRED.search(page.text):
        raise JobIssue("posting_expired", "The posting appears to be closed or expired.", needs_input=True)
    if page.method != "json-ld" and ACCESS_GATE.match(page.title_heading or page.text):
        raise JobIssue(
            "posting_inaccessible",
            "Posting requires a browser interaction or is restricted. Supply its text.",
            needs_input=True,
        )
    if len(page.text) < 140:
        raise JobIssue(
            "description_missing",
            "The page did not expose a job description. Supply its text.",
            needs_input=True,
        )
    return Posting(page, url, now)


def collect(url, *, offer_text=None, company_urls=(), review_urls=()):
    warnings = []
    posting = extract_posting(url, offer_text=offer_text).page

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
