"""Offline, script-free shortlist. Escape every provider- or model-supplied value."""

from datetime import date
from html import escape

from ..data import atomic_write
from .engine import shortlist
from .matching import evidence_index

STYLE = """
* {box-sizing:border-box}
body {font:16px/1.5 system-ui,sans-serif;background:#f6f7f4;color:#172e31;margin:0}
main {max-width:1080px;padding:48px 5%;margin:auto}
header {display:flex;justify-content:space-between;border-bottom:1px solid #b5c5c6;padding-bottom:14px}
header strong, .rank, a {color:#11665f}
h1 {font:normal clamp(32px,5vw,52px) Georgia,serif;margin:32px 0 0}
h2 {font-size:19px;margin:0;line-height:1.3}
p {margin:6px 0;color:#465b60}
ol {padding:0;list-style:none;margin:32px 0;background:white;border:1px solid #d5dfde;border-radius:12px}
li {display:grid;grid-template-columns:52px 1fr 118px;gap:12px;padding:24px;border-bottom:1px solid #d5dfde}
li:last-child {border:0}
li>div {min-width:0;overflow-wrap:anywhere}
.rank,code {font:14px/1.6 ui-monospace,monospace}
aside {text-align:right;font-size:14px}
aside b {display:block;font:normal 30px Georgia,serif}
small,summary {font-size:14px}
summary {cursor:pointer;color:#11665f;margin-top:12px}
details {font-size:14px}
.warn {color:#804513}
.ranking {display:none}
.ranking:target, .ranking.default {display:block}
.ranking:target ~ .ranking.default {display:none}
nav {margin:16px 0}
nav a {display:inline-block;padding:4px 12px;border:1px solid #11665f;border-radius:4px}
nav a[aria-current] {background:#11665f;color:white}
@media (max-width:680px) {li {padding:16px;grid-template-columns:1fr 88px}.rank {display:none}}
"""


def hour_range(low, high):
    if high is None:
        return f"at least {low:g}"
    if low is None or low == 0:
        return f"up to {high:g}"
    return f"{low:g}" if low == high else f"{low:g}–{high:g}"


def export_shortlist(
    root,
    ledger,
    profile,
    candidate,
    primary,
    *,
    total,
    run_id=None,
    include_all=False,
    limit=None,
    day=None,
):
    """Rank the same population with the other algorithm before applying its display limit."""
    alternate = profile.model_copy(deep=True)
    alternate.matching.mode = "legacy" if profile.matching.mode == "enhanced" else "enhanced"
    evidence = evidence_index(alternate, candidate, root=root)
    other = shortlist(ledger, alternate, evidence, run_id=run_id, include_all=include_all)
    return write_shortlist(root, profile, primary, total, day=day, alternate=(other[:limit], len(other)))


def write_shortlist(root, profile, results, total=None, *, day=None, alternate=None):
    total = len(results) if total is None else total
    folder = root / "output" / "discovery"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    day = day or date.today().isoformat()
    path = folder / f"{profile.name}-{day}.html"
    content = [
        f"""<!doctype html><html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
    <meta name="referrer" content="no-referrer">
    <title>MyApply · Job shortlist</title><style>{STYLE}</style><main>
    <header><strong>MyApply</strong><span>{escape(profile.name)} &nbsp; / &nbsp; {day}</span></header>
    <h1>Job shortlist</h1>
    <p><small>Coverage is the share of the scoring budget with evidence. Check the review flags before acting.</small></p>
    <p><small>Availability reflects the last check. Verify the employer posting before drafting.</small></p>"""
    ]
    default = "enhanced" if profile.matching.mode == "enhanced" else "legacy"
    other = "legacy" if default == "enhanced" else "enhanced"
    views = {other: alternate} if alternate is not None else {}
    views[default] = (results, total)
    for mode, (rows, count) in views.items():
        css = "ranking default" if mode == default else "ranking"
        content.append(f'<section class="{css}" id="{mode}">')
        if alternate is not None:
            content.append('<nav aria-label="Scoring algorithm">Scoring algorithm: ')
            for name in ("legacy", "enhanced"):
                current = ' aria-current="true"' if name == mode else ""
                content.append(f'<a href="#{name}"{current}>{name.title()}</a>')
            content.append("</nav>")
        content.append(
            f"<p>{len(rows)} of {count} shown · Signed fit points (−100 to +100) · "
            "Unknowns contribute zero.</p><ol>"
        )
        content.extend(listings(profile, rows))
        content.append("</ol></section>")
    content.append(
        "<small>Sources are linked on each listing. "
        'Job board data from <a href="https://www.arbeitnow.com">Arbeitnow</a> where indicated.'
        "</small></main></html>"
    )
    html = "\n".join(content)
    atomic_write(path, html)
    latest = folder / f"{profile.name}-latest.html"
    atomic_write(latest, html)
    return {"file": str(path), "latest": str(latest), "shown": len(results), "total": total}


