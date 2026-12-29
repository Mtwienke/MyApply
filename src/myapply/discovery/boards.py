"""Adapted from Stellenpilot sources/*.py. See THIRD_PARTY_NOTICES.md."""

import re
from urllib.parse import parse_qs, urlsplit

from .providers import Provider, posting


def words(value):
    return " ".join(value) if isinstance(value, list) else value or ""


def arbeitnow(get, batch, query, cursor, secrets):
    page = cursor or 1
    data = get("https://www.arbeitnow.com/api/job-board-api", params={"page": page})
    batch.parse(
        data["data"],
        lambda j: posting(
            j["slug"],
            j["title"],
            j["company_name"],
            j["url"],
            j.get("description"),
            j.get("created_at"),
            location=j.get("location") or "",
            mode="remote" if j.get("remote") else "",
            employment=words(j.get("job_types")),
        ),
    )
    return page + 1 if data["links"]["next"] else None


def workingstudentjobs_queries(get, query):
    if "cities" not in query:
        return [query]
    # Unknown slugs cause the entire request to fail. Resolve the names against
    # the current directory, including towns that only occasionally have jobs.
    cities = get("https://www.workingstudentjobs.de/api/v1/cities", params={"ref": "myapply"})["data"]
    if not isinstance(cities, list):
        raise ValueError

    def slug(name):
        name = name.casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
        return re.sub("[^a-z0-9]+", "-", name).strip("-")

    aliases = {
        "muenchen": "munich",
        "koeln": "cologne",
        "nuernberg": "nuremberg",
        "hannover": "hanover",
        "frankfurt-am-main": "frankfurt",
    }
    active = {slug(key): row["slug"] for row in cities for key in (row["name"], row["slug"])}
    params = dict(query)
    names = [slug(city) for city in params.pop("cities")]
    matches = [active.get(name) or active.get(aliases.get(name)) for name in names]
    slugs = list(dict.fromkeys(filter(None, matches)))
    return [dict(params, city=",".join(slugs[i : i + 20])) for i in range(0, len(slugs), 20)]


def weekly_hours(bounds):
    low, high = bounds.get("min"), bounds.get("max")
    if low is None:
        return "" if high is None else f"<={high:g}"
    if high is None:
        return f"{low:g}+"
    return f"{low:g}" if low == high else f"{low:g}-{high:g}"


def workingstudentjobs(get, batch, query, cursor, secrets):
    params = {"ref": "myapply", "limit": 300, **query}
    if cursor:
        params["cursor"] = cursor
    data = get("https://www.workingstudentjobs.de/api/v1/jobs", params=params)

    def convert(j):
        loc = j.get("location") or {}
        country = loc.get("country_code") or ""
        mode = j.get("working_mode") or ""
        details = j.get("details") or {}
        start = details.get("start") or {}
        # A degree option is not a job responsibility. Keep it and benefits
        # separate from the field, specialization and advertised skills.
        info = [
            j.get("field"),
            (j.get("sub_field") or "").replace("-", " "),
            words(j.get("skills")),
            *(f"{k}: {v}" for k, v in (j.get("languages") or {}).items() if v and v != "not_required"),
        ]
        return posting(
            j["id"],
            j["title"],
            (j.get("company") or {}).get("name"),
            j["url"],
            "\n".join(filter(None, info)),
            j.get("posted_at") or j.get("first_seen_at"),
            first_seen_at=j.get("first_seen_at") or "",
            location=loc.get("city") or "",
            latitude=loc.get("latitude"),
            longitude=loc.get("longitude"),
            country_code=country,
            countries=[country] if country and mode == "remote" else [],
            mode=mode,
            employment=words(j.get("types")),
            hours=weekly_hours(details.get("hours_per_week") or {}),
            start=start.get("date") or ("asap" if start.get("asap") else ""),
            study_fields=details.get("study_fields") or [],
            study_fields_or_comparable=details.get("study_fields_or_comparable"),
            study_levels=details.get("study_levels") or [],
            min_semester=details.get("min_semester"),
            enrolment=details.get("enrolment") or "",
            remote_days_max=details.get("remote_days_max"),
            benefits=details.get("benefits") or [],
            apply_url=j.get("apply_url"),
            deadline=j.get("expires_at") or "",
        )

    batch.parse(data["data"], convert)
    link = data["links"]["next"]
    if link:
        return parse_qs(urlsplit(link).query)["cursor"][0]


def jobicy(get, batch, query, cursor, secrets):
    params = {"count": 100, **query}
    if cursor:
        params["cursor"] = cursor
    data = get("https://jobicy.com/api/jobs", params=params)
    batch.parse(
        data["jobs"],
        lambda j: posting(
            j["id"],
            j["jobTitle"],
            j["companyName"],
            j["url"],
            j.get("jobDescription") or j.get("jobExcerpt"),
            j.get("pubDate"),
            location=j.get("jobGeo") or "",
            mode="remote",
            employment=words(j.get("jobType")),
            seniority=words(j.get("jobLevel")),
            deadline=j.get("expiryDate") or "",
        ),
    )
    if str(data.get("hasMore")).lower() == "true" and not data.get("nextCursor"):
        raise ValueError
    return data.get("nextCursor") or None


