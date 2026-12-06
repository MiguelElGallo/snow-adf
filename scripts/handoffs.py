"""Private, installation-specific exchange of verified, non-secret identifiers."""

import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from .installation import require_private_path
else:
    from installation import require_private_path


FIELDS = {
    "resources": {
        "tenantId",
        "subscriptionId",
        "subscriptionName",
        "factoryId",
        "ciResourceId",
        "ciClientId",
        "ciPrincipalId",
        "runtimeResourceId",
        "runtimeClientId",
        "runtimePrincipalId",
        "runtimeRoleId",
        "ciAssignmentId",
        "runtimeAssignmentId",
    },
    "entra": {"tenantId", "principalId", "appId", "enabled"},
    "prepare": {
        "issuer",
        "subject",
        "endpointId",
        "projectId",
        "repositoryId",
        "ciClientId",
        "tenantId",
        "subscriptionId",
        "deployId",
        "smokeId",
        "folder",
        "commit",
        "organization",
        "repository",
        "trustBindingReady",
    },
    "snowflake": {
        "account",
        "database",
        "schema",
        "ciPrincipalId",
        "tenantId",
        "secretName",
        "issuer",
        "subject",
        "projectName",
        "projectOwner",
        "foundationReady",
        "identityReady",
        "egressReady",
    },
    "bind-ci": {"identityResourceId", "issuer", "subject", "audience"},
    "bind-runtime": {"identityResourceId", "issuer", "subject", "audience"},
}
RECIPIENTS = {
    "resources": "the DevOps and Snowflake administrators and the two Azure identity binding steps",
    "entra": "the DevOps administrator for finalize",
    "prepare": "the Azure administrator for bind-ci and the DevOps administrator for finalize",
    "snowflake": "the Azure administrator for bind-runtime and the DevOps administrator for finalize",
    "bind-ci": "the DevOps administrator for finalize",
    "bind-runtime": "the DevOps administrator for finalize",
}


def target_digest(target: dict) -> str:
    """Hash the canonical target settings so handoffs bind to one installation revision."""
    data = json.dumps(target, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def directory_for(parent: Path, target: dict) -> Path:
    """Locate the handoff directory for these settings and the pinned private commit."""
    commit = target["bootstrap"]["commit"]
    return parent / "snow-adf-handoffs" / f"{commit[:12]}-{target_digest(target)[:16]}"


@contextmanager
def staged_text(directory: Path, text: str):
    """Yield an owner-only temporary file for replacement and remove it on exit."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=directory, delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(text)
        yield temporary
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def bind_directory(directory: Path, target: dict, *, claim: bool) -> None:
    """Keep simultaneous installations and source revisions in separate directories."""
    marker = directory / ".installation"
    require_private_path(marker)
    if marker.is_symlink() or (marker.exists() and not marker.is_file()):
        raise ValueError(f"Use a regular installation marker in {directory}.")
    digest = target_digest(target)
    if marker.is_file() and marker.read_text().strip() != digest:
        raise ValueError(
            f"{directory} belongs to another installation or revision. Choose a separate --handoffs directory."
        )
    for stage in FIELDS:
        if record_path(directory, stage).exists():
            read(directory, stage, target)
    if not claim:
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with staged_text(directory, digest + "\n") as temporary:
        try:
            # Publish a fully written marker only if the directory is unclaimed.
            os.link(temporary, marker)
        except FileExistsError:
            if (
                marker.is_symlink()
                or not marker.is_file()
                or marker.read_text().strip() != digest
            ):
                raise ValueError(
                    f"Another installation claimed {directory}. Choose a separate --handoffs directory."
                ) from None


def record_path(directory: Path, stage: str) -> Path:
    """Resolve a registered stage to a private, nonsymlink handoff path."""
    if stage not in FIELDS:
        raise ValueError(f"Unknown handoff {stage}.")
    path = directory / (stage + ".json")
    require_private_path(path)
    if path.is_symlink():
        raise ValueError(f"Use a regular private handoff file at {path}.")
    return path


def payload(stage: str, values: dict) -> dict:
    """Serialize only the public identifiers needed by the receiving administrator."""
    fields = FIELDS[stage]
    missing = fields.difference(values)
    if missing:
        raise ValueError(
            f"Incomplete {stage} handoff. Missing {', '.join(sorted(missing))}."
        )
    result = {key: values[key] for key in sorted(fields)}
    if any(
        not isinstance(value, (str, bool, int)) or value == ""
        for value in result.values()
    ):
        raise ValueError(f"Invalid value in the {stage} handoff.")
    return result


def read(directory: Path, stage: str, target: dict) -> dict:
    """Validate the stage and target of a handoff and return its allowed fields."""
    path = record_path(directory, stage)
    if not path.is_file():
        raise ValueError(
            f"Missing {path}. Ask the administrator who owns '{stage}' for its verified handoff."
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or data.get("format") != 1
        or data.get("stage") != stage
        or data.get("target") != target
    ):
        raise ValueError(
            f"{path} belongs to another operation, source revision or installation."
        )
    values = data.get("values")
    if not isinstance(values, dict) or set(values) != FIELDS[stage]:
        raise ValueError(
            f"Unexpected fields in {path}. Obtain the file from its administrator."
        )
    return payload(stage, values)


def save(directory: Path, stage: str, target: dict, values: dict) -> None:
    """Atomically write the stage's verified identifiers in the target's handoff directory."""
    path = record_path(directory, stage)
    bind_directory(directory, target, claim=True)
    data = {
        "format": 1,
        "stage": stage,
        "target": target,
        "recordedAt": datetime.now(UTC).isoformat(),
        "values": payload(stage, values),
    }
    with staged_text(directory, json.dumps(data, indent=2) + "\n") as temporary:
        os.replace(temporary, path)
    print(
        f"Saved verified identifiers to {path}. Share this file with {RECIPIENTS[stage]} through your approved private channel."
    )
