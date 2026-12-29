import argparse
import os
import sys
import tomllib
from datetime import date
from pathlib import Path

import yaml
from pydantic import ValidationError

from .data import (
    ApplyError,
    Contact,
    Profile,
    atomic_write,
    load,
    load_yaml,
    public_web_url,
    save,
)
from .models import Models, Routing, read_key
from .render import LABELS
from .sources import collect
from .workflow import Application, Run, locked, new_folder, profile_hash

OLLAMA_MODEL = "qwen3:8b"


def _web_url(value):
    try:
        return public_web_url(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _parser():
    parser = argparse.ArgumentParser(
        prog="myapply",
        description="Generate a tailored CV and motivation letter from a job posting.",
        epilog="A URL can be supplied directly: uv run myapply <job-url>",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("discover", help="search, rank, verify and approve vacancies")
    generate = commands.add_parser("generate", help="start an application")
    generate.add_argument("url", type=_web_url)
    generate.add_argument("--offer-file", type=Path, help="UTF-8 posting text; use - to read stdin")
    generate.add_argument("--company", help="company name for the output folder if it cannot be detected")
    generate.add_argument("--company-url", type=_web_url, action="append", default=[])
    generate.add_argument("--review-url", type=_web_url, action="append", default=[])
    generate.add_argument(
        "--mode",
        choices=("local", "cloud", "fullcloud", "codex"),
        default="cloud",
        help="model routing (default: cloud)",
    )
    generate.add_argument("--provider", choices=("openai", "anthropic"))
    generate.add_argument("--model", help="override the default cloud model from myapply.toml")
    generate.add_argument("--ollama-model", help=f"local Ollama model (default: {OLLAMA_MODEL})")
    generate.add_argument("--lang", choices=LABELS, default="de")

    resume = commands.add_parser("resume", help="resume a saved application")
    resume.add_argument("application", type=Path, help="application folder path or name")
    resume.add_argument("--approve", action="store_true", help="approve strategy.md and continue")

    profile_import = commands.add_parser(
        "import-profile", help="convert UTF-8 text to private YAML with Ollama"
    )
    profile_import.add_argument("file", type=Path)
    profile_import.add_argument("--ollama-model", help=f"local Ollama model (default: {OLLAMA_MODEL})")
    check = commands.add_parser("check-profile", help="validate the private YAML profile")
    for subcommand in (generate, resume, profile_import, check):
        subcommand.add_argument(
            "--root", type=Path, default=Path.cwd(), help="workspace (default: current directory)"
        )
    return parser


def _configured_model(root: Path, provider: str) -> str | None:
    config = root / "myapply.toml"
    try:
        with config.open("rb") as file:
            settings = tomllib.load(file)
    except FileNotFoundError:
        return None
    except tomllib.TOMLDecodeError as exc:
        raise ApplyError(f"Invalid {config.name}: {exc}") from None

    models = settings.get("models", {})
    if not isinstance(models, dict):
        raise ApplyError("Use a [models] table in myapply.toml.")
    model = models.get(provider)
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise ApplyError(f"Set models.{provider} to a model ID string in myapply.toml.")
    return model.strip() if model else None


def _routing(args):
    ollama = args.ollama_model or os.environ.get("MYAPPLY_OLLAMA_MODEL") or OLLAMA_MODEL
    if args.mode == "local":
        if args.provider or args.model:
            raise ApplyError("--provider and --model require --mode cloud or --mode fullcloud.")
        return Routing(mode="local", ollama_model=ollama)
    if args.mode == "codex":
        if args.provider or args.ollama_model:
            raise ApplyError("Do not pass --provider or --ollama-model with --mode codex.")
        model = args.model or _configured_model(args.root, "codex")
        return Routing(mode="codex", ollama_model=ollama, cloud_model=model)
    if not args.provider:
        raise ApplyError("Choose --provider openai or --provider anthropic.")
    variable = f"MYAPPLY_{args.provider.upper()}_MODEL"
    model = args.model or os.environ.get(variable) or _configured_model(args.root, args.provider)
    if not model:
        raise ApplyError(f"Set models.{args.provider} in myapply.toml, set {variable}, or pass --model.")
    read_key(args.root, args.provider)
    return Routing(mode=args.mode, ollama_model=ollama, provider=args.provider, cloud_model=model)


def _paste():
    print("Paste the job description below. Enter a line containing only `.` to finish.", file=sys.stderr)
    lines = []
    for line in sys.stdin:
        if line.strip() == ".":
            break
        lines.append(line)
    return "".join(lines)


def _sources(args):
    if args.offer_file is not None:
        text = (
            sys.stdin.read()
            if args.offer_file == Path("-")
            else args.offer_file.read_text(encoding="utf-8")
        )
    else:
        text = None
    links = {"company_urls": args.company_url, "review_urls": args.review_url}
    try:
        return collect(args.url, offer_text=text, **links)
    except ApplyError as exc:
        if text is not None:
            raise
        if not sys.stdin.isatty():
            raise ApplyError(f"{exc} Use --offer-file PATH or --offer-file -.") from None
        print(str(exc), file=sys.stderr)
        return collect(args.url, offer_text=_paste(), **links)


def _private_data(root):
    profile = load_yaml(root / ".private/profile.yaml", Profile)
    if not profile.verified:
        raise ApplyError(
            "Review .private/profile.yaml and set verified: true before generating applications."
        )
    return profile, load_yaml(root / ".private/contact.yaml", Contact)


def _generate(args):
    profile, contact = _private_data(args.root)
    routing = _routing(args)
    from .access import workspace

    with workspace(args.root):
        sources, posting = _sources(args)
    folder = new_folder(args.root, args.company or posting.company)
    with locked(folder):
        run = Run(
            routing=routing, language=args.lang, profile_hash=profile_hash(profile), date=date.today()
        )
        save(folder / "sources.json", sources)
        save(folder / "run.json", run)
        print(f"Bewerbungsordner: {folder}", flush=True)
        Application(args.root, folder, run, profile, contact).process()


def _resume(args):
    output = (args.root / "output").resolve()
    folder = args.application
    if not folder.is_absolute():
        folder = args.root / folder if folder.parts[:1] == ("output",) else output / folder
    folder = folder.resolve()
    if folder.parent != output or not (folder / "run.json").is_file():
        raise ApplyError("Choose a saved application folder directly under output/.")
    with locked(folder):
        if (folder / "complete").exists():
            print(f"Fertig: {folder}")
            return
        profile, contact = _private_data(args.root)
        run = load(folder / "run.json", Run)
        Application(args.root, folder, run, profile, contact).process(approve=args.approve)


def _import_profile(args):
    private = args.root / ".private"
    private.mkdir(mode=0o700, exist_ok=True)
    destination = private / "profile.yaml"
    with locked(private):
        if destination.exists():
            raise ApplyError(f"{destination} already exists. Move it before reimporting.")
        text = args.file.read_text(encoding="utf-8").strip()
        if not text:
            raise ApplyError("The career profile text file is empty.")
        model = args.ollama_model or os.environ.get("MYAPPLY_OLLAMA_MODEL") or OLLAMA_MODEL
        print(f"Importiere das Profil lokal mit {model} …", flush=True)
        profile = Models(args.root, Routing(mode="local", ollama_model=model)).ask(
            Profile,
            "Überführe dieses Karriereprofil in das YAML-kompatible Datenschema. Übernimm belegte "
            "Fakten, Zeiträume, Stationen, Ausbildung, Projekte, Engagement, Kenntnisse und Ziele. "
            "Sortiere Berufsstationen mit den neuesten zuerst. Verwende pro Fakt eine eigene "
            "kurze, stabile ASCII-ID, die im ganzen Profil eindeutig ist. Verwende für IDs keine "
            "Namen oder Kontakte der Person und verwende nicht die reservierten IDs "
            "profile-availability oder profile-headline. "
            "Übernimm vorhandene Quellenmarkierungen [Z], [S], [D], [I], [O] und [INTERN] "
            "bei der jeweiligen Aussage. Erhalte Einschränkungen, Kenntnisse auf Grundniveau "
            "und genaue Kennzahlen. Trenne bereits Erreichtes von Plänen und Interessen. "
            "Lass private Namen der Person, Kontaktdaten und persönliche URLs weg; Organisationsnamen "
            "gehören zu den Stationen. Nimm keine Annahmen vor. Setze verified auf false.",
            {"career_text": text},
        )
        profile.verified = False
        atomic_write(
            destination,
            "# Mit der Originaldatei abgleichen, korrigieren, dann verified: true setzen.\n"
            + yaml.safe_dump(
                profile.model_dump(mode="json", exclude_none=True), allow_unicode=True, sort_keys=False
            ),
        )
        print(
            f"Import gespeichert: {destination}\nBitte mit der Quelle abgleichen und verified: true setzen."
        )


def _check_profile(args):
    profile = load_yaml(args.root / ".private/profile.yaml", Profile)
    status = "freigegeben" if profile.verified else "noch nicht freigegeben"
    print(
        f"Profil gültig ({status}): {len(profile.roles)} Berufsstationen, {len(profile.evidence())} Belege."
    )


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["discover"]:
        from .discovery.cli import main as discover

        return discover(arguments[1:])
    commands = {
        "generate": _generate,
        "resume": _resume,
        "import-profile": _import_profile,
        "check-profile": _check_profile,
    }
    if arguments and arguments[0] not in commands and arguments[0] not in ("-h", "--help"):
        arguments.insert(0, "generate")
    args = _parser().parse_args(arguments)
    args.root = args.root.expanduser().resolve()
    try:
        commands[args.command](args)
        return 0
    except (ApplyError, OSError, UnicodeError, ValidationError) as exc:
        print(f"MyApply: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            "\nMyApply: Abgebrochen. Gespeicherte Bewerbungen können fortgesetzt werden.", file=sys.stderr
        )
        return 130
