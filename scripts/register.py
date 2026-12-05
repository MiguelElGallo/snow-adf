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


def register(ado: DevOps, repo_name: str, settings: dict) -> None:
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
    for task in ("bootstrap", "deploy", "smoke"):
        name = f"snow-adf-{task}"
        path = f"/.ado/{task}.yml"
        existing = ado.request("build/definitions?name=" + name)["value"]
        if existing:
            definition = ado.definition(name)
            if definition["repository"]["id"] != repo["id"] or definition["process"][
                "yamlFilename"
            ].lstrip("/") != path.lstrip("/"):
                raise ValueError(
                    f"Pipeline {name} has a different repository or YAML path"
                )
        else:
            definition = ado.request(
                "pipelines",
                "POST",
                {
                    "name": name,
                    "configuration": {
                        "type": "yaml",
                        "path": path,
                        "repository": {
                            "type": "azureReposGit",
                            "id": repo["id"],
                            "name": repo["name"],
                        },
                    },
                },
            )
        number = definition["id"]
        ado.authorize("variablegroup", group["id"], [number])
        if task == "bootstrap":
            ado.authorize("queue", queue, [number])
        print(f"{name} = {number}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--repository", default="snow-adf")
    parser.add_argument("--settings", type=Path, required=True)
    args = parser.parse_args()
    register(
        DevOps(args.organization, args.project),
        args.repository,
        json.loads(args.settings.read_text()),
    )
