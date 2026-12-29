"""Public vacancy feeds adapted from Stellenpilot sources/watchlist.py."""

import html
import re
import xml.etree.ElementTree as ET
from importlib.resources import files
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from .. import access, sources
from .providers import Failure, Provider, posting

TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*")
HOSTS = {
    r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io": "greenhouse",
    r"jobs(?:\.eu)?\.lever\.co": "lever",
    r"jobs\.ashbyhq\.com": "ashby",
    r"(?:jobs|careers)\.smartrecruiters\.com": "smartrecruiters",
    r"apply\.workable\.com": "workable",
}


def recognize(url):
    if not access.permitted(url):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return None
    if parts.scheme not in {"https", "http"} or parts.username is not None:
        return None
    if m := re.fullmatch(r"([\w-]+)\.jobs\.personio\.(?:de|com)", host, re.ASCII):
        return "personio:" + m[1]
    if m := re.fullmatch(r"(?!www\.|apply\.)([\w-]+)\.workable\.com", host, re.ASCII):
        return "workable:" + m[1]
    for pattern, system in HOSTS.items():
        if re.fullmatch(pattern, host):
            token = parts.path.strip("/").split("/")[0]
            if system == "greenhouse" and token == "embed":
                token = parse_qs(parts.query).get("for", [""])[0]
            if TOKEN.fullmatch(token) and token not in {"j", "api"}:
                return f"{system}:{token}"


def scan(url, *, doh=False):
    """Fetch one public page via MyApply's pinned downloader. Do not follow embedded links."""
    access.check(url)
    final, content, _ = sources._download(url, doh=doh)
    soup = BeautifulSoup(content, "html.parser")
    links = [final]
    for node in soup.select("a[href],iframe[src]"):
        try:
            links.append(urljoin(final, node.get("href") or node.get("src")))
        except ValueError:
            continue
    return sorted({key for link in links if (key := recognize(link))})[:25]


def identity(url):
    key = recognize(url)
    if not key:
        return None
    parts = urlsplit(url).path.strip("/").split("/")
    if len(parts) < 2:
        return None
    if key.startswith(("personio:", "greenhouse:", "workable:")):
        if parts[-2] not in {"jobs", "job", "j"}:
            return None
        return key + "/" + parts[-1]
    return key + "/" + parts[1]


def entry(value):
    key = recognize(value) or value
    name, _, token = key.partition(":")
    if name not in FEEDS or not TOKEN.fullmatch(token):
        raise ValueError("Use a supported careers URL or system:tenant.")
    return name, token


def starter():
    path = files("myapply.discovery.stellenpilot").joinpath("watchlist_germany.txt")
    for line in path.read_text(encoding="utf-8").splitlines():
        key = line.partition("#")[0].strip()
        if key:
            yield key


def feed_job(jid, title, company, url, *args, **kwargs):
    return posting(jid, title, company, url, *args, employer_url=url, **kwargs)


def greenhouse(get, batch, q, cursor, secrets):
    token = q["tenant"]
    data = get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", params={"content": "true"})
    batch.parse(
        data["jobs"],
        lambda j: feed_job(
            j["id"],
            j["title"],
            j.get("company_name") or token,
            j["absolute_url"],
            html.unescape(j.get("content") or ""),
            j.get("first_published"),
            location=(j.get("location") or {}).get("name") or "",
            reference=str(j.get("requisition_id") or ""),
        ),
    )
    if (data.get("meta") or {}).get("total", 0) > len(data["jobs"]):
        batch.pending += 1


def lever(get, batch, q, cursor, secrets):
    token = q["tenant"]
    try:
        data = get(f"https://api.lever.co/v0/postings/{token}", params={"mode": "json"})
    except Failure as exc:
        if str(exc) != "http_404":
            raise
        data = get(f"https://api.eu.lever.co/v0/postings/{token}", params={"mode": "json"})

    def convert(j):
        cats = j.get("categories") or {}
        lists = "\n".join(f"{x.get('text', '')}\n{x.get('content', '')}" for x in j.get("lists") or [])
        return feed_job(
            j["id"],
            j["text"],
            token,
            j["hostedUrl"],
            (j.get("descriptionPlain") or "") + "\n" + lists,
            (j.get("createdAt") or 0) / 1000 or "",
            location=cats.get("location") or "",
            employment=cats.get("commitment") or "",
            mode=j.get("workplaceType") or "",
            apply_url=j.get("applyUrl"),
            department=cats.get("department") or cats.get("team") or "",
        )

    batch.parse(data, convert)


