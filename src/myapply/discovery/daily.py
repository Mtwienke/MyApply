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

from ..automation.service import LocalAccess
from ..data import Profile, load_yaml
from .engine import run, shortlist
from .matching import evidence_index
from .profile import Search
from .report import write_shortlist
from .store import Ledger


def google_online():
    try:
        with httpx.Client(timeout=5, trust_env=False) as client:
            return client.get("https://www.google.com/generate_204").status_code == 204
    except httpx.RequestError:
        return False


def update(root, day, ledger):
    profile = load_yaml(root / ".private/discovery/paderborn.yaml", Search)
    previous = ledger.db.execute("""
        SELECT report FROM runs WHERE profile=? AND json_extract(report,'$.scheduled_day')=?
        AND json_extract(report,'$.status') IN ('success','limited','partial')
        ORDER BY rowid DESC LIMIT 1
    """, (profile.name, day)).fetchone()
    report = json.loads(previous[0]) if previous else None
    if report and report.get("exported") and (root / "output/discovery" / f"{profile.name}-{day}.html").is_file():
        return {"status": "already_exported", "run_id": report["id"]}

    evidence = evidence_index(profile, load_yaml(root / ".private/profile.yaml", Profile), root=root)
    if report is None:
        if not google_online():
            return {"status": "waiting_for_google"}
        report = run(ledger, profile, evidence, refresh=True, scheduled_day=day)
        if report["status"] not in {"success", "limited", "partial"}:
            raise HTTPException(503, f"Discovery {report['status']}; retry on the next tick.")

    # A committed search survives interruption between retrieval and HTML export.
    results = shortlist(ledger, profile, evidence, run_id=report["id"])
    snapshot = write_shortlist(root, profile, results, day=day)
    with ledger.db:
        ledger.db.execute("UPDATE runs SET report=json_set(report,'$.exported',1) WHERE id=?", (report["id"],))
    return {"status": report["status"], "run_id": report["id"], **snapshot}


def main():
    root = Path.cwd()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    token = os.environ["MYAPPLY_TOKEN"]
    if not token.strip():
        raise ValueError("MYAPPLY_TOKEN is empty")
    app.add_middleware(LocalAccess, token=token)

    @app.post("/shortlist/daily")
    def daily():
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        if now.hour < 8:
            return {"status": "not_due"}
        directory = root / ".private/discovery"
        with (directory / "run.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"status": "discovery_busy"}
            ledger = Ledger(directory / "ledger.sqlite3")
            with closing(ledger.db):
                return update(root, now.date().isoformat(), ledger)

    uvicorn.run(app, host="127.0.0.1", port=18766, access_log=False)


if __name__ == "__main__":
    main()
