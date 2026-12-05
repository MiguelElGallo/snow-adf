"""Enroll existing Azure Repos YAML definitions and their project-specific settings."""

import argparse
import json
from pathlib import Path
from urllib.parse import quote

if __package__:
    from .ado import (
        BOOTSTRAP_POOL,
        GROUP,
        GROUP_SETTINGS,
        IDENTITY_NAMES,
        TARGET_SETTINGS,
        DevOps,
    )
else:
    from ado import (
        BOOTSTRAP_POOL,
        GROUP,
        GROUP_SETTINGS,
        IDENTITY_NAMES,
        TARGET_SETTINGS,
        DevOps,
    )

if __package__:
    from .pipeline_folders import enroll_definitions, normalize_folder
else:
    from pipeline_folders import enroll_definitions, normalize_folder


def bootstrap_queue(ado: DevOps) -> int:
    pools = ado.request("distributedtask/pools?poolName=" + BOOTSTRAP_POOL, org=True)[
        "value"
    ]
    pool = (
        pools[0]
        if pools
        else ado.request(
            "distributedtask/pools",
            "POST",
            {"name": BOOTSTRAP_POOL, "autoProvision": False},
            org=True,
        )
    )
    queues = ado.request("distributedtask/queues?queueName=" + BOOTSTRAP_POOL)["value"]
    queue = (
        queues[0]
        if queues
        else ado.request(
            "distributedtask/queues?authorizePipelines=false",
            "POST",
            {"name": BOOTSTRAP_POOL, "pool": {"id": pool["id"]}},
        )
    )
    if queue["pool"]["id"] != pool["id"] or pool.get("isHosted"):
        raise ValueError("Expected a dedicated self-hosted bootstrap pool")
    return queue["id"]


def register(
    ado: DevOps,
    repo_name: str,
    settings: dict | None,
    folder: str,
    *,
    definitions_only: bool = False,
    verify_existing: bool = False,
) -> None:
    if definitions_only:
        enroll_definitions(ado, folder, repo_name, verify_existing=verify_existing)
        print(
            "GUI definitions checked. This mode grants no permission to run against Azure or Snowflake.",
            flush=True,
        )
        return
    if settings is None:
        raise ValueError(
            "Supply the local settings file to authorize the enrolled product pipelines."
        )
    if (
        not TARGET_SETTINGS.issubset(settings)
        or set(settings) - (TARGET_SETTINGS | IDENTITY_NAMES.keys())
        or any(not isinstance(v, str) or not v.strip() for v in settings.values())
    ):
        raise ValueError(
            "Use the target settings and optional identity names in settings.example.json"
        )
    settings = {**IDENTITY_NAMES, **settings}
    project = ado.request("projects/" + quote(ado.project, safe=""), org=True)
    repo = ado.request("git/repositories/" + quote(repo_name, safe=""))
    if project["visibility"] != "private":
        raise ValueError(
            "Enroll the administrative pipeline in a private Azure DevOps project"
        )
    if repo.get("defaultBranch") != "refs/heads/main":
        raise ValueError("The reviewed administrative YAML must be on main")
    definitions = enroll_definitions(
        ado, folder, repo_name, verify_existing=verify_existing
    )
    group_data = {key: {"value": value} for key, value in settings.items()}
    groups = ado.request(
        "distributedtask/variablegroups?groupName=" + GROUP, version="7.1-preview.2"
    )["value"]
    if groups:
        group = groups[0]
        if any(
            group["variables"].get(k, {}).get("value") != settings[k]
            for k in TARGET_SETTINGS
        ):
            raise ValueError(
                "The existing snow-adf group targets a different environment. Review it before changing the binding."
            )
        ado.save_group_values(group, settings, GROUP_SETTINGS)
    else:
        group = ado.request(
            "distributedtask/variablegroups",
            "POST",
            {
                "name": GROUP,
                "type": "Vsts",
                "variables": group_data,
                "variableGroupProjectReferences": [
                    {
                        "name": GROUP,
                        "projectReference": {
                            "id": project["id"],
                            "name": project["name"],
                        },
                    }
                ],
            },
            version="7.1-preview.2",
        )
    queue = bootstrap_queue(ado)
    ado.restrict_main("queue", queue, BOOTSTRAP_POOL)
    ado.authorize("queue", queue, [definitions["snow-adf-bootstrap"]], exclusive=True)
    ado.authorize(
        "variablegroup", group["id"], list(definitions.values()), exclusive=True
    )
    for name, number in definitions.items():
        print(f"Verified {folder}\\{name} (definition {number}).", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--repository", default="snow-adf")
    parser.add_argument("--settings", type=Path)
    parser.add_argument("--folder", help="Azure DevOps Pipelines GUI folder")
    parser.add_argument(
        "--definitions-only",
        action="store_true",
        help="Register the YAML in the GUI without changing service connections, group access or queue permissions",
    )
    parser.add_argument(
        "--verify-existing",
        action="store_true",
        help="Require all managed YAML definitions to exist at the selected folder; create no definitions",
    )
    args = parser.parse_args()
    chosen_folder = (
        args.folder
        or input(
            "Which Azure DevOps Pipelines GUI folder should contain these pipelines? [\\Snow ADF] "
        ).strip()
        or "\\Snow ADF"
    )
    register(
        DevOps(args.organization, args.project),
        args.repository,
        json.loads(args.settings.read_text()) if args.settings is not None else None,
        normalize_folder(chosen_folder),
        definitions_only=args.definitions_only,
        verify_existing=args.verify_existing,
    )
