# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.2"]
# [tool.ty.environment]
# root = ["..", "."]
# ///
"""Set up Snowflake and Azure Data Factory federation from administrators' own workstations."""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from uuid import UUID

if __package__:
    from . import handoffs
    from .ado import IDENTITY_NAMES, DevOps
    from .installation import (
        MODEL,
        default_path,
        is_placeholder,
        load_settings,
        read_document,
        require_private_path,
        save_settings,
    )
    from .pipeline_folders import normalize_folder
else:
    import handoffs
    from ado import IDENTITY_NAMES, DevOps
    from installation import (
        MODEL,
        default_path,
        is_placeholder,
        load_settings,
        read_document,
        require_private_path,
        save_settings,
    )
    from pipeline_folders import normalize_folder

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
COORDINATES = {
    "tenant": "Microsoft Entra tenant UUID",
    "organization": "Azure DevOps organization URL",
    "project": "Private Azure DevOps project",
    "repository": "Private Azure Repos repository",
    "folder": "Azure DevOps Pipelines GUI folder",
    "commit": "Reviewed 40-character commit on the private repository main branch",
}
STEPS = {
    "resources": "Azure administrator · create or verify the two identities and their role assignments",
    "entra": "Entra administrator · verify Snowflake's enterprise application in the tenant",
    "prepare": "DevOps administrator · register Deploy and Smoke and obtain the CI issuer and subject",
    "snowflake": "Snowflake administrator · provision the deployment user, project, WIF secret and egress",
    "bind-ci": "Azure identity administrator · trust the verified DevOps service connection",
    "bind-runtime": "Azure identity administrator · trust the verified Snowflake secret",
    "finalize": "DevOps administrator · authorize the two release pipelines",
    "migrate": "Previous installations only · retire the old administrative pipeline and keep its history",
}


def ask(label: str, default: str = "") -> str:
    """Prompt until the operator supplies a printable value or accepts the default."""
    while True:
        hint = f" [{default}]" if default else ""
        value = input(f"{label}{hint}: ").strip() or default
        if value and value.isprintable():
            return value
        print("Enter a nonempty value.")


def confirm(question: str) -> bool:
    """Require an explicit affirmative answer before changing installation state."""
    print(question, flush=True)
    return input("Approve this change? [y/N] ").strip().lower() in {"y", "yes"}


def validate_settings(values: dict) -> dict[str, str]:
    """Validate the installation variables and normalize the Azure subscription UUID."""
    settings = IDENTITY_NAMES | values
    if set(settings) != set(FIELDS) or any(
        not isinstance(value, str)
        or not value.strip()
        or not value.isprintable()
        or is_placeholder(value)
        for value in settings.values()
    ):
        raise ValueError(
            f"Fill in every variable from {MODEL} in your private settings."
        )
    settings["ADF_SUBSCRIPTION_ID"] = str(UUID(settings["ADF_SUBSCRIPTION_ID"]))
    names = [settings[key] for key in IDENTITY_NAMES]
    if (
        any(
            not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{2,127}", name) for name in names
        )
        or names[0].casefold() == names[1].casefold()
    ):
        raise ValueError(
            "Choose distinct managed identity names of 3–128 letters, digits, hyphens or underscores."
        )
    for key in ("SNOWFLAKE_DATABASE", "SNOWFLAKE_WAREHOUSE"):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,239}", settings[key]):
            raise ValueError(f"{key} must be an unquoted Snowflake identifier.")
    if not re.fullmatch(r"[A-Za-z0-9_]+-[A-Za-z0-9_-]+", settings["SNOWFLAKE_ACCOUNT"]):
        raise ValueError("Use the Snowflake organization-account identifier.")
    return settings


def collect_settings(previous: dict[str, str]) -> dict[str, str]:
    """Prompt for installation variables using saved values and managed identity defaults."""
    defaults = {"SNOWFLAKE_DATABASE": "SNOW_ADF", **IDENTITY_NAMES}
    defaults.update(
        {key: value for key, value in previous.items() if not is_placeholder(value)}
    )
    return validate_settings(
        {key: ask(label, defaults.get(key, "")) for key, label in FIELDS.items()}
    )


def validate_coordinates(values: dict) -> dict[str, str]:
    """Validate the private source revision and normalize the tenant, organization and folder."""
    if (
        not isinstance(values, dict)
        or set(values) != set(COORDINATES)
        or any(
            not isinstance(v, str)
            or not v.strip()
            or not v.isprintable()
            or is_placeholder(v)
            for v in values.values()
        )
    ):
        raise ValueError(
            "Complete the private bootstrap mapping with 'configure' or copy it from the model."
        )
    result = dict(values)
    result["tenant"] = str(UUID(result["tenant"]))
    result["organization"] = DevOps(result["organization"], result["project"]).org
    result["folder"] = normalize_folder(result["folder"])
    if not re.fullmatch(r"[0-9a-f]{40}", result["commit"]):
        raise ValueError(
            "Pin the complete lowercase commit ID from the private Azure Repos main branch."
        )
    return result


