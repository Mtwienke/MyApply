import fcntl
import hmac
import logging
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from typing import Annotated

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..data import ApplyError, Sources, load
from .config import Settings
from .store import Approval, Conflict, Receipt, Store, Submission, canonical_url, output_dir, view
from .worker import Workers, event, result_manifest

log = logging.getLogger("myapply.service")
MAX_BODY = 110_000


class LocalAccess:
    def __init__(self, app, token):
        self.app = app
        self.authorization = b"Bearer " + token.encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or (scope["path"] == "/health" and scope["method"] == "GET"):
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        if not hmac.compare_digest(headers.get(b"authorization", b""), self.authorization):
            await JSONResponse(
                {"detail": "Bearer credential required."}, 401, headers={"WWW-Authenticate": "Bearer"}
            )(scope, receive, send)
            return
        if scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message["body"])
            if len(body) > MAX_BODY:
                await JSONResponse({"detail": "Request too large."}, 413)(scope, receive, send)
                return
            if not message.get("more_body"):
                break

        async def read_body():
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, read_body, send)


def _legacy_applications(root):
    legacy = {}
    for marker in (root / "output").glob("*/complete"):
        folder = marker.parent
        if not all((folder / name).is_file() for name in ("lebenslauf.pdf", "motivationsschreiben.pdf")):
            continue
        try:
            sources = load(folder / "sources.json", Sources)
            posting = next(source for source in sources.sources if source.kind == "posting")
            legacy[canonical_url(posting.url)] = str(folder.relative_to(root))
        except (ApplyError, OSError, StopIteration, ValueError):
            continue
    return legacy


def _notify(job):
    state = job["automation_status"]
    title = {
        "READY_FOR_REVIEW": "Application ready for review",
        "NEEDS_INPUT": "Application needs input",
        "ERROR": "Application generation failed",
    }[state]
    script = """on run argv
        display notification (item 2 of argv) with title (item 1 of argv)
    end run"""
    try:
        subprocess.run(
            ["/usr/bin/osascript", "-e", script, title, "MyApply job " + job["job_id"]],
            timeout=5,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        event(log, "notification_failed", job_id=job["job_id"], state=state)
        return False


def create_app(settings, *, start_workers=True):
    store = Store(settings)
    legacy = {}

    @asynccontextmanager
    async def lifespan(_app):
        settings.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (settings.state_dir / "service.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError(
                    "The MyApply service or an exiting worker already holds the queue lock."
                ) from None
            store.initialize()
            legacy.update(_legacy_applications(settings.root))
            recovered = store.recover(lambda row: result_manifest(settings.root / output_dir(row)))
            event(log, "queue_opened", recovered=recovered, legacy_jobs=len(legacy), mode=settings.mode)
            workers = Workers(settings, store, lock.fileno())
            if start_workers:
                workers.start()
            try:
                yield
            finally:
                if start_workers:
                    workers.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(LocalAccess, token=settings.token)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request: Request, exc):
        problems = [{"field": ".".join(map(str, err["loc"])), "code": err["type"]} for err in exc.errors()]
        return JSONResponse({"detail": "Invalid request.", "errors": problems}, 422)

    @app.exception_handler(Conflict)
    async def conflict(_request: Request, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    def find(job_id):
        job = store.get(job_id)
        if not job:
            raise HTTPException(404, "Unknown job ID.")
        return job

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/jobs")
    def submit(submission: Submission, response: Response):
        job, created = store.accept(submission, legacy)
        if created:
            response.status_code = 202
            event(log, "job_discovered", job_id=job["id"], state=job["state"])
        return dict(view(job), duplicate=not created)

    @app.get("/jobs")
    def jobs(limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0):
        return {"jobs": [view(job) for job in store.list(limit, offset)]}

    @app.get("/jobs/{job_id}")
    def status(job_id: str):
        return view(find(job_id))

    @app.post("/jobs/{job_id}/approve")
    def approve(job_id: str, approval: Approval):
        job = store.approve(job_id, approval)
        if job is None:
            raise HTTPException(404, "Unknown job ID.")
        return view(job)

    @app.get("/jobs/{job_id}/result")
    def result(job_id: str):
        job = find(job_id)
        if job["state"] != "READY_FOR_REVIEW":
            raise HTTPException(409, f"Application result is unavailable ({job['state']}).")
        manifest = result_manifest(settings.root / output_dir(job))
        if not manifest:
            raise HTTPException(409, "Required outputs are missing or have changed since validation.")
        return {"job_id": job_id, "output_directory": output_dir(job), "validation": manifest}

    @app.post("/tracker/claim")
    def claim_reports():
        return {"reports": store.claim_reports()}

    @app.post("/tracker/ack")
    def ack_report(receipt: Receipt):
        acknowledged, notify = store.acknowledge(receipt)
        notified = _notify(notify) if notify and settings.notify else None
        return {"acknowledged": acknowledged, "notified": notified}

    @app.get("/metrics")
    def metrics():
        return store.metrics()

    return app


def main():
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        print(f"MyApply: {exc}", file=sys.stderr)
        return 1
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    uvicorn.run(
        create_app(settings), host="127.0.0.1", port=settings.port, proxy_headers=False, access_log=False
    )
    return 0
