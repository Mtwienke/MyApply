import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Settings:
    root: Path
    token: str = field(repr=False)
    port: int = 18765
    mode: str = "approval"
    concurrency: int = 1
    daily_limit: int = 1
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo("Europe/Berlin"))
    max_attempts: int = 2
    retry_delay: int = 60
    job_timeout: int = 1800
    codex_timeout: int = 240
    dns: str = "system"
    notify: bool = sys.platform == "darwin"

    @property
    def state_dir(self):
        return self.root / ".private" / "automation"

    @classmethod
    def from_env(cls):
        def integer(name, default, minimum, maximum):
            try:
                value = int(os.environ.get(f"MYAPPLY_{name}", default))
            except ValueError:
                value = minimum - 1
            if not minimum <= value <= maximum:
                raise ValueError(f"MYAPPLY_{name} must be an integer from {minimum} to {maximum}.")
            return value

        token = os.environ.get("MYAPPLY_TOKEN", "")
        if not re.fullmatch(r"[A-Za-z0-9._~-]{32,128}", token):
            raise ValueError("Set MYAPPLY_TOKEN to a random, URL-safe token of at least 32 characters.")
        mode = os.environ.get("MYAPPLY_MODE", "approval")
        if mode not in {"approval", "automatic"}:
            raise ValueError("MYAPPLY_MODE must be approval or automatic.")
        notify = os.environ.get("MYAPPLY_NOTIFY", "1" if sys.platform == "darwin" else "0")
        if notify not in {"0", "1"}:
            raise ValueError("MYAPPLY_NOTIFY must be 0 or 1.")
        dns = os.environ.get("MYAPPLY_DNS", "system")
        if dns not in {"system", "cloudflare"}:
            raise ValueError("MYAPPLY_DNS must be system or cloudflare.")
        try:
            timezone = ZoneInfo(os.environ.get("MYAPPLY_TIMEZONE", "Europe/Berlin"))
        except (KeyError, ValueError):
            raise ValueError("MYAPPLY_TIMEZONE must name an installed IANA time zone.") from None
        return cls(
            root=Path(os.environ.get("MYAPPLY_ROOT", ".")).expanduser().resolve(),
            token=token,
            port=integer("PORT", 18765, 1024, 65535),
            mode=mode,
            concurrency=integer("CONCURRENCY", 1, 1, 4),
            daily_limit=integer("DAILY_LIMIT", 1, 1, 50),
            timezone=timezone,
            max_attempts=integer("MAX_ATTEMPTS", 2, 1, 5),
            retry_delay=integer("RETRY_DELAY", 60, 1, 3600),
            job_timeout=integer("JOB_TIMEOUT", 1800, 10, 7200),
            codex_timeout=integer("CODEX_TIMEOUT", 240, 10, 1200),
            dns=dns,
            notify=notify == "1",
        )
