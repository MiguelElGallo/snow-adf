# Publish the documentation

Maintainers can publish the Zensical guides to GitHub Pages from a dedicated Azure DevOps pipeline. Customers installing the stored procedures can go directly to the [deployment tutorial](../tutorials/deploy-and-run.md).

## Preview a change

From the repository root, build the site and start a local preview.

```bash
uvx --from zensical==0.1.5 zensical build --clean --strict
uvx --from zensical==0.1.5 zensical serve
```

Open the address in the terminal. Follow both tutorials from the home page, open the repository link, and view the diagram at a narrow screen width.

## Export the diagrams

The federation overview and the procedure call diagram each have an editable HTML source. The guides display their PNGs. With Diagram Design installed and Playwright available in the active Python environment, run its geometry checker and exporter. [Federation overview source](https://github.com/MiguelElGallo/snow-adf/blob/main/diagrams/federated-adf.html) · [Procedure diagram source](https://github.com/MiguelElGallo/snow-adf/blob/main/diagrams/procedure-calls.html) · [Diagram Design installation](https://github.com/cathrynlavery/diagram-design)

```bash
python -m playwright install chromium --only-shell
(
  set -e
  for diagram in federated-adf procedure-calls; do
    python "$HOME/.codex/skills/diagram-design/scripts/verify_geometry.py" "diagrams/$diagram.html"
    python "$HOME/.codex/skills/diagram-design/scripts/export_png.py" \
      "diagrams/$diagram.html" "docs/assets/$diagram.png" 2
  done
)
```

Review the exported labels and arrows, then commit each edited source with its PNG. [Federation overview PNG](../assets/federated-adf.png) · [Procedure calls PNG](../assets/procedure-calls.png)

## Prepare the GitHub identity and agent

The publisher needs Git, GitHub CLI, Python 3.11 or later, and uv with `uvx`. Sign its GitHub identity into `gh` on a dedicated agent. An existing Pages site requires access to push `gh-pages` and read Pages settings. For a fine-grained credential, grant **Contents write** and **Pages read** on the one public repository. To let the first run enable Pages, the identity also needs authority to manage the site and **Pages write** and **Administration write**. [GitHub Pages API permissions](https://docs.github.com/en/rest/pages/pages#create-a-github-pages-site)

```bash
gh auth status --hostname github.com
gh repo view OWNER/REPOSITORY --json nameWithOwner,visibility,defaultBranchRef
```

Substitute the public repository slug. Expect visibility `PUBLIC` and default branch `main`. For your own fork, update `repo_url`, `repo_name`, the matching project `site_url` in `zensical.toml`, and the links to the source repository.

In **Organization settings → Agent pools**, create a self-hosted pool named `snow-adf-docs` with automatic project provisioning off. In the publishing project's **Project settings → Agent pools**, add this existing pool with open access off. Give the agent a dedicated operating-system account with its GitHub credential. A short-lived Linux container can host this agent. Keep Azure and Snowflake administrator credentials on the respective administrators’ workstations. [Azure DevOps agent pools and project access](https://learn.microsoft.com/en-us/azure/devops/pipelines/agents/pools-queues?view=azure-devops)

## Register the publisher

Use a separate GUI folder in the private project. With Azure CLI’s `azure-devops` extension installed, set the organization, project and repository. List the folders, then create the selected folder if it is missing.

```bash
org='https://dev.azure.com/<organization>'
project='<private project>'
repo='<private repository>'
docs_folder='\Example Documentation'

az pipelines folder list --organization "$org" --project "$project" --query '[].path' -o tsv
```

When the list succeeded and the selected folder is missing, create the approved path.

```bash
az pipelines folder create --organization "$org" --project "$project" --path "$docs_folder"
```

Read back the project folders and list the selected folder's definitions.

```bash
az pipelines folder list --organization "$org" --project "$project" --query '[].path' -o tsv
az pipelines list --organization "$org" --project "$project" --folder-path "$docs_folder" -o table
```

For a new publisher in the empty folder, register the reviewed YAML and record the definition ID. On a subsequent publication, reuse its ID after checking the project, repository, branch and YAML in **Pipelines → All**.

```bash
DOCS_ID=$(az pipelines create --organization "$org" --project "$project" \
  --repository "$repo" --repository-type tfsgit --branch refs/heads/main \
  --folder-path "$docs_folder" --name snow-adf-docs --yaml-path /.ado/publish-docs.yml \
  --skip-first-run true --query id -o tsv)
```

Under the project's `snow-adf-docs` agent pool, open **Pipeline permissions** and authorize only this definition. Under **Approvals and checks**, enable **Branch control** for `refs/heads/main`. Review the pool's human users, administrators, and project queues. Only trusted publisher maintainers should be able to run jobs with this agent's GitHub access. [Publisher pipeline source](https://github.com/MiguelElGallo/snow-adf/blob/main/.ado/publish-docs.yml)

## Queue and verify a publication

1. Merge the reviewed guides into public `main`. Sync the same `docs/` files and `zensical.toml` to private Azure Repos `main`. Record the resulting private commit.
2. Make the dedicated publisher agent available. In **Pipelines → snow-adf-docs → Run pipeline**, select `main`. To queue an exact private commit from the CLI, run the command below.
3. The job compares both sets of documentation inputs and builds the public sources. On first publication it creates `gh-pages` and enables Pages. On subsequent runs it checks the site's ownership marker, `.snow-adf-site`, and pushes a regular commit.
4. The job requests each published guide, the stylesheet, diagrams and portal screenshots and compares their bytes with the build. Open the public site and follow the link back to its repository. Retire a short-lived publisher agent when the job finishes. [Snow ADF guides](https://miguelelgallo.github.io/snow-adf/) · [Azure Pipelines CLI](https://learn.microsoft.com/en-us/cli/azure/pipelines?view=azure-cli-latest#az-pipelines-run)

```bash
PRIVATE_COMMIT='<full commit from private main>'
az pipelines run --organization "$org" --project "$project" \
  --id "$DOCS_ID" --branch main --commit-id "$PRIVATE_COMMIT"
```
