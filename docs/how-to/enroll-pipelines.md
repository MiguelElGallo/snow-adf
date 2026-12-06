# Register Azure Pipelines in a GUI folder

The tool uses two definitions in **Azure DevOps → Pipelines → All**. `snow-adf-deploy` loads `/.ado/deploy.yml` to verify, plan or deploy. `snow-adf-smoke` loads `/.ado/smoke.yml` to exercise the stored procedures. Both select Microsoft-hosted Ubuntu by default.

If setup already registered the pair, check the existing definitions. If you have a fresh private project, start by importing the release. Both identity options use the same YAML files. [Check an existing enrollment](#check-an-existing-enrollment-without-changing-access)

## Put the product on private main

Use the root of a private Azure Repos repository. Start both import paths by cloning the public release and reviewing its commit. Exporting its tracked files lets Azure Repos keep its own SHA-1 history.

```bash
git clone --branch 0.3.0 --single-branch https://github.com/MiguelElGallo/snow-adf.git snow-adf-public
git -C snow-adf-public log -1 --oneline
git -C snow-adf-public rev-parse '0.3.0^{commit}'
```

For an empty destination, first read its remote refs. The commands below stage the public files only after Git successfully contacts the private repository and confirms it has no refs.

```bash
PRIVATE_REPO_URL='<empty private Azure Repos HTTPS clone URL>'
if refs=$(git ls-remote "$PRIVATE_REPO_URL") && [ -z "$refs" ]; then
  git init --object-format=sha1 -b main snow-adf-private &&
    git -C snow-adf-private remote add origin "$PRIVATE_REPO_URL" &&
    snapshot=$(mktemp -d) &&
    git -C snow-adf-public archive --format=tar --output="$snapshot/source.tar" HEAD &&
    tar -xf "$snapshot/source.tar" -C snow-adf-private &&
    git -C snow-adf-private add -- . &&
    git -C snow-adf-private diff --cached --stat
else
  echo 'Check repository access or use the populated-repository path below.'
fi
```

After reviewing the staged files, commit and push using the Git credentials for the private repository. Make `main` its default branch.

```bash
git -C snow-adf-private commit -m "Add Snow ADF deployment source"
git -C snow-adf-private push -u origin main
git -C snow-adf-private rev-parse HEAD
```

For a populated destination, start a feature branch from its existing `main`. Extract the reviewed public snapshot into a separate directory. The first `rsync` previews additions and differences. The second copies only missing files. The final preview identifies files that need manual reconciliation, including existing ignore rules.

```bash
PRIVATE_REPO_URL='<existing private Azure Repos HTTPS clone URL>'
git clone --branch main "$PRIVATE_REPO_URL" snow-adf-private-existing
git -C snow-adf-private-existing switch -c import-snow-adf
snapshot=$(mktemp -d)
mkdir "$snapshot/public"
git -C snow-adf-public archive --format=tar --output="$snapshot/source.tar" HEAD
tar -xf "$snapshot/source.tar" -C "$snapshot/public"
rsync -rcni "$snapshot/public/" snow-adf-private-existing/
rsync -a --ignore-existing "$snapshot/public/" snow-adf-private-existing/
rsync -rcni "$snapshot/public/" snow-adf-private-existing/
```

Reconcile differences with the owners and preserve unrelated project files and the product’s settings ignore rules. Complete the private repository’s normal pull request process. Pin the resulting **private main commit** in the [installation settings](../reference/settings.md).

In **Repos → Files** on private `main`, open `.ado`. Select a screenshot on this page to enlarge it. The two product definitions point to `deploy.yml` and `smoke.yml`. Both use the shared job under `templates/` and load settings through `variables/`. The separate `publish-docs.yml` is for maintainers.

[![Azure Repos Files with the .ado folder expanded on main, showing the pipeline YAML files, templates and variables.](../assets/devops-repo-folders.png){ width="550" loading="lazy" }](../assets/devops-repo-folders.png)

## Select and inspect a dedicated folder

For a complete installation, `uv run scripts/setup.py configure` prompts for the folder and `uv run scripts/setup.py prepare` previews enrollment. `prepare --mode apply` registers the definitions and prepares the private service connection. [Run the administrator bootstrap](administrator-bootstrap.md)

After enrollment, open **Pipelines → All** and expand the folder you chose. In this installation, **Data Platform → Snow ADF** contains the deploy and smoke definitions. Each green check marks the latest run of that definition.

[![Azure Pipelines All view with Data Platform and Snow ADF expanded to show snow-adf-deploy and snow-adf-smoke.](../assets/devops-pipeline-folder.png){ width="520" loading="lazy" }](../assets/devops-pipeline-folder.png)

To register only the YAML files, use the following command from the reviewed checkout. The DevOps administrator needs Azure CLI authenticated for the private project. Folder-only registration uses the base CLI and Python’s standard library.

```bash
org='https://dev.azure.com/<organization>'
project='<private project>'
repo='<private repository name>'
python3 scripts/register.py --organization "$org" --project "$project" \
  --repository "$repo" --definitions-only
```

Enter a folder when prompted, for example `\Example Team\Snow ADF`. The script reads the folder and its descendants. If a folder is missing, it asks before creating the path, then reads it back. For an empty folder it announces **two** definitions and displays their repository and YAML paths. It asks before each creation, suppresses the first run, and verifies the IDs and bindings. An occupied folder with unrelated definitions or subfolders stops enrollment.

## Check an existing enrollment without changing access

```bash
folder='\Example Team\Snow ADF'
python3 scripts/register.py --organization "$org" --project "$project" \
  --repository "$repo" --folder "$folder" --definitions-only --verify-existing
```

A successful check confirms the IDs and YAML bindings of the existing pair. On a new shell, set `org`, `project` and `repo` as shown above before running the check.

For an interrupted `prepare`, inspect the saved definition ID, revision, repository, branch, YAML path and run history. The installer can resume a matching, unused first deployment definition when the operator supplies `prepare --mode apply --resume-deploy-id "$DEPLOY_ID"`. If another team changed the folder, reconcile its contents with that team before continuing.

## Register the same two YAMLs with Azure CLI

Use this alternative for a new folder when you want to register the definitions directly. Set `org`, `project`, `repo` and `folder` to your private project values from the examples above. Install the `azure-devops` extension if needed. List folders first. If your chosen folder is missing, create it, then open it in **Pipelines → All** and verify that it has zero definitions and zero child folders. The definition listing below is an additional check. [Azure Pipelines CLI](https://learn.microsoft.com/en-us/cli/azure/pipelines?view=azure-cli-latest) · [Folder commands](https://learn.microsoft.com/en-us/cli/azure/pipelines/folder?view=azure-cli-latest)

```bash
az extension show --name azure-devops
```

When the extension is missing, install it on the workstation.

```bash
az extension add --name azure-devops
```

Read the list of folders in the selected project.

```bash
az pipelines folder list --organization "$org" --project "$project" --query '[].path' -o tsv
```

If that read succeeded and the selected folder is missing, create the approved path.

```bash
az pipelines folder create --organization "$org" --project "$project" --path "$folder"
```

Inspect the folder again and list its definitions before adding either pipeline.

```bash
az pipelines folder list --organization "$org" --project "$project" --query '[].path' -o tsv
az pipelines list --organization "$org" --project "$project" --folder-path "$folder" -o table
```

For an empty folder, the next two commands add one GUI entry each. Use Bash on macOS or Linux and save the returned IDs. Set the shared arguments and register the deployment pipeline first.

```bash
args=(--organization "$org" --project "$project" --repository "$repo" --repository-type tfsgit
      --branch refs/heads/main --folder-path "$folder" --skip-first-run true)

DEPLOY_ID=$(az pipelines create "${args[@]}" --name snow-adf-deploy \
  --yaml-path /.ado/deploy.yml --query id -o tsv)
```

Confirm the deployment entry appeared in the intended folder and you have its ID. Then register the smoke pipeline.

```bash
SMOKE_ID=$(az pipelines create "${args[@]}" --name snow-adf-smoke \
  --yaml-path /.ado/smoke.yml --query id -o tsv)
```

Check the source and folder for both IDs.

```bash
for id in "$DEPLOY_ID" "$SMOKE_ID"; do
  az pipelines show --organization "$org" --project "$project" --id "$id" \
    --query '{id:id,folder:path,repository:repository.name,branch:repository.defaultBranch,yaml:process.yamlFilename}'
done
```

You should see one deploy definition and one smoke definition, both pointing to the expected private repository, branch and YAML. For managed identities, continue with the [administrator handoffs](administrator-bootstrap.md#prepare-the-two-issuing-services). For app registrations, keep these definition IDs and [configure the app-backed service connection](use-app-registrations.md#configure-deployment-access).

## Migrate the earlier agent-based bootstrap

Use this section only if your folder contains the original `snow-adf-bootstrap`, `snow-adf-deploy` and `snow-adf-smoke` definitions. The migration keeps the deploy and smoke IDs and their histories. It disables the old bootstrap and moves it to a separate archive folder.

1. Make the old administrative agent unavailable to accept work. Inventory the legacy definition, its pending jobs and the projects sharing its organization-wide pool. Keep the agent unavailable throughout the cutover.
2. Pin the private `main` revision in your settings and run `resources --mode verify`. Record the original bootstrap definition ID from the GUI. Choose a separate, empty archive folder outside the product folder.
3. If this installation published documentation through the old bootstrap, qualify the [separate publisher](publish-docs.md) on the same private commit. Record its successful run, definition ID and pool. For an installation that never used the publisher, use `--publisher-unused` instead of the three publisher options. The script checks the previous run history.

```bash
migration=(--legacy-id "$LEGACY_ID" --archive-folder '\Example Team\Snow ADF Archive'
           --publisher-definition-id "$DOCS_ID" --publisher-run-id "$DOCS_RUN"
           --publisher-pool snow-adf-docs)
uv run scripts/setup.py migrate "${migration[@]}"
uv run scripts/setup.py migrate "${migration[@]}" --agent-fenced --mode apply
uv run scripts/setup.py migrate "${migration[@]}" --mode verify
```

If Azure omits an enabled-state flag, use the [Branch control check](administrator-bootstrap.md#authorize-deployment) for the exact resource. Before each migration write, review the displayed command. The script disables new admissions to the old definition, checks for admitted jobs, removes its project-scoped queue and Library access, and archives its history. If a job is still pending, coordinate completion or cancellation with its owner and rerun. Finish with `prepare`, both identity verifications and `finalize` against the retained release pair. The owner of a retired administrative machine can then remove its agent and local credentials.
