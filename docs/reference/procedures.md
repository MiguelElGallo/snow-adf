# Stored procedure reference

The installation exposes two owner-rights Python procedures in `<DATABASE>.API`. `TRIGGER_PIPELINE` starts one run of a published Azure Data Factory pipeline. `GET_PIPELINE_RUN` reads one run by UUID. Both return a Snowflake `VARIANT` containing a JSON object. The examples below use the default database `SNOW_ADF`. [Procedure definitions](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/sources/definitions/procedures.sql)

| Procedure | Required arguments, in order | Returns |
| --- | --- | --- |
| [`TRIGGER_PIPELINE`](#trigger_pipeline) | Subscription UUID, resource group, factory, published pipeline name, parameter object | An object containing the new run ID |
| [`GET_PIPELINE_RUN`](#get_pipeline_run) | Subscription UUID, resource group, factory, existing run UUID | One observation containing five run fields |

The caller supplies the Azure target on each call. The runtime principal’s Azure role assignments determine which factories it can reach. The standard installation grants it access on one factory. The Snowflake caller role can use both procedures. [Open a caller session](../how-to/call-a-pipeline.md#open-a-caller-session)

## Set the target once

Use the subscription UUID, resource group and resource name of the authorized factory. Keep these variables in the same worksheet session for either call below.

```sql
SET (adf_subscription_id, adf_resource_group, adf_factory) = (
  '<subscription UUID>', '<resource group>', '<factory name>'
);
```

## TRIGGER_PIPELINE

```text
TRIGGER_PIPELINE(subscription_id VARCHAR, resource_group VARCHAR,
                 data_factory_name VARCHAR, pipeline_name VARCHAR,
                 parameters OBJECT) RETURNS VARIANT
```

All five arguments are required. The fifth must be an `OBJECT`. Omitting it does not match the signature, and SQL `NULL` is rejected. The top-level keys of `parameters` are the published pipeline’s parameter names. Supply values of the types that pipeline declares. An array parameter named `filenames` takes an array of strings, even for one filename. For a pipeline that declares no parameters, pass `OBJECT_CONSTRUCT()`. [ADF create-run request body](https://learn.microsoft.com/en-us/rest/api/datafactory/pipelines/create-run?view=rest-datafactory-2018-06-01)

```sql
SET adf_pipeline = '<published pipeline name>';
CALL TRIGGER_PIPELINE(
  $adf_subscription_id, $adf_resource_group, $adf_factory, $adf_pipeline,
  OBJECT_CONSTRUCT('filenames', ARRAY_CONSTRUCT('incoming/June orders.csv', 'incoming/O''Brien.csv'))
);
```

Azure returns an object such as `{"runId":"11111111-2222-4333-8444-555555555555"}` when it accepts the request. Save that UUID to monitor the run. A timeout can happen after Azure accepts a start. Check the pipeline, parameters and submission time in **Data Factory Studio → Monitor → Pipeline runs** before submitting again. [Recover a run ID](../how-to/troubleshoot.md#recover-a-run-id-after-an-uncertain-start)

### Pass application data from Python

When filenames or other parameter values come from an application, pass them as data. This function takes an open Snowflake Python Connector connection configured with the installation’s caller role, warehouse, database and `API` schema. It serializes the supplied dictionary as JSON and lets the connector bind all five arguments. `PARSE_JSON` converts the final bound string to the `OBJECT` expected by the procedure. [Python Connector parameter binding](https://docs.snowflake.com/en/developer-guide/python-connector/python-connector-example#binding-data)

```python
import json


def start_pipeline(
    connection, subscription, resource_group, factory, pipeline, parameters
):
    payload = json.dumps(parameters, ensure_ascii=False, allow_nan=False)
    with connection.cursor() as cursor:
        cursor.execute("USE SECONDARY ROLES NONE")
        cursor.execute(
            "CALL TRIGGER_PIPELINE(%s, %s, %s, %s, PARSE_JSON(%s)::OBJECT)",
            (subscription, resource_group, factory, pipeline, payload),
        )
        value = cursor.fetchone()[0]
    result = json.loads(value) if isinstance(value, str) else value
    return result["runId"]
```

For example, `parameters = {"filenames": ["inbox/résumé 1.csv", "archive/O'Brien.csv"]}` passes two independent filenames. Spaces, quotes and Unicode characters stay in their strings. Include any other required parameters alongside `filenames` at the top level, using the pipeline’s declared names. [Public Python handler](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/api.py)

**Decimal precision.** A high-precision JSON number nested in an `OBJECT` can lose digits when Snowflake passes it to Python. If every digit matters, declare that ADF parameter as a string and supply it as a JSON string, such as `{"amount":"9876543210.000000000123456789"}`. The receiving pipeline can convert it to its required decimal type. [Snowflake SQL and Python type mappings](https://docs.snowflake.com/en/developer-guide/udf-stored-procedure-data-type-mapping#sql-python-data-type-mappings)

## GET_PIPELINE_RUN

```text
GET_PIPELINE_RUN(subscription_id VARCHAR, resource_group VARCHAR,
                 data_factory_name VARCHAR, run_id VARCHAR) RETURNS VARIANT
```

All four arguments are required. Supply the UUID returned by `TRIGGER_PIPELINE` or an existing run UUID from Data Factory Monitor. You can use this call independently of the start procedure. Each call obtains the current status once.

```sql
SET adf_run_id = '<existing ADF run UUID>';
CALL GET_PIPELINE_RUN(
  $adf_subscription_id, $adf_resource_group, $adf_factory, $adf_run_id
);
```

| Returned field | Meaning |
| --- | --- |
| `runId` | Azure’s UUID for this run. Use the same ID for subsequent lookups. |
| `pipelineName` | The published pipeline that ran. |
| `status` | The current ADF state. The smoke job treats `Queued`, `InProgress` and `Canceling` as pending, and `Succeeded`, `Failed` and `Cancelled` as terminal. |
| `runStart`, `runEnd` | Timestamp strings from Azure. A missing timestamp is returned as JSON `null`. |

A successful lookup can return `Failed` or `Cancelled` because `status` describes the ADF pipeline. Run activity details and diagnostics are available in Data Factory Monitor. [ADF run response](https://learn.microsoft.com/en-us/rest/api/datafactory/pipeline-runs/get?view=rest-datafactory-2018-06-01) · [Follow a status lookup through federation](../tutorials/snowflake-wif.md)

## Give an existing role permission to call the API

A Snowflake access administrator grants `<DATABASE>_CALLER` to an existing account role assigned to the application or its users. Substitute your installation database and application role. This grant allows members to start pipelines and read runs in the factory through the public procedures.

```sql
USE ROLE SECURITYADMIN;
GRANT ROLE SNOW_ADF_CALLER TO ROLE ANALYTICS_OPERATOR;
```

In the caller’s worksheet, select the assigned role and the warehouse configured at installation. Replace `ANALYTICS_WH` with its name. For a different installation database, substitute its name in `USE SCHEMA` and its `<DATABASE>_CALLER` role in the check.

```sql
USE ROLE ANALYTICS_OPERATOR;
USE SECONDARY ROLES NONE;
USE WAREHOUSE ANALYTICS_WH;
USE SCHEMA SNOW_ADF.API;
SELECT CURRENT_ROLE(), CURRENT_WAREHOUSE(), CURRENT_DATABASE(), CURRENT_SCHEMA(),
       IS_ROLE_IN_SESSION('SNOW_ADF_CALLER') AS HAS_CALLER_ROLE;
```

The row should show your assigned role, installation warehouse, database, schema `API` and `TRUE`. The caller inherits `USAGE` on the warehouse, database, schema and both public procedures. The procedure owner holds `USAGE` on the WIF secret and the external access integration. Only the owner holds a direct grant on the private `ADF_REQUEST` procedure. [Snowflake role hierarchy check](https://docs.snowflake.com/en/sql-reference/functions/is_role_in_session) · [Owner-rights procedures](https://docs.snowflake.com/en/developer-guide/stored-procedure/stored-procedures-rights)

## How a call reaches Data Factory

[![TRIGGER_PIPELINE takes a pipeline name and parameter object. GET_PIPELINE_RUN takes an existing run ID. Each public procedure passes a Snowflake assertion and the inputs to ADF_REQUEST. The worker exchanges the assertion with Entra, sends a POST or GET to Azure Resource Manager and returns a run ID or five status fields to the SQL caller.](../assets/procedure-calls.png)](../assets/procedure-calls.png)

Both procedures take the subscription ID, resource group and factory name. Follow the left path to start a run or the right path to read one. Select the diagram to open it at full resolution. [Download the PNG](../assets/procedure-calls.png) · [Trace the federation exchange](../tutorials/snowflake-wif.md)
