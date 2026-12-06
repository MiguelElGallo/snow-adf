# Deploy and verify the Snowflake procedures

Install Snow ADF with two user-assigned managed identities, deploy the stored procedures from Azure DevOps, then use a SQL worksheet to start a pipeline and check its run ID. By the end, you can match the run in your worksheet to the one in Data Factory Monitor.

If your directory team supplies app registrations, start with the manual setup guide and return here at **Deploy the procedures**. If the procedures are already installed, you can go directly to the caller guide. [Use Entra app registrations](../how-to/use-app-registrations.md) · [Start or check a pipeline from SQL](../how-to/call-a-pipeline.md)

## Gather the installation details

| Service | What you need |
| --- | --- |
| Azure | An existing classic Data Factory in Azure public cloud. Gather its subscription ID, resource group, factory name and Microsoft Entra tenant ID. For this exercise, ask the factory owner for a published pipeline you may start and its required parameters. A pipeline with no required parameters works with the example as written. |
| Azure DevOps | A private project, an Azure Repos Git repository with default branch `main`, and access to a Microsoft-hosted Ubuntu agent for the two release pipelines. An ordinary self-hosted Linux pool is also an option. |
| Snowflake | A paid account with external network access enabled, an existing warehouse, and the name to use for the installation database. The examples use the default `SNOW_ADF`. |

Each administrator runs their setup steps on a Mac or Linux workstation using their own service login. The setup command uses `uv`, which supplies Python and its YAML dependency. The two Azure DevOps pipelines run after the administrators finish. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) · [Permissions by administrator](../how-to/identity-access.md)

## Put the source on private `main`

Place the reviewed source, including `.ado/deploy.yml` and `.ado/smoke.yml`, at the root of your private Azure Repos repository. For an empty destination, the enrollment guide shows how to export the public checkout into private `main`. For a populated repository, import the files on a feature branch and merge them with the existing project. If the source is already on private `main`, continue from a local checkout of that revision. [Import into your private repository](../how-to/enroll-pipelines.md#put-the-product-on-private-main)

## Configure the installation

From the reviewed **private** checkout, compare the local commit with the remote `main` value. The two IDs should match. The installer asks for the complete 40-character private Azure Repos ID.

```bash
git rev-parse HEAD
git ls-remote origin refs/heads/main
uv run scripts/setup.py configure
```

Enter the factory, Snowflake account and warehouse. Give the release and runtime identities different names. Enter the tenant, private project, repository, commit and a dedicated Pipelines folder. The wizard shows the settings path before it writes the file. Share that file with the participating administrators through your private transfer channel. [Settings and file locations](../reference/settings.md)

Follow the administrator guide together. Each person previews their step, applies missing changes or verifies existing resources, then passes the resulting identifiers to the named recipient. The Azure DevOps administrator finishes with `finalize`. In **Pipelines → All**, your chosen folder should now contain `snow-adf-deploy` and `snow-adf-smoke`. [Run the administrator steps](../how-to/administrator-bootstrap.md) · [Check the enrollment](../how-to/enroll-pipelines.md)

## Deploy the procedures

Open **Pipelines → your folder → snow-adf-deploy → Run pipeline**. Select `main` and leave `agentPool` at `hosted` for Microsoft-hosted Ubuntu. Submit these three runs in order. Check that each uses the private commit you reviewed. If `main` advances, review the plan for the new commit before deploying it.

| `mode` | What you should see |
| --- | --- |
| `verify` | The release job checks the Snowflake account, service user, active owner role, project marker and project owner. |
| `plan` | Snowflake Database Change Management (DCM) lists changes to the two public procedures, their private worker and the two caller grants. On an up-to-date installation it can report no changes. |
| `deploy` | The job computes a plan for its checkout, applies any changes, and verifies the private worker's grants. Look for `Verified zero DCM drift.` |

Select either run-form screenshot on this page to enlarge it. The **Run pipeline** form opens with `plan` selected. For the first run in the table, select `verify`.

[![Deploy pipeline form on main with verify, plan and deploy actions and the hosted agent pool.](../assets/devops-deploy-pipeline.png){ width="470" loading="lazy" }](../assets/devops-deploy-pipeline.png)

## Start a pipeline and check its status

Ask a Snowflake role administrator to grant the installation's `<DATABASE>_CALLER` role to your application role or user. In a worksheet, select the assigned role and the configured warehouse. Replace the example role, database and values in angle brackets. Run the session and factory setup below for either path. If you already have a run to check, copy its ID from **Data Factory Studio → Monitor → Pipeline runs**, skip the start command, and use that ID in the status call. [Grant the caller role](../reference/procedures.md#give-an-existing-role-permission-to-call-the-api)

```sql
USE ROLE ANALYTICS_OPERATOR;
USE SECONDARY ROLES NONE;
SET wh = '<configured warehouse>';
USE WAREHOUSE IDENTIFIER($wh);
USE SCHEMA SNOW_ADF.API;
SET (sub_id, rg, factory) = ('<subscription UUID>', '<resource group>', '<factory name>');
```

For a pipeline with no required parameters, supply an empty object as the fifth argument. If your pipeline requires parameters, replace that argument with the object its owner supplied. For example, a pipeline with an array parameter named `filenames` can accept `OBJECT_CONSTRUCT('filenames', ARRAY_CONSTRUCT('incoming/orders.csv'))`. Run the following call **once**.

```sql
SET pipeline_name = '<published pipeline name>';
CALL TRIGGER_PIPELINE($sub_id, $rg, $factory, $pipeline_name, OBJECT_CONSTRUCT());
```

A receipt such as `{"runId":"11111111-2222-4333-8444-555555555555"}` means ADF accepted the start. In the same worksheet, replace the placeholder with the UUID from **your** receipt.

```sql
SET run_id = '<ADF run UUID>';
CALL GET_PIPELINE_RUN($sub_id, $rg, $factory, $run_id);
```

The result contains `runId`, `pipelineName`, `status`, `runStart` and `runEnd`. In **Data Factory Studio → Monitor → Pipeline runs**, find that UUID and compare the pipeline name and status with your worksheet. Repeat the status call to see progress. An active run can have a null `runEnd`. A `Failed` result means the lookup worked and ADF recorded a pipeline failure. If a start returns no run ID, locate the request in Monitor before submitting it again. [Resolve an uncertain start](../how-to/troubleshoot.md#recover-a-run-id-after-an-uncertain-start)

To verify the same completed run through Azure DevOps, queue `snow-adf-smoke` on `main`. Set `pipelineName` and `runId` to the observed values, leave `parametersJson` at `none`, and choose the matching `expectedStatus` of `Succeeded` or `Failed`. The job reads the existing run and compares its outcome. [Follow the credentials used for this call](snowflake-wif.md)

[![Smoke pipeline form with fields for the ADF pipeline name, start parameters or existing run ID, expected terminal status and agent pool.](../assets/devops-smoke-pipeline.png){ width="470" loading="lazy" }](../assets/devops-smoke-pipeline.png)
