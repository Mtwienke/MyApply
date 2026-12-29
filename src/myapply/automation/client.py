import argparse
import json
import sys
from pathlib import Path

import httpx

from .config import Settings


def main():
    parser = argparse.ArgumentParser(description="Review and approve jobs in the local MyApply service.")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list")
    listing.add_argument("--limit", type=int, default=50)
    listing.add_argument("--offset", type=int, default=0)
    commands.add_parser("metrics")
    discovery = commands.add_parser("discover", help="register one job without Sheets")
    discovery.add_argument("url")
    discovery.add_argument("--company")
    discovery.add_argument("--position")
    for name in ("status", "result", "approve"):
        command = commands.add_parser(name)
        command.add_argument("job_id")
        if name == "approve":
            command.add_argument("--offer-file", type=Path, help="UTF-8 text of the posting")
            command.add_argument("--language", choices=("de", "en"))
            command.add_argument(
                "--retry", action="store_true", help="start a new revision of a finished job"
            )
    args = parser.parse_args()
    try:
        settings = Settings.from_env()
        with httpx.Client(
            base_url=f"http://127.0.0.1:{settings.port}",
            headers={"Authorization": f"Bearer {settings.token}"},
            trust_env=False,
        ) as client:
            if args.command == "list":
                response = client.get("/jobs", params={"limit": args.limit, "offset": args.offset})
            elif args.command == "metrics":
                response = client.get("/metrics")
            elif args.command == "discover":
                response = client.post(
                    "/jobs", json={"url": args.url, "company": args.company, "position": args.position}
                )
            else:
                if len(args.job_id) != 24 or any(char not in "0123456789abcdef" for char in args.job_id):
                    raise ValueError("Use the job ID shown by `myapply-queue list`.")
                path = f"/jobs/{args.job_id}"
                if args.command == "approve":
                    approval = {"language": args.language}
                    if args.offer_file:
                        approval["description"] = args.offer_file.read_text(encoding="utf-8")
                    if args.retry:
                        current = client.get(path)
                        current.raise_for_status()
                        approval["retry_revision"] = current.json()["revision"]
                    response = client.post(f"{path}/approve", json=approval)
                else:
                    response = client.get(f"{path}/result" if args.command == "result" else path)
            response.raise_for_status()
            print(json.dumps(response.json(), ensure_ascii=False, indent=2))
    except httpx.HTTPStatusError as exc:
        try:
            detail = exc.response.json()
        except ValueError:
            detail = {"detail": "The local service did not return JSON."}
        print(
            f"MyApply: HTTP {exc.response.status_code} {json.dumps(detail, ensure_ascii=False)}",
            file=sys.stderr,
        )
        return 1
    except httpx.RequestError:
        print(
            "MyApply: Could not reach the local service. Check that it is running and uses the same port.",
            file=sys.stderr,
        )
        return 1
    except (ValueError, OSError) as exc:
        print(f"MyApply: {exc}", file=sys.stderr)
        return 1
    return 0