def listings(profile, results):
    for i, item in enumerate(results, 1):
        links = " &nbsp; ".join(
            f'<a rel="noreferrer" href="{escape(s["url"])}">{escape(s["provider"])}</a>'
            for s in item["sources"]
        )
        reasons = ", ".join(item["reasons"] + item["review"]).replace("_", " ")
        dimensions = " · ".join(
            f"{key} {format(value, '+g') if value is not None else '0 (unknown)'}"
            for key, value in item["dimensions"].items()
        )
        interests = ", ".join(item["interests"])
        support = item["support"]
        details = [
            (support["employment"] or "employment unknown").replace("_", " "),
            "location: " + support["location_fit"].replace("_", " "),
        ]
        if interests:
            details.append("work: " + interests)
        if support["study_field"]:
            details.append("degree subject: " + support["study_field"])
        if support["matched_skills"]:
            details.append("skills: " + ", ".join(support["matched_skills"]))
        if support["transferable"]:
            details.append("transferable: " + ", ".join(support["transferable"]))
        if support["missing_required"]:
            details.append("unconfirmed requirements: " + ", ".join(support["missing_required"]))
        if support["unconfirmed_skills"]:
            details.append("skills to check: " + ", ".join(support["unconfirmed_skills"]))
        if support["development"]:
            details.append("development: " + ", ".join(support["development"]))
        if support["hours"]:
            details.append(", ".join(hour_range(a, b) for a, b in support["hours"]) + " h/week")
        if support["start"] or profile.preferences.start:
            details.append("start: " + (support["start"] or "unknown"))
        score = format(item["score"], "+g")
        if info := item.get("enrichment"):
            details.append(
                f"Employer description ({info['mode']}): {info['before']} → {info['after']} "
                f"via {info['method']}; enriched score {info['enriched_score']:g}."
            )
        comparison = item.get("comparison")
        if comparison:
            parts = [
                f"Ranking: {comparison['mode']}. Legacy {comparison['legacy']['score']:g}; "
                f"enhanced {comparison['enhanced']['score']:g} ({comparison['delta']:+g}); "
                f"enhanced coverage {comparison['enhanced']['coverage']:g}%."
            ]
            for name in ("activity_fit", "development_fit"):
                signals = comparison[name]["signals"]
                if signals:
                    signal = max(signals, key=lambda x: x["strength"])
                    parts.append(f"{name.replace('_', ' ')}: {signal['direction']} · {signal['excerpt']}")
            if comparison["missing_mandatory"]:
                parts.append("Required competency to verify: " + ", ".join(comparison["missing_mandatory"]))
            supported = next((m for m in comparison["competencies"] if m["supported"]), None)
            if supported:
                parts.append(
                    f"{supported['competency']}: {supported['match_type'].lower()} "
                    f"({supported['strongest_ref']}); ad: {supported['excerpt']}"
                )
            details.extend(parts)
        byline = " · ".join(filter(None, (item["company"], item["location"])))
        yield f"""<li><span class="rank">{i:02}</span><div>
            <h2>{escape(item["title"])}</h2><p>{escape(byline)}</p>
            <small>{links}</small><p class="warn">{escape(reasons)}</p>
            <p>{escape(" · ".join(details))}</p>
            <details><summary>Points and review ID</summary><p>{escape(dimensions)}</p>
            <code>{escape(item["id"])}</code></details></div>
            <aside><b>{score}</b>{escape(item["recommendation"].replace("_", " "))}
            <p>{item["coverage"]:g}% coverage</p>{escape(item["eligibility"])}
            <p>{escape(item["status"].replace("_", " "))}</p></aside>
            </li>"""
