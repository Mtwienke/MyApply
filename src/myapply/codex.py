import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .data import ApplyError

CHATGPT_APP_CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"


def ask_codex(prompt: str, schema: dict, model: str | None) -> str:
    executable = shutil.which("codex") or shutil.which(CHATGPT_APP_CODEX)
    if not executable:
        raise ApplyError("Codex CLI was not found. Install it (`brew install --cask codex`), then run `codex login`.")

    env = os.environ.copy()
    for variable in ("CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_OPENAI_BASE_URL"):
        env.pop(variable, None)

    with TemporaryDirectory(prefix="myapply-codex-") as directory:
        # Run away from the project so Codex only receives the supplied prompt and schema.
        auth_config = ["-c", 'cli_auth_credentials_store="auto"']
        process_options = {"cwd": directory, "env": env, "text": True, "capture_output": True, "encoding": "utf-8"}
        try:
            login = subprocess.run(
                [executable, *auth_config, "login", "status"], check=False, timeout=15, **process_options,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ApplyError("Could not check the Codex login. Run `codex login status` to check it.") from None
        if login.returncode or "logged in using chatgpt" not in (login.stdout + login.stderr).casefold():
            raise ApplyError("Codex mode needs a ChatGPT login. Run `codex login` and sign in with ChatGPT.")

        schema_path = Path(directory) / "schema.json"
        schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        command = [
            executable,
            "--ask-for-approval", "never",
            "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
            *auth_config,
            "--disable", "shell_tool",
            "--disable", "apps",
            "--disable", "hooks",
            "-c", 'web_search="disabled"',
            "--sandbox", "read-only", "--color", "never", "--output-schema", str(schema_path),
        ]
        if model:
            command.extend(("--model", model))
        try:
            result = subprocess.run([*command, "-"], check=False, input=prompt, timeout=600, **process_options)
        except subprocess.TimeoutExpired:
            raise ApplyError("Codex timed out. Resume the saved application to retry.") from None
        except OSError:
            raise ApplyError("Could not start Codex CLI.") from None

    if result.returncode:
        diagnostics = result.stderr.casefold()
        if any(message in diagnostics for message in ("usage limit", "rate limit", "usage_limit", "rate_limit")):
            raise ApplyError("Codex reported a usage or rate limit. Check your ChatGPT usage and resume later.")
        if any(message in diagnostics for message in ("unauthorized", "401", "sign in")):
            raise ApplyError("Codex could not authenticate. Check `codex login status` and sign in again if needed.")
        if "invalid schema" in diagnostics or "invalid_json_schema" in diagnostics:
            raise ApplyError("Codex rejected the JSON schema for this generation stage.")
        raise ApplyError("Codex could not complete generation. Check your Codex CLI version and login, then resume.")
    if not result.stdout.strip():
        raise ApplyError("Codex finished without a response. Resume the saved application to retry.")
    return result.stdout.strip()
