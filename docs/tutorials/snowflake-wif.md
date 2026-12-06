# Call Azure from Snowflake with workload identity federation

With Snow ADF already installed, use your Snowflake login to look up a completed Azure Data Factory run. This exercise reads its status without starting another run. Then follow the request to see how a Python procedure in Snowflake obtains permission to read Azure. Your application needs a Snowflake connection. The installed procedures handle the Azure authentication. [Install the procedures](deploy-and-run.md)

## Read a run from a worksheet

Ask the Snowflake administrator for the installation database, warehouse and account role assigned to you. Ask a Data Factory operator for the subscription ID, resource group, factory name and a completed run UUID from **Data Factory Studio → Monitor → Pipeline runs**. Have the operator share the pipeline name and status so you can check your result.

Open a worksheet. Replace `ANALYTICS_OPERATOR` with your assigned role, which can inherit the installation's caller role. If you hold the caller role directly, select it. Replace the example database `SNOW_ADF` and the values in angle brackets with yours.

```sql
USE ROLE ANALYTICS_OPERATOR;
USE SECONDARY ROLES NONE;
SET wh = '<your warehouse>';
USE WAREHOUSE IDENTIFIER($wh);
USE SCHEMA SNOW_ADF.API;

SET (sub_id, rg, factory, known_run) = (
  '<subscription UUID>', '<resource group>', '<factory name>', '<existing run UUID>'
);
CALL GET_PIPELINE_RUN($sub_id, $rg, $factory, $known_run);
```

Here is an illustrative result. Your UUID, pipeline name and times will differ.

```json
{
  "runId": "11111111-2222-4333-8444-555555555555",
  "pipelineName": "CheckLandingFiles",
  "status": "Succeeded",
  "runStart": "2026-01-15T10:00:00Z",
  "runEnd": "2026-01-15T10:00:08Z"
}
```

Compare `runId`, `pipelineName` and `status` with the operator’s record. `runStart` and `runEnd` are timestamps from Azure. An active run can have a null `runEnd`. A `Failed` status means Azure accepted the status request and reported that the pipeline failed. Calling `GET_PIPELINE_RUN` again refreshes the observation. [Procedure reference](../reference/procedures.md)

## Follow the credentials behind that result

1. **Snowflake issues an assertion.** Your role can call `GET_PIPELINE_RUN`. Its handler runs with the procedure owner’s rights and calls the private worker, `ADF_REQUEST`. Inside that call, Snowflake uses `ADF_IDENTITY` to issue a short-lived signed statement called an *assertion*. [Public handler](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/api.py) · [Snowflake token issuer](https://docs.snowflake.com/en/sql-reference/functions/system_issue_workload_identity_federation_token)
2. **Microsoft Entra ID exchanges the assertion for a token.** The worker sends the assertion and the runtime identity’s client ID to Entra. The assertion names `api://AzureADTokenExchange` as its intended audience. The worker asks for the scope `https://management.azure.com/.default`, so Entra issues an access token for Azure Resource Manager (ARM) when the credential matches. [Entra token exchange](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-client-creds-grant-flow#third-case-access-token-request-with-a-federated-credential)
3. **ARM authorizes the read.** The worker presents that access token and requests your run ID. ARM checks whether the runtime identity has permission to read runs on the factory. The worker returns the five fields you saw in the worksheet. [ADF run lookup](https://learn.microsoft.com/en-us/rest/api/datafactory/pipeline-runs/get?view=rest-datafactory-2018-06-01)

Select the diagram to enlarge it. Follow the runtime path from the SQL caller to the factory.

[![The release job signs in to Snowflake. During a procedure call, the Snowflake worker exchanges an assertion with Entra and uses the resulting ARM token to call Data Factory.](../assets/federated-adf.png)](../assets/federated-adf.png)

To follow the parameters and return values through each Python procedure, open the [procedure call diagram](../reference/procedures.md#how-a-call-reaches-data-factory).

### Compare the issuer and subject

You can finish the worksheet exercise with your caller role. If you also want to see why Entra accepted the assertion, ask the administrators to compare the public trust values. The CLI example below uses a managed identity. For an app registration, use the runtime app’s **Federated credentials** screen for the Azure side of the comparison. [Runtime app credential](../how-to/use-app-registrations.md#configure-the-app-that-calls-data-factory)

The Snowflake administrator substitutes the installation database for `SNOW_ADF` and runs the following statement. It returns the issuer and subject without issuing a token.

```sql
DESC SECRET SNOW_ADF.API.ADF_IDENTITY
  ->> SELECT "workload_identity_federation_issuer" AS issuer,
             "workload_identity_federation_subject" AS subject
      FROM $1;
```

The Azure identity administrator sets the three shell variables to the target subscription, resource group and runtime managed identity name, then reads its federated identity credential.

```bash
az identity federated-credential show \
  --subscription "$ADF_SUBSCRIPTION_ID" \
  --resource-group "$ADF_RESOURCE_GROUP" \
  --identity-name "$ADF_RUNTIME_IDENTITY_NAME" \
  --name snowflake-runtime \
  --query '{issuer:issuer,subject:subject,audiences:audiences}' --output json
```

The two issuers and subjects should match exactly, including case and any trailing slash. The Azure audience list should contain just `api://AzureADTokenExchange`. The separate factory role assignment names the runtime identity’s *principal ID* and controls its Azure permissions. [Identity and access guide](../how-to/identity-access.md)

## Run the same lookup from Python

If you call Snowflake from an application, try the same read using Python. Install `snowflake-connector-python` in your Python environment. Use a named connection configured with your login, the same assigned role, warehouse, installation database and schema `API`. Replace `adf_caller` with its name. Enter the same four Azure values you used in the worksheet. [Named connections](https://docs.snowflake.com/en/developer-guide/python-connector/python-connector-connect#connecting-using-the-connectionstoml-file)

```python
import json

import snowflake.connector

target = tuple(
    input(f"{label}: ").strip()
    for label in ("Subscription ID", "Resource group", "Factory name", "Run ID")
)
with snowflake.connector.connect(connection_name="adf_caller") as connection:
    with connection.cursor() as cursor:
        cursor.execute("USE SECONDARY ROLES NONE")
        cursor.execute("CALL GET_PIPELINE_RUN(%s, %s, %s, %s)", target)
        value = cursor.fetchone()[0]
        run = json.loads(value) if isinstance(value, str) else value
        print(json.dumps(run, indent=2, ensure_ascii=False))
```

For a completed run, the UUID, pipeline name, status and timestamps should match your worksheet. The connector sends the SQL statement to Snowflake. The deployed worker makes both HTTPS connections and verifies the remote hostnames and certificates with its pinned `certifi` CA bundle. [How the worker verifies Azure](../explanation/federation.md#how-the-worker-verifies-azure)

## Optionally start a pipeline

To follow a new run, start a published pipeline once and pass its receipt to the same status lookup. The caller guide shows the empty parameter object and an example with two filenames. [Start a new run](../how-to/call-a-pipeline.md#start-a-new-run)
