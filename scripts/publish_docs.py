"""Publish the reviewed public documentation from the manual Azure Pipelines job."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
BRANCH = "gh-pages"
MARKER = ".snow-adf-site"
ZENSICAL = "zensical==0.1.5"
PUBLISHED_SAMPLES = (
    "index.html",
    "tutorials/snowflake-wif/index.html",
    "assets/federated-adf.png",
    "assets/procedure-calls.png",
    "assets/devops-repo-folders.png",
    "assets/devops-pipeline-folder.png",
    "assets/devops-deploy-pipeline.png",
    "assets/devops-smoke-pipeline.png",
    "assets/devops-connection-managed.png",
    "assets/devops-connection-app.png",
    "assets/entra-app-release.png",
    "assets/entra-app-runtime.png",
    "assets/managed-identity-release.png",
    "assets/managed-identity-runtime.png",
)


def command(*args: str, cwd: Path, stdin: str | None = None) -> str:
    """Run a checked subprocess and return its trimmed standard output."""
    return subprocess.run(
        args, cwd=cwd, input=stdin, text=True, stdout=subprocess.PIPE, check=True
    ).stdout.strip()


def git(cwd: Path, *args: str) -> str:
    """Run Git using the publisher's GitHub CLI credentials for github.com."""
    return command(
        "git",
        "-c",
        "credential.helper=",
        "-c",
        "credential.https://github.com.helper=!gh auth git-credential",
        *args,
        cwd=cwd,
    )


def inputs(root: Path) -> dict[str, bytes]:
    """Hash the site configuration and documentation files for source comparison."""
    paths = [root / "zensical.toml", *sorted((root / "docs").rglob("*"))]
    if any(path.is_symlink() for path in paths):
        raise SystemExit("Documentation inputs must be regular files and directories.")
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).digest()
        for path in paths
        if path.is_file()
    }


def verify_build(staging: Path) -> Path:
    """Require a nonempty rendered page for every guide and verify the release assets exist."""
    docs = staging / "docs"
    site = staging / "site"
    for source in docs.rglob("*.md"):
        page = source.relative_to(docs).with_suffix("")
        destination = (
            site / (page.parent if page.name == "index" else page) / "index.html"
        )
        if not destination.is_file() or not destination.stat().st_size:
            raise SystemExit(
                f"The documentation build omitted {source.relative_to(docs)}."
            )
    for name in PUBLISHED_SAMPLES:
        if not (site / name).is_file() or not (site / name).stat().st_size:
            raise SystemExit(f"The documentation build omitted {name}.")
    return site


def verify_live(site: Path, url: str, commit: str) -> None:
    """Poll GitHub Pages until every guide, stylesheet and listed PNG matches the build."""
    names = set(PUBLISHED_SAMPLES)
    names.update(path.relative_to(site).as_posix() for path in site.rglob("index.html"))
    names.add("stylesheets/snow-adf.css")
    pending = {name: (site / name).read_bytes() for name in sorted(names)}
    deadline = time.monotonic() + 600
    while pending and time.monotonic() < deadline:
        for name in list(pending):
            try:
                with urlopen(f"{url}{name}?release={commit}", timeout=15) as result:
                    if result.read(len(pending[name]) + 1) == pending[name]:
                        print(f"Verified the published {name}.", flush=True)
                        del pending[name]
            except (URLError, TimeoutError):
                continue
        if pending:
            time.sleep(8)
    if pending:
        raise SystemExit(
            "Pages has yet to serve the published files: " + ", ".join(pending)
        )


def publish(work: Path) -> None:
    """Build matching private and public documentation inputs, publish to gh-pages, and verify the live site."""
    config = tomllib.loads((ROOT / "zensical.toml").read_text())["project"]
    repo_url = config["repo_url"]
    match = re.fullmatch(r"https://github\.com/([\w.-]+)/([\w.-]+)", repo_url)
    if not match:
        raise SystemExit("Set repo_url to the public GitHub source repository.")
    owner, name = match.groups()
    site_url = f"https://{owner.lower()}.github.io/{name}/"
    if config["site_url"] != site_url:
        raise SystemExit(f"The project site_url must match {site_url}.")
    api = f"repos/{owner}/{name}"
    repository = json.loads(command("gh", "api", api, cwd=work))
    if repository["private"] or repository["default_branch"] != "main":
        raise SystemExit("The documentation publisher requires a public main branch.")
    if repository["has_pages"]:
        pages = json.loads(command("gh", "api", f"{api}/pages", cwd=work))
        if pages.get("source") != {"branch": BRANCH, "path": "/"} or pages.get("cname"):
            raise SystemExit("Pages already serves another source or custom domain.")

    checkout = work / "public"
    git(
        work,
        "clone",
        "--depth=1",
        "--single-branch",
        "--branch=main",
        repo_url,
        str(checkout),
    )
    if inputs(ROOT) != inputs(checkout):
        raise SystemExit(
            "Publish the matching public documentation source on main first."
        )
    public_commit = git(checkout, "rev-parse", "HEAD")
    print(f"Building the documentation from public commit {public_commit}.", flush=True)
    staging = work / "build"
    shutil.copytree(checkout / "docs", staging / "docs")
    shutil.copy2(checkout / "zensical.toml", staging)
    subprocess.run(
        ["uvx", "--from", ZENSICAL, "zensical", "build", "--clean", "--strict"],
        cwd=staging,
        check=True,
    )
    site = verify_build(staging)
    (site / ".nojekyll").touch()
    (site / MARKER).write_text(repo_url + "\n")

    ref = f"refs/heads/{BRANCH}"
    if git(checkout, "ls-remote", "--heads", "origin", ref):
        git(checkout, "fetch", "--depth=1", "origin", ref)
        git(checkout, "switch", "-c", BRANCH, "FETCH_HEAD")
        marker = checkout / MARKER
        if (
            marker.is_symlink()
            or not marker.is_file()
            or marker.read_text().strip() != repo_url
        ):
            raise SystemExit(
                f"Existing {BRANCH} has no matching site ownership marker."
            )
        git(checkout, "rm", "--quiet", "-r", "--", ".")
    else:
        git(checkout, "switch", "--orphan", BRANCH)
    shutil.copytree(site, checkout, dirs_exist_ok=True)
    git(checkout, "add", "--all")
    if git(checkout, "status", "--porcelain"):
        git(
            checkout,
            "-c",
            "user.name=Snow ADF Docs",
            "-c",
            "user.email=docs@users.noreply.github.com",
            "commit",
            "-m",
            f"Publish documentation from {public_commit[:12]}",
        )
        git(checkout, "push", "origin", f"HEAD:{ref}")
    head = git(checkout, "rev-parse", "HEAD")
    if not repository["has_pages"]:
        command(
            "gh",
            "api",
            "--method",
            "POST",
            f"{api}/pages",
            "--input",
            "-",
            cwd=work,
            stdin=json.dumps(
                {"build_type": "legacy", "source": {"branch": BRANCH, "path": "/"}}
            ),
        )
    print(f"Checking {site_url} against the built site.", flush=True)
    verify_live(site, site_url, head)


if __name__ == "__main__":
    if (os.getenv("BUILD_REASON"), os.getenv("BUILD_SOURCEBRANCH")) != (
        "Manual",
        "refs/heads/main",
    ):
        raise SystemExit(
            "Queue the documentation publisher on main in Azure Pipelines."
        )
    os.environ.update(GIT_TERMINAL_PROMPT="0", GH_PROMPT_DISABLED="1")
    with tempfile.TemporaryDirectory(prefix="snow-adf-docs-") as directory:
        publish(Path(directory))
