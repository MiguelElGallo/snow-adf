"""Private installation variables shared by the setup and registration commands."""

import json
import os
import subprocess
import tempfile
from importlib import import_module
from pathlib import Path

if __package__:
    from .ado import IDENTITY_NAMES, TARGET_SETTINGS
else:
    from ado import IDENTITY_NAMES, TARGET_SETTINGS

PROJECT = Path(__file__).resolve().parents[1]
MODEL = Path(".ado/variables/installation.example.yml")
LOCAL_COPY = Path(".ado/variables/installation.local.yml")


def default_path() -> Path:
    """Prefer installation.yml while honoring an existing legacy settings.json."""
    directory = Path.home() / ".config" / "snow-adf"
    preferred = directory / "installation.yml"
    legacy = directory / "settings.json"
    return legacy if legacy.is_file() and not preferred.exists() else preferred


def require_private_path(path: Path) -> None:
    """Keep operator values out of the product's Git index, including through links."""
    for location in dict.fromkeys((path.absolute(), path.resolve())):
        if not location.is_relative_to(PROJECT):
            continue
        relative = location.relative_to(PROJECT)
        if (PROJECT / ".git").exists():
            # A tracked file fails check-ignore even if a later rule matches its name.
            ignored = (
                subprocess.run(
                    [
                        "git",
                        "-C",
                        str(PROJECT),
                        "check-ignore",
                        "--quiet",
                        "--",
                        str(relative),
                    ],
                    check=False,
                    capture_output=True,
                ).returncode
                == 0
            )
        else:
            ignored = relative == LOCAL_COPY
        if not ignored:
            raise ValueError(
                f"Installation values require a Git-ignored file. {relative} is tracked or eligible for commit. "
                f"Copy {MODEL} to {LOCAL_COPY} or choose a --settings path outside the checkout."
            )


def yaml_parser():
    """Load PyYAML on demand so legacy JSON settings need no YAML dependency."""
    try:
        return import_module("yaml")
    except ModuleNotFoundError:
        raise RuntimeError(
            "YAML settings need PyYAML. Run the command with uv run, for example "
            "'uv run scripts/setup.py', or install PyYAML==6.0.2 in your Python environment."
        ) from None


def read_document(path: Path) -> dict:
    """Read settings and optional bootstrap coordinates, including legacy flat JSON."""
    if not path.is_file():
        return {}
    source = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yml", ".yaml"}:
        yaml = yaml_parser()
        try:
            document = yaml.safe_load(source)
        except yaml.YAMLError:
            raise ValueError(f"{path} contains invalid YAML.") from None
    else:
        document = json.loads(source)
        if isinstance(document, dict) and "variables" not in document:
            document = {"variables": document}  # Older installation JSON
    if (
        not isinstance(document, dict)
        or "variables" not in document
        or set(document) - {"variables", "bootstrap"}
    ):
        raise ValueError(
            f"Use 'variables' and optional 'bootstrap' mappings in {path}, as shown in {MODEL}."
        )
    return document


def load_settings(path: Path) -> dict[str, str]:
    """Return the installation variables after checking their names and string values."""
    values = read_document(path).get("variables", {})
    if (
        not isinstance(values, dict)
        or set(values) - (TARGET_SETTINGS | IDENTITY_NAMES.keys())
        or not all(isinstance(value, str) for value in values.values())
    ):
        raise ValueError(
            f"{path} contains other settings. Choose a separate --settings file."
        )
    return values


def is_placeholder(value: str) -> bool:
    """Identify unresolved angle-bracket values from the installation example."""
    return "<" in value or ">" in value


def save_settings(
    path: Path, settings: dict[str, str], bootstrap: dict[str, str] | None = None
) -> None:
    """Atomically replace the private YAML or JSON file and verify the saved settings."""
    require_private_path(path)
    document = {"variables": settings}
    if bootstrap is not None:
        document["bootstrap"] = bootstrap
    if path.suffix.lower() in {".yml", ".yaml"}:
        contents = yaml_parser().safe_dump(
            document, allow_unicode=True, sort_keys=False
        )
    else:
        contents = (
            json.dumps(document if bootstrap is not None else settings, indent=2) + "\n"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(contents)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    if load_settings(path) != settings or (
        bootstrap is not None and read_document(path).get("bootstrap") != bootstrap
    ):
        raise RuntimeError(f"Local settings readback failed at {path}.")
    print(f"Verified {len(settings)} installation variables in {path}.")