def remotive(get, batch, query, cursor, secrets):
    data = get("https://remotive.com/api/remote-jobs")
    batch.parse(
        data["jobs"],
        lambda j: posting(
            j["id"],
            j["title"],
            j["company_name"],
            j["url"],
            j.get("description"),
            j.get("publication_date"),
            location=j.get("candidate_required_location") or "",
            mode="remote",
            employment=j.get("job_type") or "",
        ),
    )


def adzuna(get, batch, query, cursor, secrets):
    country = query.pop("country")
    page = cursor or 1
    params = dict(
        query,
        app_id=secrets["ADZUNA_APP_ID"],
        app_key=secrets["ADZUNA_APP_KEY"],
        results_per_page=50,
        sort_by="date",
    )
    data = get(f"https://api.adzuna.com/v1/api/jobs/{country}/search/{page}", params=params)
    batch.parse(
        data["results"],
        lambda j: posting(
            j["id"],
            j["title"],
            (j.get("company") or {}).get("display_name"),
            j["redirect_url"],
            j.get("description"),
            j.get("created"),
            location=(j.get("location") or {}).get("display_name") or "",
            employment=j.get("contract_time") or "",
            latitude=j.get("latitude"),
            longitude=j.get("longitude"),
        ),
    )
    return page + 1 if len(data["results"]) == 50 else None


def theirstack(get, batch, query, cursor, secrets):
    data = get(
        "https://api.theirstack.com/v1/jobs/search",
        body=query,
        headers={"Authorization": "Bearer " + secrets["THEIRSTACK_API_KEY"]},
    )
    batch.parse(
        data["data"],
        lambda j: posting(
            j["id"],
            j["job_title"],
            (j.get("company_object") or {}).get("name") or j.get("company"),
            j.get("url") or j["final_url"],
            j.get("description"),
            j.get("date_posted"),
            location=j.get("short_location") or j.get("location") or "",
            mode="remote" if j.get("remote") else "",
            apply_url=j.get("final_url"),
            employment=words(j.get("employment_statuses")),
            corporate_url=(j.get("company_object") or {}).get("url"),
        ),
    )


def arbeitsagentur(get, batch, query, cursor, secrets):
    page = cursor or 1
    data = get(
        "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs",
        params=dict(query, size=50, page=page, angebotsart=1),
        headers={"X-API-Key": secrets["BA_API_KEY"]},
    )

    def convert(j):
        ref = j["referenznummer"]
        loc = ((j.get("stellenlokationen") or [{}])[0].get("adresse") or {}).get("ort")
        return posting(
            ref,
            j.get("stellenangebotsTitel") or j["titel"],
            j.get("firma") or j.get("arbeitgeber"),
            f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{ref}",
            j.get("stellenangebotsBeschreibung"),
            j.get("datumErsteVeroeffentlichung"),
            location=loc or "",
            mode="remote" if (j.get("homeofficeprozent") or 0) == 100 else "",
        )

    batch.parse(data["ergebnisliste"], convert)
    return page + 1 if len(data["ergebnisliste"]) == 50 else None


BOARDS = {
    "arbeitnow": Provider(arbeitnow, "page", "Germany feed", "page"),
    "workingstudentjobs": Provider(
        workingstudentjobs,
        "city, remote, since, type, limit",
        "Germany, city",
        "cursor",
        "working_student, internship",
        quota="60/min",
        expand=workingstudentjobs_queries,
    ),
    "jobicy": Provider(
        jobicy,
        "geo, tag, count",
        "remote regions",
        "cursor",
        quota="30/s, hourly runs here",
        minimum_minutes=60,
    ),
    "remotive": Provider(
        remotive,
        "whole feed",
        "remote",
        "single",
        quota="max 4/day recommended",
        minimum_minutes=360,
        retry_transient=False,
    ),
    "adzuna": Provider(
        adzuna,
        "what, what_and, where, distance, max_days_old",
        "country, radius",
        "page",
        "full_time, part_time",
        ("ADZUNA_APP_ID", "ADZUNA_APP_KEY"),
        "account limits",
        delay=2.1,
    ),
    "theirstack": Provider(
        theirstack,
        "description, age, workplace, limit",
        "country codes",
        "first page per query",
        credentials=("THEIRSTACK_API_KEY",),
        quota="1 credit per job",
        credit_based=True,
    ),
    "arbeitsagentur": Provider(
        arbeitsagentur,
        "was, wo, umkreis, arbeitszeit, veroeffentlichtseit",
        "Germany, radius",
        "page",
        credentials=("BA_API_KEY",),
        quota="unofficial interface, confirm access before use",
    ),
}
