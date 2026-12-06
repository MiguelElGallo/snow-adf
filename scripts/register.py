# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.2"]
# [tool.ty.environment]
# root = ["..", "."]
# ///
"""Enroll the two release YAML definitions in a private Azure Repos project."""

import argparse
from pathlib import Path
from urllib.parse import quote

if __package__:
    from .ado import DevOps
    from .installation import is_placeholder, load_settings, require_private_path
    from .pipeline_folders import enroll_definitions, normalize_folder
else:
    from ado import DevOps
    from installation import is_placeholder, load_settings, require_private_path
    from pipeline_folders import enroll_definitions, normalize_folder


def register(
    ado, repo_name, settings, folder, *, definitions_only=False, verify_existing=False
):
    """Enroll or verify the two YAML definitions in a dedicated private project folder."""
    if settings and any(is_placeholder(v) for v in settings.values()):
        raise ValueError("Replace the <placeholders> in the private settings file.")
    if not definitions_only:
        raise ValueError(
            "Use the external DevOps prepare and finalize steps in scripts/setup.py. Use --definitions-only to enroll just the two YAMLs."
        )
    project = ado.request("projects/" + quote(ado.project, safe=""), org=True)
    repo = ado.request("git/repositories/" + quote(repo_name, safe=""))
    if (
        project["visibility"] != "private"
        or repo.get("defaultBranch") != "refs/heads/main"
    ):
        raise ValueError(
            "Choose a private project and a repository with main as its default branch."
        )
    return enroll_definitions(ado, folder, repo_name, verify_existing=verify_existing)


def main():
    """Parse folder-enrollment options and run registration with operator confirmation for writes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--repository", default="snow-adf")
    parser.add_argument(
        "--settings",
        type=Path,
        help="Private settings for compatibility with older invocations",
    )
    parser.add_argument("--folder", help="Azure DevOps Pipelines GUI folder")
    parser.add_argument(
        "--definitions-only",
        action="store_true",
        help="Enroll only deploy and smoke. Grant no resource permissions.",
    )
    parser.add_argument(
        "--verify-existing",
        action="store_true",
        help="Verify both existing definitions without writing.",
    )
    args = parser.parse_args()
    folder = (
        args.folder
        or input("Azure Pipelines GUI folder [\\Snow ADF] ").strip()
        or r"\Snow ADF"
    )
    settings = None
    if args.settings is not None and not args.definitions_only:
        path = args.settings.expanduser().absolute()
        require_private_path(path)
        settings = load_settings(path)

    def confirm(change):
        print(change, flush=True)
        return input("Apply this change? [y/N] ").strip().lower() in {"y", "yes"}

    register(
        DevOps(args.organization, args.project, confirm_write=confirm),
        args.repository,
        settings,
        normalize_folder(folder),
        definitions_only=args.definitions_only,
        verify_existing=args.verify_existing,
    )


if __name__ == "__main__":
    main()
