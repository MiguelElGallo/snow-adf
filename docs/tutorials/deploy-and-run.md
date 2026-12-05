# Deploy and verify the Snowflake procedures

Connect Snowflake to an existing Azure Data Factory through Azure DevOps. You will review the permissions and deploy two public Python procedures and their private Python worker with Snowflake Database Change Management (DCM). After deployment, you can look up an existing run without starting a pipeline.

## Gather your starting values

| Where | What you need |
| --- | --- |
| Azure DevOps | A private project, an Azure Repos Git repository with default branch `main`, and permission to enroll the three definitions and their resources. For release and smoke jobs the supplied YAML defaults to Microsoft-hosted Ubuntu. You can also select an ordinary self-hosted Linux pool. |
| Azure | Subscription, resource group and name of an existing classic Data Factory in Azure public cloud. You can install before the factory has a published pipeline or run history. |
| Snowflake | An account enabled for external network access to complete the installation, an existing warehouse and a name for the installation database. This tutorial uses the model's database name `SNOW_ADF`. |
| Workstation for enrollment | Azure CLI signed in to the private project. Full setup also reads the target subscription, factory, managed identities, their federated credentials and visible role assignments, plus Entra apps and service principals. Definitions-only enrollment needs Azure DevOps access. The tutorial uses `uv` to supply Python 3.11 or later and the pinned YAML parser. Git and a repository login are needed to import the source. |
| Agent for bootstrap | A self-hosted Azure Pipelines agent in the named `snow-adf-bootstrap` pool. An existing Mac or Linux machine can run it. Its operating-system user needs Python 3.11 or later, Azure CLI, Snowflake CLI and the administrator sessions described below. An isolated account on the operator's machine can serve this role. [Administrator permissions](../how-to/identity-access.md) · [Install uv](https://docs.astral.sh/uv/getting-started/installation/) |

## Put the reviewed source on private `main`

