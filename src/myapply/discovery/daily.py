"""Loopback entry point for the n8n morning shortlist timer."""

import fcntl
import json
import os
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import Field

from ..automation.service import LocalAccess
from ..data import Profile, Record, WebURL, load_yaml
from .engine import run, shortlist
from .matching import evidence_index
from .profile import load_search
from .report import export_shortlist
from .store import Ledger


class DailySettings(Record):
    search: Path
    candidate: Path
    timezone: str
    start_hour: int = Field(ge=0, le=23)
    connectivity_url: WebURL


def online(url):
    try:
        with httpx.Client(timeout=5, trust_env=False) as client:
            return client.get(url).status_code == 204
    except httpx.RequestError:
        return False


def update(root, day, ledger, settings):
    profile = load_search(root / settings.search)
    previous = ledger.db.execute(
        """
        SELECT report FROM runs WHERE profile=? AND json_extract(report,'$.scheduled_day')=?
        AND json_extract(report,'$.status') IN ('success','limited','partial')
        ORDER BY rowid DESC LIMIT 1
    """,
        (profile.name, day),
    ).fetchone()
    report = json.loads(previous[0]) if previous else None
    folder = root / "output/discovery"
    if (
        report
        and report.get("exported")
        and all((folder / f"{profile.name}-{suffix}.html").is_file() for suffix in (day, "latest"))
    ):
        return {"status": "already_exported", "run_id": report["id"]}

    candidate = load_yaml(root / settings.candidate, Profile)
    evidence = evidence_index(profile, candidate, root=root)
    if report is None:
        if not online(settings.connectivity_url):
            # Keep the existing n8n response value for compatibility.
            return {"status": "waiting_for_google"}
        report = run(ledger, profile, evidence, refresh=True, scheduled_day=day)
        if report["status"] not in {"success", "limited", "partial"}:
            raise HTTPException(503, f"Discovery {report['status']}; retry on the next tick.")

    # A committed search survives interruption between retrieval and HTML export.
    results = shortlist(ledger, profile, evidence, run_id=report["id"])
    snapshot = export_shortlist(
        root, ledger, profile, candidate, results, total=len(results), run_id=report["id"], day=day
    )
    with ledger.db:
        ledger.db.execute(
            "UPDATE runs SET report=json_set(report,'$.exported',1) WHERE id=?", (report["id"],)
        )
    return {"status": report["status"], "run_id": report["id"], **snapshot}


def main():
    root = Path.cwd()
    directory = root / ".private/discovery"
    settings = load_yaml(directory / "daily.yaml", DailySettings)
    timezone = ZoneInfo(settings.timezone)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    token = os.environ["MYAPPLY_TOKEN"]
    if not token.strip():
        raise ValueError("MYAPPLY_TOKEN is empty")
    app.add_middleware(LocalAccess, token=token)

    @app.post("/shortlist/daily")
    def daily():
        now = datetime.now(timezone)
        if now.hour < settings.start_hour:
            return {"status": "not_due"}
        with (directory / "run.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"status": "discovery_busy"}
            ledger = Ledger(directory / "ledger.sqlite3")
            with closing(ledger.db):
                return update(root, now.date().isoformat(), ledger, settings)

    uvicorn.run(app, host="127.0.0.1", port=18766, access_log=False)


if __name__ == "__main__":
    main()
