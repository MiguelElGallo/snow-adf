# Call Azure from Snowflake with workload identity federation

You have a Data Factory run ID. Can you find out what happened to the run using only your Snowflake login? In this tutorial you will check its status, follow the credentials the saved Python procedure uses, and see which permissions Azure checks.

## Check an existing run

Ask your operator for the Snowflake database, caller role, warehouse, Azure subscription ID, resource group, factory name, and a recent run ID from **Data Factory Studio → Monitor → Pipeline runs**. This exercise reads that run. If the procedures have yet to be installed, start with the [deployment tutorial](deploy-and-run.md).

Open a SQL worksheet. Use the Snowflake account role assigned to your user, such as `ANALYTICS_OPERATOR`, that inherits the installation’s `SNOW_ADF_CALLER` role. A user granted the caller role directly can select it by name. Replace the example role, the default database `SNOW_ADF`, and the values in angle brackets with your own.

```sql
USE ROLE ANALYTICS_OPERATOR;
USE SECONDARY ROLES NONE;
SET wh = '<your warehouse>';
USE WAREHOUSE IDENTIFIER($wh);
USE SCHEMA SNOW_ADF.API;

SET (sub_id, rg, factory, known_run) = (
  '<subscription UUID>', '<resource group>', '<factory name>', '<recent run UUID>'
);
CALL GET_PIPELINE_RUN($sub_id, $rg, $factory, $known_run);
```

Look for the same `runId` and `pipelineName` as in Monitor. This example uses illustrative values for a completed run.

```json
{
  "runId": "00000000-0000-4000-8000-000000000001",
  "pipelineName": "example_import",
  "status": "Succeeded",
  "runStart": "2026-01-15T10:00:00Z",
  "runEnd": "2026-01-15T10:00:08Z"
}
```

A result with `status: "Failed"` also means your authenticated status lookup worked. It describes the outcome of the pipeline. An active run can have a null `runEnd`. Run the same `GET_PIPELINE_RUN` call again to refresh it. [Procedure reference](../reference/procedures.md).

## Follow your status request

