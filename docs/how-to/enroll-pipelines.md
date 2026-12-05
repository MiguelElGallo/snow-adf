# Register the three Azure Pipelines in a GUI folder

Use this guide to create or verify the three product definitions in **Azure DevOps → Pipelines → All**. The GUI folder organizes the definitions. Their YAML files live in `.ado/` on the default `main` branch of your private Azure Repos repository. For a first installation that also sets up identities, use the [deployment tutorial](../tutorials/deploy-and-run.md).

## Add the product to a populated private repository

If the reviewed product files already exist on private `main`, proceed to folder selection. To add them to a repository that contains other files, work on a feature branch in a fresh clone. Use a shell with Git, tar and rsync. Replace the private HTTPS clone URL below.

```bash
PRIVATE_REPO_URL='<private Azure Repos HTTPS clone URL>'
git clone --branch main https://github.com/MiguelElGallo/snow-adf.git snow-adf-public
GIT_DEFAULT_HASH=sha1 git clone --branch main "$PRIVATE_REPO_URL" snow-adf-private
git -C snow-adf-private switch -c feature/enroll-snow-adf
git -C snow-adf-public log -1 --oneline
```

After you review the public commit, export it into a temporary directory. The first rsync copies only missing files into the feature branch. The second runs in dry-run mode and lists any source files whose contents still differ, including a pre-existing README, license or `.gitignore`.

```bash
snapshot=$(mktemp -d)
git -C snow-adf-public archive --format=tar --output="$snapshot/source.tar" HEAD
mkdir "$snapshot/source"
tar -xf "$snapshot/source.tar" -C "$snapshot/source"
rsync -a --ignore-existing "$snapshot/source/" snow-adf-private/
rsync -rcni "$snapshot/source/" snow-adf-private/
git -C snow-adf-private status --short
```

Review collisions with the owners of the existing files. Merge the private-settings ignore rules from the source `.gitignore`, preserve unrelated project files, and verify that the product YAML, scripts and Snowflake definitions occupy their expected root-relative paths. A dedicated repository is also an option when those paths are already used by another application.

```bash
git -C snow-adf-private add -- .
git -C snow-adf-private diff --cached --stat
```

After reviewing the staged changes, commit and push the feature branch.

```bash
git -C snow-adf-private commit -m "Add Snow ADF deployment source"
git -C snow-adf-private push -u origin feature/enroll-snow-adf
```

In **Repos → Pull requests**, open a pull request into `main`, obtain the repository's required approvals and complete it. Switch the local clone to `main` and pull the merged result before running setup.

```bash
git -C snow-adf-private switch main
git -C snow-adf-private pull --ff-only origin main
cd snow-adf-private
```

## Select and inspect a dedicated folder

From the reviewed private checkout, use Python 3.11 or later and Azure CLI signed in to the tenant for the private Azure DevOps project. Your Azure DevOps identity needs to read the repository and inspect or create folders and definitions. Definitions-only mode uses the base `az rest` command and Python's standard library. The factory, Snowflake connection, private settings and administrative agent are needed later for a full installation.

```bash
org='https://dev.azure.com/<organization>'
project='<private project>'
repo='snow-adf'
python3 scripts/setup.py --organization "$org" --project "$project" \
  --repository "$repo" --definitions-only
```

At **Azure Pipelines GUI folder**, press Enter to use `\Snow ADF`, or enter a nested path such as `\Engineering\Snow ADF`. The wizard prints the absolute folder path and a link to the GUI. It looks up the repository ID, enumerates pipeline definitions, and checks for nested folders, including empty ones.

| What the wizard finds | What happens when you approve |
| --- | --- |
| Missing folder | Creates the missing folder segments, reads the folder back and verifies it is empty. |
| Existing, empty folder | Announces **I will now create 3 Azure DevOps pipelines**, lists the names, YAML files and commands, then registers them. |
| Exactly the three expected definitions | Offers to verify their IDs, folder, repository and YAML. The creation count is zero. |
| Anything else | Stops and lists what already exists. Select a new dedicated folder or inspect the existing definitions with their owner. |

Each definition has one source file and a different first use.

| Name in the GUI | File in the private repository | First use |
| --- | --- | --- |
| `snow-adf-bootstrap` | `/.ado/bootstrap.yml` | Read-only preview of the installation. |
| `snow-adf-deploy` | `/.ado/deploy.yml` | Verify the release identity, then review the DCM plan. |
| `snow-adf-smoke` | `/.ado/smoke.yml` | Check an authorized run ID or explicitly start a pipeline. |

After each creation, expect the definition ID, absolute folder, repository and source filename in the transcript. In **Pipelines → All**, open the chosen folder and compare all three. New definitions start with no runs. In definitions-only mode, the wizard finishes here.

## Check an existing enrollment without changing access

Set `folder` to the path you selected. This command checks the exact three definitions, including the immutable repository ID and case-sensitive YAML paths. It completes with no changes to cloud permissions or DevOps resources.

