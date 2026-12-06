"""Enroll the deployment and smoke YAMLs into a dedicated Azure Pipelines folder."""

import subprocess
from dataclasses import dataclass, field
from urllib.parse import quote

if __package__:
    from .ado import DevOps
    from .operator_log import format_command
else:
    from ado import DevOps
    from operator_log import format_command


PRODUCT_PIPELINES = {
    "snow-adf-deploy": "/.ado/deploy.yml",
    "snow-adf-smoke": "/.ado/smoke.yml",
}
LEGACY_PIPELINE = {"snow-adf-bootstrap": "/.ado/bootstrap.yml"}
FOLDER_VERSION = "7.1-preview.2"


@dataclass
class FolderState:
    """Snapshot of an Azure Pipelines GUI folder, its children and their definitions."""

    exists: bool
    children: list[str]
    definitions: list[dict]
    managed: bool
    empty: bool
    nested_definitions: list[dict] = field(default_factory=list)


def normalize_folder(value: str) -> str:
    """Validate each named segment and return a rooted Azure Pipelines folder path."""
    if not isinstance(value, str):
        raise TypeError("Provide the name of a dedicated Azure Pipelines folder.")
    parts = value.replace("/", "\\").removeprefix("\\").split("\\")
    for part in parts:
        if (
            not part
            or part in {".", ".."}
            or part.strip() != part
            or part.endswith(".")
            or any(not (c.isalnum() or c in " _-.()'") for c in part)
        ):
            raise ValueError(
                "Use named folder segments separated by / or \\. "
                "Letters, numbers, spaces, hyphens, underscores, dots, parentheses and apostrophes are supported."
            )
    return "\\" + "\\".join(parts)


def _repository(ado, repo_name):
    repo = ado.request(
        "git/repositories/" + quote(repo_name, safe=""),
        purpose=f"Resolve Azure Repos repository {repo_name} and its immutable ID for definition verification.",
    )
    if not repo.get("id") or repo["name"].casefold() != repo_name.casefold():
        raise ValueError(f"Azure DevOps did not return repository {repo_name}.")
    print(f"Using existing repository {repo['name']} (ID {repo['id']}).", flush=True)
    return repo


def matches_definition(definition, folder, repo, catalog=PRODUCT_PIPELINES):
    """Check the definition's name, GUI folder, Git repository and product YAML path."""
    name = definition.get("name")
    process = definition.get("process") or {}
    source = definition.get("repository") or {}
    return (
        name in catalog
        and definition["path"].casefold() == folder.casefold()
        and isinstance(definition.get("id"), int)
        and definition["id"] > 0
        and source.get("type", "").casefold() == "tfsgit"
        and source.get("id", "").casefold() == repo["id"].casefold()
        and source.get("name", "").casefold() == repo["name"].casefold()
        and process.get("type") == 2
        and "/" + (process.get("yamlFilename") or "").removeprefix("/") == catalog[name]
    )


def _paths(ado):
    folders = ado.list_items(
        "build/folders",
        version=FOLDER_VERSION,
        purpose="List Azure Pipelines GUI folders, including empty folders and nested folders.",
    )
    return [item["path"] for item in folders]


def _inspect(ado, folder, repo):
    target = folder.casefold()
    paths = _paths(ado)
    exists = any(p.casefold() == target for p in paths)
    descendants = {p for p in paths if p.casefold().startswith(target + "\\")}
    records = {}
    for path in [folder, *sorted(descendants, key=str.casefold)]:
        route = f"build/definitions?path={quote(path, safe='')}&includeAllProperties=true&$top=100"
        page = ado.list_items(
            route,
            purpose=f"Read all pages of pipeline definitions under {path}, including repository IDs and YAML paths.",
        )
        records.update((item["id"], item) for item in page)
    direct, nested = [], []
    for row in records.values():
        actual = row["path"].casefold()
        if actual == target:
            direct.append(row)
        elif actual.startswith(target + "\\"):
            descendants.add(row["path"])
            nested.append(row)
    direct.sort(key=lambda d: (d["name"].casefold(), d["id"]))
    children = sorted(descendants, key=str.casefold)
    managed = (
        exists
        and not children
        and len(direct) == len(PRODUCT_PIPELINES)
        and {d["name"] for d in direct} == set(PRODUCT_PIPELINES)
        and all(matches_definition(d, folder, repo) for d in direct)
    )
    state = FolderState(
        exists,
        children,
        direct,
        managed,
        exists and not children and not direct,
        nested,
    )
    status = "exists" if exists else "is missing"
    print(f"Folder {folder} {status}. {_inventory(state)}", flush=True)
    return state


def _inventory(state):
    records = [*state.definitions, *state.nested_definitions]
    entries = [f"{d['name']} (ID {d['id']}, folder {d['path']})" for d in records]
    return (
        f"{len(records)} pipeline definitions: {', '.join(entries) or 'none'}. "
        f"{len(state.children)} nested folders: {', '.join(state.children) or 'none'}."
    )


def inspect_folder(ado: DevOps, folder: str, repo_name: str) -> FolderState:
    """Inspect one GUI folder without modifying any Azure DevOps objects."""
    return _inspect(ado, normalize_folder(folder), _repository(ado, repo_name))


