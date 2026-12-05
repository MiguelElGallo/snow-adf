# Deploy and verify the Snowflake procedures

Install two Python procedures in Snowflake and use one to look up an existing Azure Data Factory run. You will create three Azure DevOps pipeline definitions, review the access they need, and deploy with Snowflake Database Change Management (DCM). The factory and its named pipeline must already exist in Azure.

## Gather your starting values

| Where | What you need |
| --- | --- |
| Azure DevOps | A private project and Azure Repos Git repository, permission to enroll pipelines and their protected resources, and access to a Microsoft-hosted or ordinary Linux release agent. |
| Azure | The subscription, resource group and name of a classic Data Factory in Azure public cloud. In **Data Factory Studio → Monitor → Pipeline runs**, select a recent run with status `Succeeded` or `Failed`. Keep its pipeline name, run ID and status. |
| Snowflake | An account that supports external network access, an existing warehouse, and the name for the installation database. This tutorial uses the model's database name `SNOW_ADF`. |
| Operator workstation | Git, Azure CLI, Python 3.11 or later, and `uv`. Sign in to Azure DevOps with a Git credential helper authorized for the private repository. |
| Administrative agent | A Linux machine you control, Python 3.11 or later, Azure CLI and Snowflake CLI. Its agent OS user needs the Azure, Entra, DevOps and Snowflake bootstrap access. [Administrator permissions](../how-to/identity-access.md) · [Install uv](https://docs.astral.sh/uv/getting-started/installation/) |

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
4. Approve registration. In **Pipelines → All**, open the chosen folder. You should see `snow-adf-bootstrap`, `snow-adf-deploy` and `snow-adf-smoke`. In **Pipelines → Library**, the private `snow-adf` group now holds the installation values. All three YAML definitions load that group through `.ado/variables/runtime.yml`.

## Attach the administrative agent and preview

At the wizard's preview prompt, leave the terminal open. From **Organization settings → Agent pools → snow-adf-bootstrap → Agents → New agent**, download the Linux agent for the administrative machine. Extract it to a directory owned by the account that will run it. [Microsoft's Linux agent instructions](https://learn.microsoft.com/en-us/azure/devops/pipelines/agents/linux-agent?view=azure-devops)

In another terminal on that machine, as the agent OS user, select the target tenant and subscription. Choose a noninteractive Snowflake CLI connection whose current role is `ACCOUNTADMIN`. Set the connection name in the environment that starts the agent. Its credentials stay on the administrative host.

```bash
az login --tenant '<tenant ID>' --use-device-code
az account set --subscription '<subscription ID>'
export SNOW_ADF_ADMIN_CONNECTION='<administrative Snowflake CLI connection name>'
snow sql --connection "$SNOW_ADF_ADMIN_CONNECTION" \
  -q 'SELECT CURRENT_ORGANIZATION_NAME(), CURRENT_ACCOUNT_NAME(), CURRENT_ROLE();'
```

Confirm the Snowflake account and role in the result. From the extracted agent directory, register with the private organization and select the dedicated pool. Complete the interactive registration using your organization's permitted method.

```bash
./config.sh --url 'https://dev.azure.com/<organization>' --pool snow-adf-bootstrap
./run.sh
```

Wait for the agent to appear **Online** in the pool. Return to the wizard, approve the read-only preview, and recheck when prompted. The wizard prints a run link. Open **Jobs → Bootstrap**, review its read-only inventory and proposed commands, and confirm the run succeeded. Then choose `complete` and approve applying the changes. Both jobs use the same reviewed private commit. The completed bootstrap establishes the two managed identities and trusts, factory-scoped access, release service connection, Snowflake roles, DCM project and external access integration. [Identity and access details](../how-to/identity-access.md)

After both administrative runs finish, stop the foreground agent with Ctrl+C. For an agent registered only for this setup, run `./config.sh remove` from its directory to retire its registration. Subsequent releases use the ordinary Linux pool.

## Verify, plan and deploy

Open **Pipelines → All → your folder → snow-adf-deploy → Run pipeline**. Select branch `main` and keep `agentPool=hosted` if you use Microsoft-hosted Ubuntu. Submit the following runs in order, waiting for each to finish.

| `mode` | What to check in the job log |
| --- | --- |
| `verify` | The federated release identity reaches the intended Snowflake account and validates the DCM project owner. |
| `plan` | Review the proposed procedure and role-grant changes. Confirm the database and procedure signatures match the installation. |
| `deploy` | DCM applies the checked plan, checks the private worker's ownership and reports **Verified zero DCM drift**. |

## Check a run as a production caller

Give the application team the database, warehouse, factory coordinates, and the caller role name. Have the Snowflake access administrator apply the following grant through your normal Azure DevOps access-management pipeline. Replace `<APPLICATION_ROLE>` with the existing Snowflake role assigned to the intended callers. When the installation database has a different name, use its `<DATABASE>_CALLER` role.

```sql
GRANT ROLE SNOW_ADF_CALLER TO ROLE <APPLICATION_ROLE>;
```

In a Snowflake worksheet signed in as an application user who holds that role, substitute your values and read the run you saved in Data Factory Monitor.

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

Open **Pipelines → your folder → snow-adf-smoke → Run pipeline** on `main`. Set these four inputs for the completed run you already inspected.

| Input | Value |
| --- | --- |
| `pipelineName` | Exact published pipeline name from Monitor. |
| `runId` | Existing ADF run UUID from Monitor. |
| `parametersJson` | Leave the default `none`. |
| `expectedStatus` | Observed terminal status, either `Succeeded` or `Failed`. |

Queue the smoke job. It calls only `GET_PIPELINE_RUN` and verifies the returned pipeline, UUID and terminal status. A green Azure DevOps job confirms the existing-run lookup, including when you expected an ADF failure. This completes the installation check.

## Optional exercise — start one authorized test run

Choose a pipeline you are authorized to run, with safe test inputs. Open **snow-adf-smoke → Run pipeline**, select `main`, enter its exact `pipelineName`, leave `runId=none`, and select the terminal `expectedStatus`. In `parametersJson`, enter a JSON object matching the pipeline's declared parameters. For example, a pipeline with an array parameter called `filenames` can accept the following object.

```json
{"filenames": ["incoming/orders.csv", "incoming/returns.csv"]}
```

Queue once. The log shows the accepted run ID and its terminal status. Compare that same ID in Data Factory Monitor. If the start returns no confirmed run ID, inspect Monitor before starting again. [Trace the identity behind a status lookup](snowflake-wif.md)
