import json
import os
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from .data import JobIssue

CHATGPT_APP_CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"


def ask_codex(prompt: str, schema: dict, model: str | None, *, timeout=600) -> str:
    executable = shutil.which("codex") or shutil.which(CHATGPT_APP_CODEX)
    if not executable:
        raise JobIssue(
            "codex_unavailable", "Codex CLI was not found on PATH or in the ChatGPT app.", needs_input=True
        )

    inherited = {
        "HOME",
        "PATH",
        "USER",
        "LOGNAME",
        "TMPDIR",
        "TMP",
        "TEMP",
        "LANG",
        "LC_CTYPE",
        "CODEX_HOME",
    }
    env = {key: value for key, value in os.environ.items() if key in inherited}

    with TemporaryDirectory(prefix="myapply-codex-") as directory:
        # Run away from the project so Codex only receives the supplied prompt and schema.
        auth_config = ["-c", 'cli_auth_credentials_store="auto"']
        process_options = {
            "cwd": directory,
            "env": env,
            "text": True,
            "capture_output": True,
            "encoding": "utf-8",
        }
        try:
            login = subprocess.run(
                [executable, *auth_config, "login", "status"],
                check=False,
                timeout=15,
                **process_options,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise JobIssue(
                "codex_login",
                "Could not check the Codex login. Run `codex login status`.",
                needs_input=True,
            ) from None
        if login.returncode or "logged in using chatgpt" not in (login.stdout + login.stderr).casefold():
            raise JobIssue(
                "codex_login", "Codex mode needs a ChatGPT login. Run `codex login`.", needs_input=True
            )

        schema_path = Path(directory) / "schema.json"
        schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        command = [
            executable,
            "--ask-for-approval",
            "never",
            "exec",
            "--ignore-user-config",
            "--ignore-rules",
            "--ephemeral",
            "--skip-git-repo-check",
            *auth_config,
            "--disable",
            "shell_tool",
            "--disable",
            "unified_exec",
            "--disable",
            "multi_agent",
            "--disable",
            "apps",
            "--disable",
            "hooks",
            "-c",
            'web_search="disabled"',
            "--sandbox",
            "read-only",
            "--color",
            "never",
            "--output-schema",
            str(schema_path),
        ]
        if model:
            command.extend(("--model", model))
        rules = files("myapply").joinpath("AGENTS.md").read_text(encoding="utf-8")
        try:
            result = subprocess.run(
                [*command, "-"],
                check=False,
                input=f"{rules}\n\n{prompt}",
                timeout=timeout,
                **process_options,
            )
        except subprocess.TimeoutExpired:
            raise JobIssue("codex_timeout", "Codex timed out.", retryable=True) from None
        except OSError:
            raise JobIssue("codex_start_failed", "Could not start Codex CLI.", needs_input=True) from None

    if result.returncode:
        diagnostics = result.stderr.casefold()
        if any(
            message in diagnostics for message in ("usage limit", "rate limit", "usage_limit", "rate_limit")
        ):
            raise JobIssue(
                "codex_usage_limit",
                "Codex reported a usage or rate limit. Check usage and retry later.",
                needs_input=True,
            )
        if any(message in diagnostics for message in ("unauthorized", "401", "sign in")):
            raise JobIssue(
                "codex_login", "Codex could not authenticate. Check `codex login status`.", needs_input=True
            )
        if "invalid schema" in diagnostics or "invalid_json_schema" in diagnostics:
            raise JobIssue("codex_schema", "Codex rejected the generation schema.")
        raise JobIssue(
            "codex_failed",
            "Codex could not complete generation. Check its version and login.",
            retryable=True,
        )
    if not result.stdout.strip():
        raise JobIssue("codex_empty", "Codex finished without a response.", retryable=True)
    return result.stdout.strip()
