"""Adapted from Stellenpilot sources/*.py. See THIRD_PARTY_NOTICES.md."""
from urllib.parse import parse_qs, urlsplit

from .providers import Provider, posting


def words(value):
    return " ".join(value) if isinstance(value, list) else value or ""


def arbeitnow(get, batch, query, cursor, secrets):
    page = cursor or 1
    data = get("https://www.arbeitnow.com/api/job-board-api", params={"page": page})
    batch.parse(data["data"], lambda j: posting(
        j["slug"], j["title"], j["company_name"], j["url"], j.get("description"), j.get("created_at"),
        location=j.get("location") or "", mode="remote" if j.get("remote") else "",
        employment=words(j.get("job_types"))))
    return page + 1 if data["links"]["next"] else None


def workingstudentjobs(get, batch, query, cursor, secrets):
    params = {"ref": "myapply", "limit": 300, **query}
    if cursor:
        params["cursor"] = cursor
    data = get("https://www.workingstudentjobs.de/api/v1/jobs", params=params)

    def convert(j):
        info = [words(j.get("skills")), j.get("field"), j.get("sub_field"),
                *(f"{k}: {v}" for k, v in (j.get("languages") or {}).items() if v)]
        return posting(j["id"], j["title"], j["company"]["name"], j["url"], ". ".join(filter(None, info)),
                       j.get("posted_at"), location=(j.get("location") or {}).get("city") or "",
                       mode=j.get("working_mode") or "", employment=words(j.get("types")),
                       apply_url=j.get("apply_url"), deadline=j.get("expires_at") or "")

    batch.parse(data["data"], convert)
    link = data["links"]["next"]
    if link:
        return parse_qs(urlsplit(link).query)["cursor"][0]


def jobicy(get, batch, query, cursor, secrets):
    params = {"count": 100, **query}
    if cursor:
        params["cursor"] = cursor
    data = get("https://jobicy.com/api/jobs", params=params)
    batch.parse(data["jobs"], lambda j: posting(
        j["id"], j["jobTitle"], j["companyName"], j["url"], j.get("jobDescription") or j.get("jobExcerpt"),
        j.get("pubDate"), location=j.get("jobGeo") or "", mode="remote", employment=words(j.get("jobType")),
        seniority=words(j.get("jobLevel")), deadline=j.get("expiryDate") or ""))
    if str(data.get("hasMore")).lower() == "true" and not data.get("nextCursor"):
        raise ValueError
    return data.get("nextCursor") or None


def remotive(get, batch, query, cursor, secrets):
    data = get("https://remotive.com/api/remote-jobs")
    batch.parse(data["jobs"], lambda j: posting(
        j["id"], j["title"], j["company_name"], j["url"], j.get("description"), j.get("publication_date"),
        location=j.get("candidate_required_location") or "", mode="remote", employment=j.get("job_type") or ""))


def adzuna(get, batch, query, cursor, secrets):
    country = query.pop("country")
    page = cursor or 1
    params = dict(query, app_id=secrets["ADZUNA_APP_ID"], app_key=secrets["ADZUNA_APP_KEY"],
                  results_per_page=50, sort_by="date")
    data = get(f"https://api.adzuna.com/v1/api/jobs/{country}/search/{page}", params=params)
    batch.parse(data["results"], lambda j: posting(
        j["id"], j["title"], (j.get("company") or {}).get("display_name"), j["redirect_url"],
        j.get("description"), j.get("created"), location=(j.get("location") or {}).get("display_name") or "",
        employment=j.get("contract_time") or "", latitude=j.get("latitude"), longitude=j.get("longitude")))
    return page + 1 if len(data["results"]) == 50 else None


def theirstack(get, batch, query, cursor, secrets):
    data = get("https://api.theirstack.com/v1/jobs/search", body=query,
               headers={"Authorization": "Bearer " + secrets["THEIRSTACK_API_KEY"]})
    batch.parse(data["data"], lambda j: posting(
        j["id"], j["job_title"], (j.get("company_object") or {}).get("name") or j.get("company"),
        j.get("url") or j["final_url"], j.get("description"), j.get("date_posted"),
        location=j.get("short_location") or j.get("location") or "",
        mode="remote" if j.get("remote") else "", apply_url=j.get("final_url"),
        employment=words(j.get("employment_statuses"))))


def arbeitsagentur(get, batch, query, cursor, secrets):
    page = cursor or 1
    data = get("https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs",
               params=dict(query, size=50, page=page, angebotsart=1),
               headers={"X-API-Key": secrets["BA_API_KEY"]})

    def convert(j):
        ref = j["referenznummer"]
        loc = ((j.get("stellenlokationen") or [{}])[0].get("adresse") or {}).get("ort")
        return posting(ref, j.get("stellenangebotsTitel") or j["titel"], j.get("firma") or j.get("arbeitgeber"),
                       f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{ref}",
                       j.get("stellenangebotsBeschreibung"), j.get("datumErsteVeroeffentlichung"),
                       location=loc or "", mode="remote" if (j.get("homeofficeprozent") or 0) == 100 else "")

    batch.parse(data["ergebnisliste"], convert)
    return page + 1 if len(data["ergebnisliste"]) == 50 else None


BOARDS = {
    "arbeitnow": Provider(arbeitnow, "page", "Germany feed", "page"),
    "workingstudentjobs": Provider(workingstudentjobs, "city, since, type, limit", "Germany, city",
                                   "cursor", "working_student, internship", quota="60/min"),
    "jobicy": Provider(jobicy, "geo, tag, count", "remote regions", "cursor",
                       quota="30/s, hourly runs here", minimum_minutes=60),
    "remotive": Provider(remotive, "whole feed", "remote", "single",
                         quota="max 4/day recommended", minimum_minutes=360, retry_transient=False),
    "adzuna": Provider(adzuna, "what, what_and, where, distance, max_days_old", "country, radius",
                       "page", "full_time, part_time", ("ADZUNA_APP_ID", "ADZUNA_APP_KEY"),
                       "account limits", delay=2.1),
    "theirstack": Provider(theirstack, "description, age, workplace, limit", "country codes",
                           "first page per query", credentials=("THEIRSTACK_API_KEY",),
                           quota="1 credit per job", credit_based=True),
    "arbeitsagentur": Provider(arbeitsagentur, "was, wo, umkreis, arbeitszeit, veroeffentlichtseit",
                               "Germany, radius", "page", credentials=("BA_API_KEY",),
                               quota="unofficial interface, confirm access before use"),
}