def choose_settings(path: Path) -> None:
    """Collect installation and bootstrap values and save changed settings after approval."""
    print(f"Installation model: {MODEL}\nPrivate settings file: {path}")
    before = load_settings(path)
    settings = collect_settings(before)
    previous = read_document(path).get("bootstrap", {})
    defaults = {"repository": "snow-adf", "folder": r"\Snow ADF"}
    defaults.update(
        {
            key: value
            for key, value in previous.items()
            if isinstance(value, str) and not is_placeholder(value)
        }
    )
    coords = validate_coordinates(
        {key: ask(label, defaults.get(key, "")) for key, label in COORDINATES.items()}
    )
    if before == settings and coords == previous:
        print("The saved settings match your choices.")
    elif confirm(
        f"Save these installation settings in {path} with owner-only permissions?"
    ):
        save_settings(path, settings, coords)


def run_stage(args, settings: dict, coords: dict, directory: Path):
    """Dispatch one administrator step using the handoffs for the selected installation.

    Plan mode previews the stage. Completing an applicable apply or verify step
    records its identifiers for the next administrator.
    """
    stage, mode = args.step, args.mode
    target = {"variables": settings, "bootstrap": coords}

    def obtain(key):
        return handoffs.read(directory, key, target)

    def previous_binding(key):
        if handoffs.record_path(directory, key).is_file():
            return obtain(key)
        return None

    def azure_values():
        record = obtain("resources")
        if (
            record["tenantId"] != coords["tenant"]
            or record["subscriptionId"] != settings["ADF_SUBSCRIPTION_ID"]
        ):
            raise ValueError(
                "Azure identifiers belong to a different tenant or subscription."
            )
        return record

    if stage in {"resources", "entra", "bind-ci", "bind-runtime"}:
        if __package__:
            from . import azure_admin
        else:
            import azure_admin
        source = previous_binding if stage == "resources" else None
        azure = None
        if stage.startswith("bind-"):
            azure = azure_values()
            ci_binding = stage == "bind-ci"
            source = obtain("prepare" if ci_binding else "snowflake")
            verified = (
                ("trustBindingReady",)
                if ci_binding
                else ("foundationReady", "identityReady")
            )
            if (
                not all(source[key] is True for key in verified)
                or source["tenantId"] != coords["tenant"]
            ):
                raise ValueError(
                    "Obtain a verified issuer and subject from the administrator of the source."
                )
            if ci_binding and (
                source["ciClientId"] != azure["ciClientId"]
                or source["commit"] != coords["commit"]
                or source["folder"] != coords["folder"]
            ):
                raise ValueError(
                    "The DevOps endpoint handoff does not match the reviewed source and release identity."
                )
            if not ci_binding and (
                source["ciPrincipalId"] != azure["ciPrincipalId"]
                or source["database"] != settings["SNOWFLAKE_DATABASE"].upper()
            ):
                raise ValueError(
                    "The Snowflake handoff does not match the deployment user and database."
                )
        result = azure_admin.run(
            settings,
            stage,
            mode="apply" if mode == "apply" else "plan",
            tenant_id=coords["tenant"],
            azure=azure,
            source=source,
            confirm=confirm,
        )
    elif stage == "snowflake":
        if __package__:
            from . import snowflake_admin, snowflake_deploy
        else:
            import snowflake_admin
            import snowflake_deploy
        azure = azure_values()
        os.environ.update(
            {k: v for k, v in settings.items() if k.startswith("SNOWFLAKE_")}
        )
        config = snowflake_deploy.configuration()
        if args.connection:
            config["connection"] = args.connection
        result = snowflake_admin.run(
            config,
            coords["tenant"],
            azure["ciPrincipalId"],
            mode=mode,
            phase=args.phase,
            confirm=confirm,
        )
    else:
        if __package__:
            from . import devops_admin
        else:
            import devops_admin
        options = {k: v for k, v in coords.items() if k != "tenant"}
        if args.confirmed_check_id is not None:
            options["confirmed_check_id"] = args.confirmed_check_id
        if stage == "migrate":
            options.update(
                legacy_id=args.legacy_id,
                archive_folder=args.archive_folder,
                publisher_run_id=args.publisher_run_id,
                publisher_definition_id=args.publisher_definition_id,
                publisher_pool=args.publisher_pool,
                agent_fenced=args.agent_fenced,
                publisher_unused=args.publisher_unused,
            )
        if stage == "prepare" and args.resume_deploy_id:
            options["resume_ids"] = {"snow-adf-deploy": args.resume_deploy_id}
        if stage == "finalize":
            sf = obtain("snowflake")
            if not (
                sf["foundationReady"] is True
                and sf["identityReady"] is True
                and sf["egressReady"] is True
                and obtain("entra")["enabled"] is True
            ):
                raise ValueError(
                    "Verify the Snowflake foundation, egress and Entra enterprise application before authorizing a release."
                )
            options.update(
                devops=obtain("prepare"),
                ci=obtain("bind-ci"),
                runtime=obtain("bind-runtime"),
                snowflake=sf,
            )
        result = devops_admin.run(
            stage,
            mode="preview" if mode == "plan" else mode,
            settings=settings,
            azure=azure_values(),
            confirm=confirm,
            **options,
        )
    if mode == "plan":
        print(
            "Read-only preview finished. Run this step with --mode apply to provision missing resources or --mode verify to record a ready installation."
        )
        return
    if result is None:
        raise ValueError(
            f"{stage} is incomplete. Review the missing resources before repeating this step."
        )
    if stage == "prepare" and not result.get("trustBindingReady"):
        raise ValueError(
            "The endpoint is not ready for federation. Review its server-side controls and access."
        )
    if stage == "snowflake" and not (
        result.get("identityReady") and result.get("foundationReady")
    ):
        if args.phase != "all":
            print(
                f"Completed Snowflake phase {args.phase}. Verify the foundation and identity together before sharing their handoff."
            )
            return
        raise ValueError("The Snowflake administrator handoff is incomplete.")
    if stage in handoffs.FIELDS:
        handoffs.save(directory, stage, target, result)
    else:
        print(f"Completed {stage} for the configured private source and folder.")


