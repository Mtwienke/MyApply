"""Offline, script-free shortlist. Escape every provider- or model-supplied value."""
from datetime import date
from html import escape

from ..data import atomic_write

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
@media (max-width:680px) {li {padding:16px;grid-template-columns:1fr 88px}.rank {display:none}}
"""


def write_shortlist(root, profile, results):
    folder = root / "output" / "discovery"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    day = date.today().isoformat()
    path = folder / f"{profile.name}-{day}.html"
    content = [f"""<!doctype html><html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
    <meta name="referrer" content="no-referrer">
    <title>MyApply · Job shortlist</title><style>{STYLE}</style><main>
    <header><strong>MyApply</strong><span>{escape(profile.name)} &nbsp; / &nbsp; {day}</span></header>
    <h1>Job shortlist</h1>
    <p>{len(results)} shown · Review employment constraints before comparing scores.</p>
    <p><small>Availability reflects the last check. Verify the employer posting before drafting.</small></p><ol>"""]
    for i, item in enumerate(results, 1):
        links = " &nbsp; ".join(
            f'<a rel="noreferrer" href="{escape(s["url"])}">{escape(s["provider"])}</a>'
            for s in item["sources"])
        reasons = ", ".join(item["reasons"] + item["review"]).replace("_", " ")
        dimensions = " · ".join(f"{key} {value if value is not None else 'unknown'}"
                                for key, value in item["dimensions"].items())
        interests = ", ".join(item["interests"])
        score = item["score"] if item["score"] is not None else "—"
        content.append(f"""<li><span class="rank">{i:02}</span><div>
            <h2>{escape(item['title'])}</h2><p>{escape(item['company'])} · {escape(item['location'])}</p>
            <small>{links}</small><p class="warn">{escape(reasons)}</p>
            <details><summary>Score and review ID</summary><p>{escape(dimensions)}</p>
            <p>{escape(interests)}</p><code>{escape(item['id'])}</code></details></div>
            <aside><b>{score}</b>{escape(item['eligibility'])}<p>{escape(item['status'].replace('_',' '))}</p></aside>
            </li>""")
    content.append('</ol><small>Sources are linked on each listing. '
                   'Job board data from <a href="https://www.arbeitnow.com">Arbeitnow</a> where indicated.'
                   '</small></main></html>')
    atomic_write(path, "\n".join(content))
    return {"file": str(path), "shown": len(results)}
