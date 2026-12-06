# Deploy and verify the Snowflake procedures

Deploy two public Python stored procedures to Snowflake, then use them to start and check a pipeline in an existing classic Azure Data Factory (ADF). Azure DevOps deploys the procedures with Snowflake Database Change Management (DCM). Your application calls them using its usual Snowflake login.

## Gather the installation details

| Service | What you need |
| --- | --- |
| Azure | An existing classic Data Factory in Azure public cloud. Gather its subscription ID, resource group, factory name and Microsoft Entra tenant ID. To start a run, choose a published pipeline and ask its owner which parameters it accepts. |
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

Enter the factory and Snowflake settings, distinct names for the release and runtime identities, and the tenant and private Azure DevOps coordinates. Choose a dedicated Pipelines folder. Confirm saving the settings file and share it with the participating administrators through your private transfer channel. [Settings and file locations](../reference/settings.md)

Follow the administrator guide together. Each person previews their step, applies missing changes or verifies existing resources, then passes the resulting identifiers to the named recipient. The Azure DevOps administrator finishes with `finalize`. In **Pipelines → All**, your chosen folder should now contain `snow-adf-deploy` and `snow-adf-smoke`. [Run the administrator steps](../how-to/administrator-bootstrap.md) · [Check the enrollment](../how-to/enroll-pipelines.md)

## Deploy the procedures

Open **Pipelines → your folder → snow-adf-deploy → Run pipeline**. Select `main` and leave `agentPool` at `hosted` for Microsoft-hosted Ubuntu. Submit these three runs in order. Check that each uses the private commit you reviewed. If `main` advances, review the plan for the new commit before deploying it.

| `mode` | What you should see |
| --- | --- |
| `verify` | The release identity signs in to the expected Snowflake account and verifies ownership of the registered DCM project. |
| `plan` | DCM lists the changes to the procedures and caller grants. On an up-to-date installation it can report no changes. |
| `deploy` | The job computes a plan for its checkout, applies any changes, and verifies the private worker's grants. Look for `Verified zero DCM drift.` |

The **Run pipeline** form opens with `plan` selected. For the first run in the table, select `verify`.

[![Deploy pipeline form on main with verify, plan and deploy actions and the hosted agent pool.](../assets/devops-deploy-pipeline.png){ width="470" loading="lazy" }](../assets/devops-deploy-pipeline.png)

## Start a pipeline and check its status

A Snowflake role administrator grants the installation's `<DATABASE>_CALLER` role to your application role, or directly to your user. In a worksheet, select the granted role and the configured warehouse. Replace the example role, database and values in angle brackets. If you have an existing run you prefer to read, copy its ID from **Data Factory Studio → Monitor → Pipeline runs** and go straight to the status call. [Grant the caller role](../reference/procedures.md#give-an-existing-role-permission-to-call-the-api)

```sql
USE ROLE ANALYTICS_OPERATOR;
USE SECONDARY ROLES NONE;
SET wh = '<configured warehouse>';
USE WAREHOUSE IDENTIFIER($wh);
USE SCHEMA SNOW_ADF.API;
SET (sub_id, rg, factory) = ('<subscription UUID>', '<resource group>', '<factory name>');
```

For a new run, choose a pipeline you are authorized to start. The first four arguments identify the Azure destination and pipeline. The last argument is a Snowflake `OBJECT` containing **only the ADF pipeline's parameters**. This example assumes the pipeline accepts an array called `filenames`. Use one or more files, or use `OBJECT_CONSTRUCT()` for a pipeline with no parameters.

```sql
SET pipeline_name = '<published pipeline name>';
CALL TRIGGER_PIPELINE(
  $sub_id, $rg, $factory, $pipeline_name,
  PARSE_JSON('{"filenames":["incoming/orders.csv","incoming/returns.csv"]}')::OBJECT
);
```

Run the call once. ADF returns an object containing `runId` when it accepts the request. Copy that UUID, then check the run in the same worksheet.

```sql
SET run_id = '<ADF run UUID>';
CALL GET_PIPELINE_RUN($sub_id, $rg, $factory, $run_id);
```

The result contains `runId`, `pipelineName`, `status`, `runStart` and `runEnd`. Repeat the status call to see progress. An active run can have a null `runEnd`. A `Failed` result means the lookup worked and ADF recorded a pipeline failure. If a start returns no run ID, locate the request in Monitor before submitting it again. [Resolve an uncertain start](../how-to/troubleshoot.md#recover-a-run-id-after-an-uncertain-start)

To verify the same completed run through Azure DevOps, queue `snow-adf-smoke` on `main`. Set `pipelineName` and `runId` to the observed values, leave `parametersJson` at `none`, and choose the matching `expectedStatus` of `Succeeded` or `Failed`. The job reads the existing run and compares its outcome. [Follow the credentials used for this call](snowflake-wif.md)

[![Smoke pipeline form with fields for the ADF pipeline name, start parameters or existing run ID, expected terminal status and agent pool.](../assets/devops-smoke-pipeline.png){ width="470" loading="lazy" }](../assets/devops-smoke-pipeline.png)