def _check_progress(ado, folder, repo, expected):
    state = _inspect(ado, folder, repo)
    observed = {d["name"]: d["id"] for d in state.definitions}
    if (
        not state.exists
        or state.children
        or observed != expected
        or len(state.definitions) != len(expected)
        or any(d.get("revision") != 1 for d in state.definitions)
        or not all(matches_definition(d, folder, repo) for d in state.definitions)
    ):
        raise ValueError(
            f"Enrollment stopped because the contents of {folder} changed. {_inventory(state)}"
        )


def create_folders(ado, folder):
    """Create missing path segments in order and verify each against the folder inventory."""
    path = ""
    for segment in folder[1:].split("\\"):
        path += "\\" + segment
        if any(p.casefold() == path.casefold() for p in _paths(ado)):
            print(f"Existing folder {path} will be reused.", flush=True)
            continue
        row = ado.request(
            "build/folders?path=" + quote(path, safe=""),
            "PUT",
            {"path": path},
            version=FOLDER_VERSION,
            purpose=f"Create the missing Azure Pipelines GUI folder {path}.",
        )
        if row.get("path", "").casefold() != path.casefold() or not any(
            p.casefold() == path.casefold() for p in _paths(ado)
        ):
            raise RuntimeError(
                f"Azure DevOps did not confirm the requested folder {path}."
            )
        print(f"Verified newly created folder {path}.", flush=True)


def show_enrollment_commands(ado, folder, repo, missing):
    """Print the equivalent Azure CLI registrations for the missing definitions."""
    for name, yaml in missing.items():
        cli = [
            "az",
            "pipelines",
            "create",
            "--organization",
            ado.org,
            "--project",
            ado.project,
            "--name",
            name,
            "--folder-path",
            folder,
            "--repository",
            repo["name"],
            "--repository-type",
            "tfsgit",
            "--branch",
            repo.get("defaultBranch", "refs/heads/main"),
            "--yaml-path",
            yaml,
            "--skip-first-run",
            "true",
        ]
        print(
            f"{name} uses {yaml}. Equivalent CLI command:\n  $ {format_command(cli)}",
            flush=True,
        )


def enroll_definitions(
    ado: DevOps,
    folder: str,
    repo_name: str,
    *,
    verify_existing: bool = False,
    resume_ids: dict[str, int] | None = None,
) -> dict[str, int]:
    """Register or verify the deploy and smoke definitions and return their IDs by name.

    Fresh enrollment requires an empty folder. Resuming requires the recorded
    IDs of unchanged definitions that have never run.
    """
    folder = normalize_folder(folder)
    repo = _repository(ado, repo_name)
    initial = _inspect(ado, folder, repo)
    if verify_existing:
        if not initial.managed:
            raise ValueError(
                f"Verification requires exactly the two matching product pipelines in {folder}. {_inventory(initial)}"
            )
        print(
            f"Verified the two existing definitions, YAML paths and repository ID {repo['id']} in {folder}.",
            flush=True,
        )
        return {d["name"]: d["id"] for d in initial.definitions}
    created = dict(resume_ids or {})
    if created:
        _check_progress(ado, folder, repo, created)
        for number in created.values():
            if ado.request(f"build/builds?definitions={number}&$top=1")["value"]:
                raise ValueError(
                    f"The partially enrolled definition {number} already has build history. Review it before continuing."
                )
    elif initial.definitions or initial.children:
        raise ValueError(f"Enrollment requires an empty folder. {_inventory(initial)}")
    if not initial.exists:
        create_folders(ado, folder)

    _check_progress(ado, folder, repo, created)
    missing = {
        name: path for name, path in PRODUCT_PIPELINES.items() if name not in created
    }
    print(
        f"I will now create {len(missing)} Azure DevOps pipelines in {folder}.",
        flush=True,
    )
    show_enrollment_commands(ado, folder, repo, missing)
    for name, yaml in missing.items():
        _check_progress(ado, folder, repo, created)
        body = {
            "name": name,
            "folder": folder,
            "configuration": {
                "type": "yaml",
                "path": yaml,
                "repository": {
                    "type": "azureReposGit",
                    "name": repo["name"],
                    "id": repo["id"],
                },
            },
        }
        try:
            result = ado.request(
                "pipelines",
                "POST",
                body,
                purpose=f"Create only the {name} definition in {folder} from {yaml}. The Create Pipeline API does not queue a run.",
            )
            number = result["id"]
            detail = ado.request(
                f"build/definitions/{number}",
                purpose=f"Read back pipeline ID {number} to verify its exact name, GUI folder, Azure Repo and YAML.",
            )
        except (
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            subprocess.SubprocessError,
        ) as error:
            current = _inspect(ado, folder, repo)
            raise RuntimeError(
                f"Enrollment stopped while creating or verifying {name}. {_inventory(current)}"
            ) from error
        if (
            detail.get("id") != number
            or detail.get("name") != name
            or not matches_definition(detail, folder, repo)
        ):
            current = _inspect(ado, folder, repo)
            raise RuntimeError(
                f"Definition ID {number} differs from the requested {name} at {folder} using {yaml}. {_inventory(current)}"
            )
        if ado.request(f"build/builds?definitions={number}&$top=1")["value"]:
            raise RuntimeError(
                f"New definition {number} already has a build. Inspect its history before continuing enrollment."
            )
        created[name] = number
        print(
            f"Verified ID {number}, name {name}, folder {detail['path']}, repository {repo['name']} "
            f"({repo['id']}), and YAML {detail['process']['yamlFilename']}.",
            flush=True,
        )
    _check_progress(ado, folder, repo, created)
    return created