def ashby(get, batch, q, cursor, secrets):
    token = q["tenant"]
    data = get(f"https://api.ashbyhq.com/posting-api/job-board/{token}")

    def convert(j):
        if j.get("isListed") is False:
            return None
        places = [j.get("location"), *(s.get("location") for s in j.get("secondaryLocations") or [])]
        return feed_job(
            j["id"],
            j["title"],
            token,
            j["jobUrl"],
            j.get("descriptionPlain") or j.get("descriptionHtml"),
            j.get("publishedAt"),
            location=", ".join(filter(None, places)),
            mode="remote" if j.get("isRemote") else j.get("workplaceType") or "",
            employment=j.get("employmentType") or "",
            apply_url=j.get("applyUrl"),
            department=j.get("department") or "",
        )

    batch.parse(data["jobs"], convert)


def personio(get, batch, q, cursor, secrets):
    token = q["tenant"]
    base = f"https://{token}.jobs.personio.de"
    xml = get(base + "/xml", xml=True)
    if "<!ENTITY" in xml or "<!DOCTYPE" in xml:
        raise Failure("unsafe_xml")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        raise Failure("invalid_xml") from None
    if root.tag != "workzag-jobs" or any(p.tag != "position" for p in root):
        raise Failure("unexpected_xml")

    def convert(p):
        jid = p.findtext("id")
        locations = [p.findtext("office"), *(x.text for x in p.findall("additionalOffices/office"))]
        desc = "\n".join(
            f"{d.findtext('name') or ''}\n{d.findtext('value') or ''}"
            for d in p.findall("jobDescriptions/jobDescription")
        )
        return feed_job(
            jid,
            p.findtext("name"),
            p.findtext("subcompany") or token,
            f"{base}/job/{jid}",
            desc,
            p.findtext("createdAt"),
            location=", ".join(filter(None, locations)),
            employment=p.findtext("schedule") or "",
            seniority=p.findtext("seniority") or "",
        )

    batch.parse(list(root), convert)


def smartrecruiters(get, batch, q, cursor, secrets):
    token = q["tenant"]
    data = get(
        f"https://api.smartrecruiters.com/v1/companies/{token}/postings",
        params={"limit": 100, "offset": cursor or 0},
    )

    def convert(j):
        loc = j.get("location") or {}
        return feed_job(
            j["id"],
            j["name"],
            (j.get("company") or {}).get("name") or token,
            f"https://jobs.smartrecruiters.com/{token}/{j['id']}",
            published=j.get("releasedDate"),
            location=loc.get("fullLocation") or loc.get("city") or "",
            mode="remote" if loc.get("remote") else "",
            employment=(j.get("typeOfEmployment") or {}).get("label") or "",
        )

    batch.parse(data["content"], convert)
    offset = (cursor or 0) + len(data["content"])
    if offset < data["totalFound"]:
        if not data["content"]:
            raise ValueError
        return offset


def workable(get, batch, q, cursor, secrets):
    token = q["tenant"]
    data = get(f"https://apply.workable.com/api/v1/widget/accounts/{token}", params={"details": "true"})
    batch.parse(
        data["jobs"],
        lambda j: feed_job(
            j["shortcode"],
            j["title"],
            data.get("name") or token,
            j["url"],
            j.get("description"),
            j.get("published_on") or j.get("created_at"),
            location=", ".join(filter(None, (j.get("city"), j.get("country")))),
            mode="remote" if j.get("telecommuting") else "",
        ),
    )


FEEDS = {
    fn.__name__: Provider(
        fn, "tenant", "whole employer feed", "offset" if fn is smartrecruiters else "single", employer=True
    )
    for fn in (greenhouse, lever, ashby, personio, smartrecruiters, workable)
}