1. **Snowflake checks your caller role.** It grants access to the public procedure. The procedure runs with its owner's rights. Inside the call, the owner can request a short-lived signed statement, called an *assertion*, using a Snowflake secret of type `WORKLOAD_IDENTITY_FEDERATION`.
2. **Microsoft Entra ID checks which workload signed in.** Snowflake signs the assertion. Entra validates its signature and checks its issuer, subject, and audience against the federated credential on the runtime managed identity. It returns an Azure Resource Manager (ARM) access token for that identity.
3. **ARM checks which operation the identity can perform.** The worker sends the access token with a `GET` request for your run. The role assignment on the factory permits reading pipeline runs. The worker returns the five fields you just saw. [Azure pipeline run GET](https://learn.microsoft.com/en-us/rest/api/datafactory/pipeline-runs/get?view=rest-datafactory-2018-06-01).

[![Azure DevOps deploys to Snowflake using its release identity. During a SQL call, Snowflake issues a runtime assertion, Entra exchanges it for an ARM access token, and ARM returns the Data Factory run ID or status.](../assets/federated-adf.png)](../assets/federated-adf.png)

### Trace the assertion and the access token

Open the public Python wrapper and find `WORKER_CALL`. It evaluates the following expression **inside** a SQL call to the private worker. Your worksheet receives only the worker's result. [Public wrapper](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/api.py).

```sql
SYSTEM$ISSUE_WORKLOAD_IDENTITY_FEDERATION_TOKEN(
  'SNOW_ADF.API.ADF_IDENTITY',
  '{"aud":"api://AzureADTokenExchange"}'
)
```

The `aud` value identifies **Entra's token exchange** as the intended recipient of the assertion. The worker supplies the assertion as `client_assertion`, together with the runtime identity's **client ID**, in a form posted to `https://login.microsoftonline.com/<tenant>/oauth2/v2.0/token`. These are the form fields from the Python implementation. [Private worker](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/handler.py).

```python
form = urlencode(
    {
        "client_id": RUNTIME_CLIENT_ID,
        "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
        "client_assertion": assertion,
        "grant_type": "client_credentials",
        "scope": "https://management.azure.com/.default",
    }
)
```

The `scope` identifies **Azure Resource Manager** as the API the worker wants to call. Entra returns an access token for ARM. The private worker sends this token in the `Authorization: Bearer` header to `management.azure.com`. The SQL caller receives only run metadata. [Snowflake’s outbound WIF guide](https://docs.snowflake.com/en/user-guide/workload-identity-federation-outbound) · [Microsoft’s client credentials flow](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-client-creds-grant-flow)

### Compare the public trust settings

Ask your operator to run these two read-only checks, or use the corresponding outputs from bootstrap. The operator runs the first with a Snowflake role that can describe the outbound secret.

```sql
DESC SECRET SNOW_ADF.API.ADF_IDENTITY
  ->> SELECT "workload_identity_federation_issuer" AS issuer,
             "workload_identity_federation_subject" AS subject
      FROM $1;
```

For the second, the operator sets the three shell variables to the installation's subscription ID, resource group, and runtime identity name and runs Azure CLI.

```bash
az identity federated-credential show \
  --subscription "$ADF_SUBSCRIPTION_ID" \
  --resource-group "$ADF_RESOURCE_GROUP" \
  --identity-name "$ADF_RUNTIME_IDENTITY_NAME" \
  --name snowflake-runtime \
  --query '{issuer:issuer,subject:subject,audiences:audiences}' --output json
```

Match the issuer and subject exactly, including case. The Azure audience list contains `api://AzureADTokenExchange`. Those three public values show why Entra accepts this Snowflake workload. The factory role assignment grants the runtime identity's **principal ID** permission to read runs and start pipelines. [Inspect identity assignments and access](../how-to/identity-access.md).

## Repeat the lookup from Python

Use your ordinary Snowflake Python Connector connection. Replace the example connection name `adf_caller` with a profile configured with the same assigned role, warehouse, database and schema `API`. Enter the same four Azure values you used in the worksheet. The client sends SQL to Snowflake and prints the run metadata. [Configure a named connection](https://docs.snowflake.com/en/developer-guide/python-connector/python-connector-connect).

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
        print(run["pipelineName"], run["status"], run["runId"])
```

Compare the output with your worksheet. The same run ID should appear in both. In the live check, this parameterized Python call ran under the installed caller role with secondary roles disabled. All five returned fields matched an independent ARM lookup of the same failed run.

The deployed procedure makes the two HTTPS requests. Its Python package list pins `certifi`, and its HTTP helper passes `ssl.create_default_context(cafile=certifi.where())` into `HTTPSConnection` for both Entra and ARM. That preserves certificate-chain and hostname verification. If the saved procedure reports `SSLCertVerificationError` with `verify_code=20` (“unable to get local issuer certificate”), check the deployed worker and rerun the status lookup using your assigned role. [Troubleshoot the saved procedure](../how-to/troubleshoot.md).

## Optionally start one authorized run

Choose a pipeline you have permission to start and confirm its parameters with its owner. Run the next call **once**. This example assumes the chosen pipeline accepts an array named `filenames`. Replace that object with the pipeline's actual contract. A pipeline with no parameters can take `OBJECT_CONSTRUCT()`.

```sql
SET pipeline_name = '<pipeline approved for this exercise>';
CALL TRIGGER_PIPELINE(
  $sub_id, $rg, $factory, $pipeline_name,
  PARSE_JSON('{"filenames":["sample-one.csv","sample-two.csv"]}')::OBJECT
);
```

Data Factory returns a new `runId` when it accepts the request. Paste that ID into the status call. If the start timed out before it returned an ID, check Data Factory Monitor before trying another start.

```sql
SET new_run = '<run UUID returned by TRIGGER_PIPELINE>';
CALL GET_PIPELINE_RUN($sub_id, $rg, $factory, $new_run);
```

The release pipeline uses a separate federated identity to authenticate **to Snowflake**. The release helper on the build agent writes the service connection’s short-lived assertion to a temporary file readable only by its operating-system user. The runtime exchange you just followed happens **from Snowflake** on each call. [Compare deployment and runtime federation](../explanation/federation.md).

For another use of Snowflake's SQL issuer, follow the Power BI example. Its worker exchanges a Snowflake assertion for a token scoped to the Power BI API. [Snowflake Secretless communication with PowerBI](https://medium.com/@miguelperedo/snowflake-secretless-communication-with-powerbi-337e38cd65b7). [Power BI example source](https://github.com/MiguelElGallo/Snow_WIF_PBI).
