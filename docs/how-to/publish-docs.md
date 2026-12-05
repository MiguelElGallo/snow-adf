# Publish the documentation

The public project serves Zensical on GitHub Pages. Installing the Snowflake procedures in a private Azure DevOps project only needs the deployment and caller guides. This page is for maintainers who publish a documentation site.

## Preview a change

Run the local preview from the repository root.

```bash
uvx --from zensical==0.1.5 zensical serve
```

Open the local address printed in the terminal. Check the two tutorials, follow a link to the public source, and view the federation diagram at a narrow screen width. The publishing job runs the same strict build shown below.

```bash
uvx --from zensical==0.1.5 zensical build --clean --strict
```

## Update the diagram

Edit `diagrams/federated-adf.html` in the repository. It contains the accessible SVG and the project’s deep teal and blue palette. The site embeds the exported PNG. [Editable diagram](https://github.com/MiguelElGallo/snow-adf/blob/main/diagrams/federated-adf.html) · [Diagram Design](https://github.com/cathrynlavery/diagram-design)

With the Diagram Design skill installed, run its exporter from a Python environment that has Playwright installed.

```bash
python -m playwright install chromium --only-shell
python "$HOME/.codex/skills/diagram-design/scripts/export_png.py" \
  diagrams/federated-adf.html docs/assets/federated-adf.png 2
```

Commit the editable source and PNG together. [Download the current PNG](../assets/federated-adf.png)

## Prepare the publishing identity

The manual Azure Pipelines job runs on the protected `snow-adf-bootstrap` pool. Bring a short-lived publisher agent online in that pool under a dedicated operating-system user. Leave the Azure/Snowflake bootstrap agent offline for this job. The publisher needs GitHub access and can run without either cloud administrator session. It needs Python 3.11 or later, Git, uv (including `uvx`), and the GitHub CLI. Give its GitHub identity **Contents write** on the documentation repository to publish the `gh-pages` branch, plus **Pages read** to verify its configuration. The first publication also needs **Pages write** and **Administration write** to enable the site. Subsequent publications can use the reduced permissions. The publisher accepts an authenticated `gh` session or a short-lived GitHub App installation token supplied to `gh` by the administrator. The Azure and Snowflake workload identities have a separate job and need no GitHub permissions. [GitHub Pages API permissions](https://docs.github.com/en/rest/pages/pages#create-a-github-pages-site)

On the agent, these commands read its GitHub session and the repository’s visibility.

```bash
gh auth status --hostname github.com
gh repo view OWNER/REPOSITORY --json nameWithOwner,visibility,defaultBranchRef
```

Substitute your public repository slug. Expect `PUBLIC` and `main`. For a fork, also set `repo_url` and the matching project `site_url` in `zensical.toml`, and update the documentation's source links.

## Publish from Azure Pipelines

1. Merge the reviewed documentation into the public repository’s `main` branch. Sync the same `docs/` files and `zensical.toml` into the private Azure Repos `main` that runs the deployment pipelines.
2. In Azure DevOps, open **Pipelines → snow-adf-bootstrap → Run pipeline**. Select `main` and the `publish-docs` operation. The job compares the private release's documentation inputs with the public source and builds a temporary copy of the public documents.
3. On first publication the job creates `gh-pages`, pushes the static files, and enables Pages on that branch. On later releases it verifies its ownership marker and pushes a regular commit. A conflicting Pages source or an unrelated branch requires a maintainer’s decision.
4. Retire the publisher agent after the job. Open the job log. A successful publication reports byte-for-byte matches for the live home page, WIF tutorial and PNG. Follow the site link and use the repository control in the header to open the corresponding source. [Public site](https://miguelelgallo.github.io/snow-adf/) · [Publishing job](https://github.com/MiguelElGallo/snow-adf/blob/main/.ado/bootstrap.yml)
