# Call Azure from Snowflake with workload identity federation

Use your Snowflake login to check an existing Azure Data Factory run. Then follow the request to see how a Python procedure in Snowflake obtains permission to read Azure. Your application needs a Snowflake connection. The installed procedures handle the Azure authentication. [Install the procedures](deploy-and-run.md)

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

Compare `runId`, `pipelineName` and `status` with the operator’s record. `runStart` and `runEnd` are timestamps from Azure. An active run can have a null `runEnd`. A `Failed` status means Azure accepted the status request and reported that the pipeline failed. Calling `GET_PIPELINE_RUN` again refreshes the observation. [Procedure reference](../reference/procedures.md)

## Follow the credentials behind that result

1. **Your SQL call enters a public Python procedure.** Snowflake checks your permission to call `GET_PIPELINE_RUN`, then runs its Python handler with the procedure owner’s rights. The handler issues a fixed SQL `CALL` to the private Python procedure `ADF_REQUEST`. Snowflake evaluates `SYSTEM$ISSUE_WORKLOAD_IDENTITY_FEDERATION_TOKEN` inside that call, using the installation’s `ADF_IDENTITY` secret. Its result is a short-lived signed statement called an *assertion*. The worker receives it as an argument. [Public Python handler](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/api.py) · [Snowflake token issuer](https://docs.snowflake.com/en/sql-reference/functions/system_issue_workload_identity_federation_token)
2. **Microsoft Entra ID exchanges the assertion for an access token.** The worker sends the assertion and the runtime managed identity’s *client ID* to the tenant’s token endpoint. Entra validates the signature, issuer, subject and audience. The assertion’s audience is `api://AzureADTokenExchange`. The worker requests `https://management.azure.com/.default` as its scope, which asks for an access token for Azure Resource Manager (ARM). [Worker code](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/handler.py) · [Entra client credentials flow](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-client-creds-grant-flow#third-case-access-token-request-with-a-federated-credential)
3. **ARM checks the runtime identity’s permission on the factory.** The worker presents that access token in an HTTPS `GET` for the run UUID. Its Azure role permits reading pipeline runs on the designated factory. The worker selects the five run fields you saw and returns them through the public procedure to your worksheet. [Azure pipeline run GET](https://learn.microsoft.com/en-us/rest/api/datafactory/pipeline-runs/get?view=rest-datafactory-2018-06-01)

[![The release job signs in to Snowflake. During a procedure call, the Snowflake worker exchanges an assertion with Entra and uses the resulting ARM token to call Data Factory.](../assets/federated-adf.png)](../assets/federated-adf.png)

To follow the parameters and return values through each Python procedure, open the [procedure call diagram](../reference/procedures.md#how-a-call-reaches-data-factory).

### Compare the issuer and subject

The administrators can show you the public values on the two sides of the trust. The Snowflake administrator runs the following statement against the installation database. It returns the issuer and subject without issuing a token.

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

Install `snowflake-connector-python` in your Python environment. Use a named connection configured with your login, the same assigned role, warehouse, installation database and schema `API`. Replace `adf_caller` with its name. Enter the same four Azure values you used in the worksheet. [Named connections](https://docs.snowflake.com/en/developer-guide/python-connector/python-connector-connect#connecting-using-the-connectionstoml-file)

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

Choose a published pipeline you are authorized to start. This example assumes it declares an array parameter named `filenames`. Substitute its actual name and filenames, or use `OBJECT_CONSTRUCT()` for a pipeline with no parameters. `ARRAY_CONSTRUCT` keeps each filename as one string. A literal apostrophe is written as two single quotes in a SQL string.

```sql
SET pipeline_name = '<published pipeline name>';
CALL TRIGGER_PIPELINE(
  $sub_id, $rg, $factory, $pipeline_name,
  OBJECT_CONSTRUCT('filenames', ARRAY_CONSTRUCT('incoming/June orders.csv', 'incoming/O''Brien.csv'))
);
```

Submit the call once. Copy its `runId` into the status call to follow that specific run. If a timeout prevents you from receiving the UUID, use Monitor to find the submission before considering another start. [Start contract and parameter binding](../reference/procedures.md#trigger_pipeline)

The Power BI project uses an Entra app registration to exchange a Snowflake assertion for a Power BI token. [Compare app registrations and managed identities](../explanation/federation.md#could-an-app-registration-call-data-factory). [Power BI walkthrough](https://medium.com/@miguelperedo/snowflake-secretless-communication-with-powerbi-337e38cd65b7) · [Power BI example repository](https://github.com/MiguelElGallo/Snow_WIF_PBI)