def main() -> None:
    """Parse setup options and run configuration or a single administrator stage."""
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n".join(f"  {step:12} {purpose}" for step, purpose in STEPS.items()),
    )
    parser.add_argument(
        "step", choices=["configure", "overview", *STEPS], nargs="?", default="overview"
    )
    parser.add_argument(
        "--settings",
        type=Path,
        default=default_path(),
        help="Private installation YAML or JSON",
    )
    parser.add_argument(
        "--handoffs",
        type=Path,
        help="Private directory for verified administrator handoffs (default: next to settings)",
    )
    parser.add_argument("--mode", choices=("plan", "apply", "verify"), default="plan")
    parser.add_argument(
        "--connection", help="Named Snowflake administrator CLI connection"
    )
    parser.add_argument(
        "--phase",
        choices=("all", "foundation", "identity", "egress"),
        default="all",
        help="Snowflake administrator scope",
    )
    parser.add_argument(
        "--confirmed-check-id",
        type=int,
        help="Exact branch-control ID independently confirmed enabled in Azure DevOps",
    )
    parser.add_argument(
        "--resume-deploy-id",
        type=int,
        help="Verified deploy definition from an interrupted enrollment",
    )
    parser.add_argument(
        "--legacy-id", type=int, help="Original bootstrap definition to retire"
    )
    parser.add_argument(
        "--archive-folder",
        help="Separate Azure DevOps folder for the retired definition",
    )
    parser.add_argument(
        "--publisher-run-id",
        type=int,
        help="Successful run of the separate maintainer publisher",
    )
    parser.add_argument(
        "--publisher-definition-id", type=int, help="Separate publisher definition"
    )
    parser.add_argument("--publisher-pool", help="Separate publisher pool")
    parser.add_argument(
        "--publisher-unused",
        action="store_true",
        help="Verify from its run history that this installation never used the old documentation publisher",
    )
    parser.add_argument(
        "--agent-fenced",
        action="store_true",
        help="Confirm the old administrative agent is unavailable to run jobs",
    )
    args = parser.parse_args()
    if args.step == "overview":
        print(
            "Start and monitor Azure Data Factory runs from Snowflake.\n\nRun uv run scripts/setup.py configure to prepare one private settings file. Give the same file to every participating administrator.\n"
        )
        for step, purpose in STEPS.items():
            print(f"  {step:12} {purpose}")
        print(
            "\nPreview each step with --mode plan. Use --mode apply to create what is missing or --mode verify to record a ready installation. Each saved handoff names its recipients."
        )
        return
    path = args.settings.expanduser().absolute()
    require_private_path(path)
    if args.step == "configure":
        choose_settings(path)
        return
    settings = validate_settings(load_settings(path))
    coords = validate_coordinates(read_document(path).get("bootstrap", {}))
    target = {"variables": settings, "bootstrap": coords}
    directory = (
        (args.handoffs or handoffs.directory_for(path.parent, target))
        .expanduser()
        .absolute()
    )
    handoffs.bind_directory(directory, target, claim=args.mode == "apply")
    print(f"Private handoff directory: {directory}", flush=True)
    print(
        f"{STEPS[args.step]}\nTarget: {settings['ADF_FACTORY_NAME']} / {settings['SNOWFLAKE_ACCOUNT']}.{settings['SNOWFLAKE_DATABASE']}\nPrivate source: {coords['organization']}/{coords['project']} · {coords['repository']} @ {coords['commit']}\nMode: {args.mode}",
        flush=True,
    )
    run_stage(args, settings, coords, directory)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
    except (KeyboardInterrupt, EOFError):
        sys.exit("Setup stopped.")
