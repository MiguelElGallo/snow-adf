"""Interactively preview identity changes and queue the Azure DevOps bootstrap."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

if __package__:
    from .ado import BOOTSTRAP_POOL, DevOps, az
    from .azure_setup import CI_DEFAULT, RUNTIME_DEFAULT
    from .bootstrap import AUDIENCE_APP, audience_application
    from .operator_log import announce, format_command
    from .pipeline_folders import PRODUCT_PIPELINES, inspect_folder, normalize_folder
else:
    from ado import BOOTSTRAP_POOL, DevOps, az
    from azure_setup import CI_DEFAULT, RUNTIME_DEFAULT
    from bootstrap import AUDIENCE_APP, audience_application
    from operator_log import announce, format_command
    from pipeline_folders import PRODUCT_PIPELINES, inspect_folder, normalize_folder

SCRIPTS = Path(__file__).resolve().parent
AGENT_GUIDE = "https://learn.microsoft.com/en-us/azure/devops/pipelines/agents/linux-agent?view=azure-devops"
FIELDS = {
    "ADF_SUBSCRIPTION_ID": "Azure subscription ID",
    "ADF_RESOURCE_GROUP": "Resource group containing the existing factory",
    "ADF_FACTORY_NAME": "Existing classic Azure Data Factory name",
    "SNOWFLAKE_ACCOUNT": "Snowflake account (organization-account)",
    "SNOWFLAKE_DATABASE": "Snowflake database for the procedures and DCM project",
    "SNOWFLAKE_WAREHOUSE": "Existing Snowflake warehouse",
    "ADF_CI_IDENTITY_NAME": "Azure DevOps release managed identity name",
    "ADF_RUNTIME_IDENTITY_NAME": "Snowflake-to-Data Factory managed identity name",
}
DEFAULTS = {
    "SNOWFLAKE_DATABASE": "SNOW_ADF",
    "ADF_CI_IDENTITY_NAME": CI_DEFAULT,
    "ADF_RUNTIME_IDENTITY_NAME": RUNTIME_DEFAULT,
}


def ask(label: str, default: str = "") -> str:
    while True:
        hint = f" [{default}]" if default else ""
        value = input(f"{label}{hint}: ").strip() or default
        if value and value.isprintable():
            return value
        print("Enter a nonempty value.")


def confirm(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}


def select_folder(
    ado: DevOps, repository: str, supplied: str | None
) -> tuple[str, bool]:
    choice = (
        supplied
        if supplied is not None
        else ask("Azure Pipelines GUI folder", r"\Snow ADF")
    )
    folder = normalize_folder(choice)
    print(f"Azure Pipelines GUI folder: {folder}\nAzure Repos source: {repository}")
    print(
        f"To view the folder in Azure DevOps, open Pipelines and select All: {ado.base}/_build?view=folders"
    )
    state = inspect_folder(ado, folder, repository)
    if state.managed:
        print(
            f"The folder already contains exactly {len(state.definitions)} matching definitions from {repository}. Enrollment will verify these existing definitions and create zero."
        )
    elif state.children or state.definitions:
        print(
            f"The selected folder has {len(state.definitions)} direct definitions and {len(state.children)} subfolders."
        )
        for item in state.definitions:
            print(f"  Existing pipeline: {item['name']} (ID {item['id']})")
        for child in state.children:
            print(f"  Existing subfolder: {child}")
        raise ValueError(
            f"{folder} is occupied. Enrollment stopped before any changes. Choose an empty or new folder."
        )
    elif state.empty:
        print(
            f"{folder} exists and is empty. Enrollment would create {len(PRODUCT_PIPELINES)} definitions there."
        )
    elif not state.exists:
        print(
            f"{folder} does not exist. If approved, enrollment first creates the folder and verifies it is empty, then lists the definitions it will create."
        )
        return folder, False
    else:
        raise ValueError(
            "The service could not confirm an empty folder. Inspect the selected folder and retry."
        )
    for name, yaml_path in PRODUCT_PIPELINES.items():
        print(f"  {name} -> {yaml_path}")
    return folder, state.managed


def load_settings(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    existing = json.loads(path.read_text())
    if (
        not isinstance(existing, dict)
        or set(existing) - FIELDS.keys()
        or not all(isinstance(v, str) for v in existing.values())
    ):
        raise ValueError(
            f"{path} contains other settings. Choose a separate --settings file."
        )
    return existing


def collect_settings(previous: dict[str, str]) -> dict[str, str]:
    defaults = DEFAULTS | previous
    settings = {key: ask(label, defaults.get(key, "")) for key, label in FIELDS.items()}
    settings["ADF_SUBSCRIPTION_ID"] = str(UUID(settings["ADF_SUBSCRIPTION_ID"]))
    names = (settings["ADF_CI_IDENTITY_NAME"], settings["ADF_RUNTIME_IDENTITY_NAME"])
    if any(
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{2,127}", name) for name in names
    ):
        raise ValueError(
            "Managed identity names must have 3–128 letters, digits, hyphens or underscores and start with a letter or digit."
        )
    if names[0].casefold() == names[1].casefold():
        raise ValueError(
            "Choose distinct managed identity names for release and runtime."
        )
    return settings


def save_settings(path: Path, settings: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_text(json.dumps(settings, indent=2) + "\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    if load_settings(path) != settings:
        raise RuntimeError(f"Local settings readback failed at {path}.")
    print(f"Verified eight settings in {path}.")


def preview_directory(settings: dict[str, str]) -> None:
    sub = settings["ADF_SUBSCRIPTION_ID"]
    info = az(
        "account",
        "show",
        "--subscription",
        sub,
        "--query",
        "{tenant:tenantId,id:id,state:state}",
        purpose="Identify the tenant and state of the subscription that holds the existing factory.",
    )
    active = az(
        "account",
        "show",
        "--query",
        "tenantId",
        purpose="Check that directory searches will use the target subscription's tenant.",
    )
    if not info or info.get("id", "").lower() != sub or info.get("state") != "Enabled":
        raise ValueError(
            "The target subscription must be enabled and available to the signed-in operator."
        )
    if active != info.get("tenant"):
        raise ValueError(
            f"Azure CLI is signed in to tenant {active}. Select the target subscription with az account set --subscription {sub} and rerun setup."
        )
    print(f"Verified subscription {sub} in tenant {active}.")
    audience_application(active, preview=True)
    for key in ("ADF_CI_IDENTITY_NAME", "ADF_RUNTIME_IDENTITY_NAME"):
        name = settings[key]
        for kind, label, query in (
            (
                "app",
                "App registrations",
                "[].{name:displayName,objectId:id,applicationId:appId}",
            ),
            (
                "sp",
                "Service principals",
                "[].{name:displayName,principalId:id,applicationId:appId,type:servicePrincipalType}",
            ),
        ):
            matches = az(
                "ad",
                kind,
                "list",
                "--all",
                "--filter",
                f"displayName eq '{name}'",
                "--query",
                query,
                purpose=f"Check {label.lower()} with the exact requested display name {name}.",
            )
            print(
                f"{label} named {name}: {json.dumps(matches) if matches else 'none'}."
            )
    print(
        "Directory display names can recur. The ARM preview checks each managed identity's resource group, installation tags and role assignments before deciding whether it can be reused."
    )


def readiness(ado: DevOps) -> bool:
    pools = ado.request(
        f"distributedtask/pools?poolName={BOOTSTRAP_POOL}",
        org=True,
        purpose="Find the dedicated administrative agent pool for this bootstrap.",
    )["value"]
    if len(pools) == 1 and pools[0]["name"] == BOOTSTRAP_POOL:
        agents = ado.request(
            f"distributedtask/pools/{pools[0]['id']}/agents",
            org=True,
            purpose="Check whether an enabled administrative agent is online.",
        )["value"]
        online = [
            a["name"]
            for a in agents
            if a.get("enabled") and a.get("status", "").lower() == "online"
        ]
        if online:
            print(
                f"Online administrative agents in {BOOTSTRAP_POOL}: {', '.join(online)}."
            )
            return True
    print(
        f"Attach an administrative agent to {BOOTSTRAP_POOL} with Azure CLI signed in to the target tenant and the Snowflake bootstrap CLI connection available to its OS user. Start it before queuing."
    )
    print(
        f"Project agent pools: {ado.base}/_settings/agentqueues\nLinux agent installation: {AGENT_GUIDE}"
    )
    return False


def wait_for_agent(ado: DevOps) -> bool:
    while not readiness(ado):
        if not confirm("Recheck after attaching the administrative agent?"):
            return False
    return True


def bound_source(
    ado: DevOps, repository: str, folder: str, settings: dict[str, str]
) -> tuple[int, str]:
    definition = ado.definition("snow-adf-bootstrap", folder=folder)
    binding = definition["repository"]
    if (
        definition["path"].casefold() != folder.casefold()
        or binding["name"].casefold() != repository.casefold()
        or definition["process"]["yamlFilename"].lstrip("/") != ".ado/bootstrap.yml"
    ):
        raise ValueError(
            "The registered bootstrap pipeline points to different source."
        )
    values = ado.group()["variables"]
    if any(
        values.get(k, {}).get("value") != v or values.get(k, {}).get("isSecret")
        for k, v in settings.items()
    ):
        raise ValueError(
            "The registered snow-adf settings differ from this preview. Review the project binding before queuing."
        )
    refs = ado.request(
        f"git/repositories/{quote(binding['id'], safe='')}/refs?filter=heads/main",
        purpose="Resolve the reviewed main commit used for the preview and approved run.",
    )["value"]
    sha = next((r["objectId"] for r in refs if r["name"] == "refs/heads/main"), "")
    if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        raise ValueError(
            "Could not identify the main commit of the registered repository."
        )
    return definition["id"], sha


def queue_and_wait(ado: DevOps, definition: int, sha: str, phase: str) -> None:
    repo = {"refName": "refs/heads/main", "version": sha}
    run = ado.request(
        f"pipelines/{definition}/runs",
        "POST",
        {
            "resources": {"repositories": {"self": repo}},
            "templateParameters": {"phase": phase},
        },
        purpose=f"Queue bootstrap phase {phase} against reviewed commit {sha}.",
    )
    run_id = int(run["id"])
    link = f"{ado.base}/_build/results?buildId={run_id}"
    print(f"Queued {phase} run {run_id}. Open its log at {link}", flush=True)
    deadline = time.monotonic() + 60 * 60
    while time.monotonic() < deadline:
        result = ado.request(
            f"pipelines/{definition}/runs/{run_id}",
            purpose=f"Read back the status of bootstrap {phase} run {run_id}.",
        )
        if result.get("state") == "completed":
            outcome = result.get("result")
            if outcome != "succeeded":
                raise RuntimeError(
                    f"Bootstrap {phase} run {run_id} ended {outcome}. Inspect {link}."
                )
            actual_sha = (
                result.get("resources", {})
                .get("repositories", {})
                .get("self", {})
                .get("version")
            )
            if actual_sha != sha:
                raise RuntimeError(
                    f"Run {run_id} did not confirm the requested main commit. Inspect {link}."
                )
            print(f"Verified successful {phase} run {run_id} at {sha}.")
            return
        time.sleep(15)
    raise RuntimeError(
        f"Run {run_id} is still pending. Its state and logs are at {link}."
    )


def confirm_registration(
    ado: DevOps, repository: str, folder: str, managed: bool, path: Path | None
) -> None:
    args = [
        sys.executable,
        str(SCRIPTS / "register.py"),
        "--organization",
        ado.org,
        "--project",
        ado.project,
        "--repository",
        repository,
        "--folder",
        folder,
    ]
    if managed:
        args.append("--verify-existing")
        purpose = f"Verify the existing {len(PRODUCT_PIPELINES)} Azure Pipelines definitions in {folder}."
    else:
        purpose = f"Prepare {folder}, confirm it is empty, then list and register the product definitions."
    if path is None:
        args.append("--definitions-only")
        purpose += " Queuing a run is a separate manual action."
    else:
        args.extend(["--settings", str(path)])
        purpose += " Configure the shared variable group and restricted administrative pool for this installation."
    print(f"{purpose}\n  $ {format_command(args)}")
    if confirm("Proceed with this operation?"):
        announce(args, purpose, write=path is not None or not managed)
        subprocess.run(args, check=True)


def enroll_and_queue(
    ado: DevOps,
    repository: str,
    folder: str,
    managed: bool,
    settings: dict[str, str],
    path: Path,
) -> None:
    confirm_registration(ado, repository, folder, managed, path)
    if not confirm("Queue the read-only Azure DevOps bootstrap preview?"):
        return
    definition, sha = bound_source(ado, repository, folder, settings)
    if not wait_for_agent(ado):
        return
    queue_and_wait(ado, definition, sha, "preview")
    print(
        "foundation configures the two managed identities and scoped roles, federation, Snowflake service user and DCM project. complete also configures the external access integration for the procedures."
    )
    phase = ask("Bootstrap phase to queue (stop, foundation, complete)", "stop").lower()
    if phase == "stop":
        return
    if phase not in {"foundation", "complete"}:
        raise ValueError("Choose stop, foundation or complete.")
    if confirm(
        f"Apply the reviewed {phase} changes at commit {sha} through Azure DevOps?"
    ):
        if bound_source(ado, repository, folder, settings) != (definition, sha):
            raise ValueError(
                "The registered source or settings changed. Run a fresh preview."
            )
        if wait_for_agent(ado):
            queue_and_wait(ado, definition, sha, phase)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", help="Azure DevOps organization URL")
    parser.add_argument("--project", help="Private Azure DevOps project")
    parser.add_argument(
        "--folder",
        help=r"Azure Pipelines GUI folder, for example \Data Platform\Snow ADF",
    )
    parser.add_argument(
        "--definitions-only",
        action="store_true",
        help="Register or verify only the GUI folder and its YAML pipeline definitions",
    )
    parser.add_argument(
        "--repository",
        default="snow-adf",
        help="Azure Repos repository containing .ado/",
    )
    parser.add_argument(
        "--settings",
        type=Path,
        default=Path.home() / ".config" / "snow-adf" / "settings.json",
    )
    args = parser.parse_args()
    ado = DevOps(
        args.organization or ask("Azure DevOps organization URL"),
        args.project or ask("Private Azure DevOps project name"),
    )
    folder, managed = select_folder(ado, args.repository, args.folder)
    if args.definitions_only:
        confirm_registration(ado, args.repository, folder, managed, None)
        return
    path = args.settings.expanduser().absolute()
    previous = load_settings(path)
    print(
        f"Snowflake owns the published workload-identity application {AUDIENCE_APP}. Azure DevOps deploys to Snowflake with one customer-named managed identity. The procedures use a second customer-named identity to start and read runs in the selected factory."
    )
    settings = collect_settings(previous)
    preview_directory(settings)
    command = [sys.executable, str(SCRIPTS / "azure_setup.py"), "preview"]
    announce(
        command,
        "Show the existing factory, identities, access assignments and federated trust, and preview the proposed changes.",
    )
    subprocess.run(command, env=os.environ | settings, check=True)
    print(f"Local configuration at {path}:")
    for key, value in settings.items():
        print(f"  {key}: {previous.get(key, '(unset)')} -> {value}")
    if previous != settings:
        if not confirm(f"Write these non-secret settings to {path}?"):
            return
        save_settings(path, settings)
    else:
        print("Saved settings already match the preview.")
    enroll_and_queue(ado, args.repository, folder, managed, settings, path)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
    except (EOFError, KeyboardInterrupt):
        sys.exit("Setup stopped.")