```bash
folder='\Snow ADF'
python3 scripts/register.py --organization "$org" --project "$project" \
  --repository "$repo" --folder "$folder" --definitions-only --verify-existing
```

For each definition, you can also read an ID from its GUI URL or the enrollment output and inspect its binding with `az pipelines show`. These manual `az pipelines` commands use the `azure-devops` extension. If needed, install it on the workstation with `az extension add --name azure-devops`. [Azure DevOps CLI setup](https://learn.microsoft.com/en-us/azure/devops/cli/?view=azure-devops)

```bash
az pipelines show --organization "$org" --project "$project" --id '<definition ID>' \
  --query '{id:id,name:name,folder:path,repository:repository.name,yaml:process.yamlFilename}' -o yaml
```

## Review the manual Azure CLI equivalent

The wizard uses the Azure DevOps Create Pipeline API, checks the folder before each write and reads back each new definition. It also prints the following CLI equivalents with your choices filled in. Use the manual commands only when you are doing enrollment by hand and have verified that the destination folder is empty. If you already used the wizard, use the verification command above.

**Read.** In **Pipelines → All**, open the selected folder and check that it contains zero definitions and zero child folders. You can also list the folder paths in the CLI. [Azure Pipelines folder commands](https://learn.microsoft.com/en-us/cli/azure/pipelines/folder?view=azure-cli-latest)

```bash
az pipelines folder list --organization "$org" --project "$project" \
  --query '[].path' -o tsv
```

**Change.** If the folder is missing, create it, refresh **Pipelines → All**, then verify it is empty.

```bash
az pipelines folder create --organization "$org" --project "$project" --path "$folder"
```

In Bash on macOS or Linux, set the shared options and run each creation once. Keep the folder reserved for this enrollment while creating the three definitions. The existing private repository supplies the YAML and `--skip-first-run true` keeps registration separate from execution. [Azure CLI pipeline creation](https://learn.microsoft.com/en-us/cli/azure/pipelines?view=azure-cli-latest#az-pipelines-create)

```bash
common=(--organization "$org" --project "$project" --folder-path "$folder"
        --repository "$repo" --repository-type tfsgit
        --branch refs/heads/main --skip-first-run true)

az pipelines create "${common[@]}" --name snow-adf-bootstrap --yaml-path /.ado/bootstrap.yml
az pipelines create "${common[@]}" --name snow-adf-deploy --yaml-path /.ado/deploy.yml
az pipelines create "${common[@]}" --name snow-adf-smoke --yaml-path /.ado/smoke.yml
```

If a create command loses its response, inspect the folder and the returned definition IDs before taking further action. A partial set or a definition from another repository needs review. When all three are present, run the exact enrollment verification above.

## Authorize these definitions for deployment

To turn a definitions-only enrollment into an installation, start the full wizard using the same folder and repository. It prompts for eight installation values, including the two identity names, then reads existing objects in Azure and Entra. Approving the private file write, registering project resources, queueing a read-only bootstrap preview and applying the cloud changes are separate decisions. The default private file is `~/.config/snow-adf/installation.yml`. This command uses `uv` to supply the pinned YAML parser.

```bash
uv run scripts/setup.py --organization "$org" --project "$project" \
  --repository "$repo" --folder "$folder"
```

After approving registration, check **Pipelines → Library → snow-adf → Pipeline permissions**. The recorded list contains the three verified IDs. The group holds non-secret project configuration. Azure DevOps applies protected-resource controls to secret variables in a group. Keep credentials in the appropriate service's credential store. [Azure Pipelines variable groups](https://learn.microsoft.com/en-us/azure/devops/pipelines/library/variable-groups?view=azure-devops)

Open **Project settings → Agent pools → snow-adf-bootstrap → Security → Pipeline permissions**. Verify that only the bootstrap YAML definition is authorized on this project's queue. The pool belongs to the organization. Its administrator should also review the **User** and **Administrator** roles and any classic pipelines that can use the pool. The YAML pipeline allowlist applies to this project queue. The server-side branch check admits `refs/heads/main`. The private repository's branch policies determine who can push and whose approval a pull request needs. [Azure Pipelines pool security](https://learn.microsoft.com/en-us/azure/devops/pipelines/policies/permissions?view=azure-devops#set-pipeline-permissions-for-an-individual-agent-pool)

After a successful bootstrap apply, open **Project settings → Service connections → sc-snow-adf-deploy → More actions (⋯) → Security → Pipeline permissions**. The authorized YAML definitions are `snow-adf-deploy` and `snow-adf-smoke`. An all-pipelines or unexpected extra grant stops setup for review. Full registration also stops when the existing configuration identifies a different installation. [Continue with the administrative agent and first release](../tutorials/deploy-and-run.md#attach-the-administrative-agent-and-preview)

On both the project queue and the service connection, open **Approvals and checks** and confirm that **Branch control** is enabled for `refs/heads/main`. Setup accepts a matching check even when it is disabled. [Verify branch controls and repository policies](identity-access.md#agree-on-access-with-the-administrators)