In the private project, open **Repos → Files → Clone** and copy the HTTPS URL. The commands below import into an empty repository. If the private repository already has other files, import the product on a branch and merge it through a pull request. If the reviewed product is already on private `main`, open that checkout and go straight to the setup wizard. [Import into a populated repository](../how-to/enroll-pipelines.md#add-the-product-to-a-populated-private-repository)

From an empty working directory, replace the URL below. The public source checkout uses SHA-256 Git object IDs and Azure Repos uses SHA-1. Exporting one reviewed commit transfers the files, including `.ado/`, across the two formats. The private repository will have its own commit ID. [Git archive](https://git-scm.com/docs/git-archive)

```bash
PRIVATE_REPO_URL='<private Azure Repos HTTPS clone URL>'
git clone --branch main https://github.com/MiguelElGallo/snow-adf.git snow-adf-public
GIT_DEFAULT_HASH=sha1 git clone "$PRIVATE_REPO_URL" snow-adf-private
git -C snow-adf-public log -1 --oneline
git -C snow-adf-private rev-parse --show-object-format
git -C snow-adf-private ls-remote origin
```

Expect `sha1` and an empty reference listing from the last two commands. If the destination lists any refs, use the populated-repository instructions above. For an empty destination, review the public commit, then copy and inspect the snapshot.

```bash
(
  set -euo pipefail
  refs=$(git -C snow-adf-private ls-remote origin)
  test -z "$refs"
  git -C snow-adf-private symbolic-ref HEAD refs/heads/main
  git -C snow-adf-public archive --format=tar HEAD | tar -xf - -C snow-adf-private
  git -C snow-adf-private add -- .
  git -C snow-adf-private diff --cached --stat
)
```

Check that the staged files include `.ado/bootstrap.yml`, `.ado/deploy.yml`, `.ado/smoke.yml` and the installation model. Commit and push that snapshot.

```bash
cd snow-adf-private
git commit -m "Import reviewed Snow ADF source"
git push -u origin main
```

In **Repos → Branches**, verify that `main` is the default branch. Configure who can push and which pull-request reviews your organization requires. The deployment checks allow the `refs/heads/main` reference. Repository policies control who can change it. [Azure Repos branch policies](https://learn.microsoft.com/en-us/azure/devops/repos/git/branch-policies?view=azure-devops)

## Run the setup wizard

On your workstation, select the Azure tenant and subscription that own the factory. Start the wizard from the private checkout.

```bash
az login --tenant '<tenant ID>'
az account set --subscription '<subscription ID>'
az account show --query '{subscription:id,tenant:tenantId}' -o table
uv run scripts/setup.py
```

1. Enter the Azure DevOps organization URL and private project. The default repository name is `snow-adf`. If yours differs, start the wizard with `--repository '<private repo name>'`.
2. Select a GUI folder such as `\Snow ADF`. The wizard inventories its pipelines and subfolders. On a new installation, expect an empty folder or a proposal to create one. It verifies emptiness before creating the three definitions. [Folder enrollment and CLI equivalents](../how-to/enroll-pipelines.md)
3. Enter the subscription, resource group, factory, Snowflake account, database, warehouse and the two managed identity names. The wizard shows the existing Azure objects and the proposed changes. Approve saving these eight settings to `~/.config/snow-adf/installation.yml`. It can also reuse an existing private `settings.json`. [Model, private file and variables](../reference/settings.md)
4. Approve registration to create or verify the definitions, Library group and administrative queue in Azure DevOps. In **Pipelines → All**, the chosen folder should now contain `snow-adf-bootstrap`, `snow-adf-deploy` and `snow-adf-smoke`. In **Pipelines → Library**, the `snow-adf` group holds the eight non-secret values. All three YAML definitions import this group through `.ado/variables/runtime.yml`. Rerunning the wizard verifies the existing target. A different value prompts you to review the existing binding.

If you already maintain a Python environment with `PyYAML==6.0.2`, `python3 scripts/setup.py` opens the same wizard. For a flat JSON installation file, `python3 scripts/setup.py --settings "$HOME/.config/snow-adf/settings.json"` uses Python's built-in JSON parser. Keep real settings in the private file and Library group; the public repository contains the example model.

## Attach the administrative agent and preview

At the wizard's preview prompt, leave the terminal open. In **Organization settings → Agent pools → snow-adf-bootstrap → Agents**, check for an existing agent under your administrative OS account. To attach one, choose **New agent**, select **macOS** or **Linux** and the architecture of the machine. Follow the displayed extraction command in a directory owned by the agent user. [Self-hosted macOS agents](https://learn.microsoft.com/en-us/azure/devops/pipelines/agents/osx-agent?view=azure-devops) · [Self-hosted Linux agents](https://learn.microsoft.com/en-us/azure/devops/pipelines/agents/linux-agent?view=azure-devops)

In a terminal on that Mac or Linux host, sign in as the agent OS user. Reuse its authorized Azure CLI session or sign in with `az login --tenant '<tenant ID>'`. The Azure identity needs the Entra, Azure and Azure DevOps permissions to perform the selected phase. Select the subscription, then check a named Snowflake CLI connection that the job can use unattended. Bootstrap checks that the account is correct and that `ACCOUNTADMIN` is the current role.

```bash
az account set --subscription '<subscription ID>'
az account show --query '{subscription:id,tenant:tenantId}' -o table
export SNOW_ADF_ADMIN_CONNECTION='<administrative Snowflake CLI connection name>'
snow sql --connection "$SNOW_ADF_ADMIN_CONNECTION" \
  -q 'SELECT CURRENT_ORGANIZATION_NAME(), CURRENT_ACCOUNT_NAME(), CURRENT_ROLE();'
```

Confirm the Snowflake account and role in the result. For a new agent, run `config.sh` from its extracted directory and register using your organization's permitted method. Then start the agent from the shell containing the connection name. An existing service agent needs the same tools, environment and sessions under its own OS user.

```bash
./config.sh --url 'https://dev.azure.com/<organization>' --pool snow-adf-bootstrap
./run.sh
```

Wait for the agent to appear **Online**. In the reviewed private checkout, run `git rev-parse HEAD` and `git ls-remote origin refs/heads/main`. Confirm that the commit IDs match. The wizard resolves the remote private `main` when it queues preview.

Approve queueing the read-only bootstrap preview. Open its run link, compare the run’s source commit with the one you reviewed, and inspect the inventory and proposed changes in **Jobs → Bootstrap**. The private file and Azure DevOps enrollment already exist at this point. You can stop after preview. When you approve `complete`, the wizard rechecks the installation and queues the same private commit. That job establishes both managed identities and trusts, factory-scoped access, the release service connection, Snowflake roles, DCM project and external access integration. [Identity and access details](../how-to/identity-access.md)

After both administrative runs finish, stop a foreground agent with Ctrl+C. For an agent registered only for this setup, run `./config.sh remove` from its directory. The supplied bootstrap YAML uses your named pool. Moving bootstrap to a Microsoft-hosted agent would require changing the YAML and enrollment checks and supplying a separate supported administrator login for each service on the fresh agent.

A native Apple silicon Mac ran the unchanged bootstrap preview as an Azure DevOps agent. During the original installation, an Ubuntu container accepted the job, then a helper on the Mac verified the run and commit and executed the administrative Python on the Mac. The DCM deployment and smoke jobs ran separately on Microsoft-hosted Ubuntu 26.04. Their YAML selects `ubuntu-latest`, so the image version can change.

## Verify, plan and deploy

Open **Pipelines → All → your folder → snow-adf-deploy → Run pipeline**. Select branch `main`. Keep `agentPool=hosted` for Microsoft-hosted Ubuntu, or enter the name of an ordinary private Linux pool. Submit these runs in order. Check the source commit on each run. If `main` advances after you review the plan, review a new plan for the commit you will deploy.

| `mode` | What to check in the job log |
| --- | --- |
| `verify` | The federated release identity reaches the intended Snowflake account and validates the DCM project owner. |
| `plan` | Review the proposed procedure and role-grant changes. Confirm the database and procedure signatures match the installation. |
| `deploy` | The job computes its own plan for its checked-out commit, applies changes if needed, verifies the private worker's privileges and reports **Verified zero DCM drift**. |

## Check a run as a production caller

Give the application team the database, warehouse, factory coordinates, and the caller role name. Have the Snowflake access administrator apply the following grant through your normal Azure DevOps access-management pipeline. Replace `<APPLICATION_ROLE>` with the existing Snowflake role assigned to the intended callers. When the installation database has a different name, use its `<DATABASE>_CALLER` role.

```sql
GRANT ROLE SNOW_ADF_CALLER TO ROLE <APPLICATION_ROLE>;
```

To test the handoff, open **Data Factory Studio → Monitor → Pipeline runs** and copy a run ID from the selected factory. An operator can supply the ID if the caller has only Snowflake access. In a Snowflake worksheet signed in as the application user, substitute your values and read that run. If the factory has no run history, the deployed procedures are ready for the first authorized workload.

```sql
USE ROLE <APPLICATION_ROLE>;
USE SECONDARY ROLES NONE;
USE WAREHOUSE <EXISTING_WAREHOUSE>;

CALL SNOW_ADF.API.GET_PIPELINE_RUN(
  '<subscription ID>', '<resource group>', '<factory name>', '<known run ID>'
);
```

Check that `runId`, `pipelineName` and `status` match Monitor. The caller role includes use of the warehouse, database, schema and the two public procedures. The runtime identity's Azure permission covers pipelines in the selected factory. [Procedure signatures and return values](../reference/procedures.md)

### Verify the same run in Azure Pipelines

For automated end-to-end verification, choose an existing `Succeeded` or `Failed` run from that factory. Open **Pipelines → your folder → snow-adf-smoke → Run pipeline** on `main`. Set these four inputs for the run you already inspected.

| Input | Value |
| --- | --- |
| `pipelineName` | Exact published pipeline name from Monitor. |
| `runId` | Existing ADF run UUID from Monitor. |
| `parametersJson` | Leave the default `none`. |
| `expectedStatus` | Observed terminal status, either `Succeeded` or `Failed`. |

Queue the smoke job. It calls only `GET_PIPELINE_RUN` and verifies the returned pipeline, UUID and terminal status. A green Azure DevOps job confirms the existing-run lookup, including when you expected an ADF failure. This completes the installation check.

## Optional exercise — start one authorized test run

Choose a published pipeline you are authorized to run. Azure DevOps runtime parameters are visible to people with access to the run. Supply non-secret values in `parametersJson` and have the target pipeline retrieve any credentials through its existing secret mechanism. [Azure Pipelines runtime parameters](https://learn.microsoft.com/en-us/azure/devops/pipelines/process/runtime-parameters?view=azure-devops)

Open **snow-adf-smoke → Run pipeline**, select `main`, enter its exact `pipelineName`, leave `runId=none`, and select the terminal `expectedStatus`. Enter a JSON object matching the target's declared parameters. For example, a pipeline with an array parameter called `filenames` can accept the following object.

```json
{"filenames": ["incoming/orders.csv", "incoming/returns.csv"]}
```

Queue once. The log shows the accepted run ID and its terminal status. Compare that same ID in Data Factory Monitor. If the start returns no confirmed run ID, inspect Monitor before starting again. [Trace the identity behind a status lookup](snowflake-wif.md)
