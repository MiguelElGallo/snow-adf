# Stored procedure reference

Call `TRIGGER_PIPELINE` to submit one run of a published Azure Data Factory pipeline. Save the returned `runId`. Call `GET_PIPELINE_RUN` with that ID whenever you need its current status. Both are owner-rights Python procedures in the installation's `API` schema. The examples use the default database `SNOW_ADF`. [Procedure definitions](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/sources/definitions/procedures.sql)

## Give an existing role permission to call the API

A Snowflake role administrator can apply this statement through your approved access-management pipeline. Replace `ANALYTICS_OPERATOR` with an **existing account role** assigned to the people or application that should operate this factory. Members inherit permission to start its pipelines and read its pipeline runs through Snowflake.

```sql
USE ROLE SECURITYADMIN;
GRANT ROLE SNOW_ADF_CALLER TO ROLE ANALYTICS_OPERATOR;
```

In the caller's worksheet, select that role and the warehouse configured at installation. Replace `ANALYTICS_WH` with its actual name. If you chose a different database, the caller role is named `<DATABASE>_CALLER`.

```sql
USE ROLE ANALYTICS_OPERATOR;
USE SECONDARY ROLES NONE;
USE WAREHOUSE ANALYTICS_WH;
USE SCHEMA SNOW_ADF.API;
SELECT CURRENT_ROLE(), CURRENT_WAREHOUSE(), CURRENT_DATABASE(), CURRENT_SCHEMA(),
       IS_ROLE_IN_SESSION('SNOW_ADF_CALLER') AS HAS_CALLER_ROLE;
```

The final query should show your assigned role, the configured warehouse, the product database, `API` and `TRUE`. For another installation database, substitute its caller-role name in `IS_ROLE_IN_SESSION` as well. With secondary roles disabled, this checks the active role's own hierarchy. Confirm the application user's actual access with the existing-run lookup below. [Snowflake role hierarchy check](https://docs.snowflake.com/en/sql-reference/functions/is_role_in_session)

The caller role has warehouse, database and schema `USAGE`, plus `USAGE` on both public procedures. The procedure owner holds `USAGE` on the WIF secret and external access integration. The live acceptance check used the installed caller role. A separate check found that `SYSADMIN` inherited both the owner and caller roles. [Snowflake owner-rights procedures](https://docs.snowflake.com/en/developer-guide/stored-procedure/stored-procedures-rights)

## Set the target once

Replace the four values with the target from your installation and an existing published pipeline in that factory. The subscription ID is an Azure subscription UUID. A factory name is the Azure resource name.

```sql
SET adf_subscription_id = '<subscription UUID>';
SET adf_resource_group = '<resource group>';
SET adf_factory = '<factory name>';
SET adf_pipeline = '<published pipeline name>';
```

## TRIGGER_PIPELINE

```sql
TRIGGER_PIPELINE(
  subscription_id VARCHAR, resource_group VARCHAR, data_factory_name VARCHAR,
  pipeline_name VARCHAR, parameters OBJECT
) RETURNS VARIANT
```

The JSON object's **top-level keys are the existing pipeline's parameter names**. This example starts a run of a pipeline that declares an array parameter named `filenames`. Use a one-element array to pass one filename. For a pipeline that accepts no parameters, use `OBJECT_CONSTRUCT()`. You can include strings, numbers, booleans, arrays and nested objects as the target pipeline expects. [ADF create-run request body](https://learn.microsoft.com/en-us/rest/api/datafactory/pipelines/create-run?view=rest-datafactory-2018-06-01)

To preserve every decimal digit, pass the value as a quoted JSON string to an ADF parameter declared as a string. In a warehouse-local test, the Python handler preserved `1.25`. The unquoted value `123456789012345678.123456789012345678` arrived as a Python integer and the round trip yielded `123456789012345680`. Quoting the same value preserved every digit. [Snowflake SQL and Python type mappings](https://docs.snowflake.com/en/developer-guide/udf-stored-procedure-data-type-mapping#sql-python-data-type-mappings)

```sql
CALL TRIGGER_PIPELINE(
  $adf_subscription_id, $adf_resource_group, $adf_factory, $adf_pipeline,
  PARSE_JSON('{"filenames":["incoming/orders-01.csv","incoming/orders-02.csv"]}')::OBJECT
);
```

Execute this statement once for the intended run. On acceptance, Azure returns a receipt in this shape. Save the UUID from your own result.

```json
{"runId":"<ADF run UUID>"}
```

The receipt confirms submission. The pipeline can subsequently succeed, fail, or be cancelled. If the connection closes before you receive a receipt, check Data Factory Monitor for the submitted pipeline and time before considering a new start. [Resolve an uncertain start](../how-to/troubleshoot.md#recover-a-run-id-after-an-uncertain-start)

## GET_PIPELINE_RUN

```sql
GET_PIPELINE_RUN(
  subscription_id VARCHAR, resource_group VARCHAR, data_factory_name VARCHAR,
  run_id VARCHAR
) RETURNS VARIANT
```

Use the UUID from the receipt or from **Data Factory Studio → Monitor → Pipeline runs**. You can run this example independently with any existing run ID in the authorized factory.

```sql
SET adf_run_id = '<existing ADF run UUID>';
CALL GET_PIPELINE_RUN(
  $adf_subscription_id, $adf_resource_group, $adf_factory, $adf_run_id
);
```

Each call makes one observation. This example illustrates a queued run. The acceptance checks observed completed runs with `Succeeded` and `Failed`. [ADF get-run response](https://learn.microsoft.com/en-us/rest/api/datafactory/pipeline-runs/get?view=rest-datafactory-2018-06-01)

```json
{
  "runId": "<ADF run UUID>",
  "pipelineName": "LoadFiles",
  "status": "Queued",
  "runStart": null,
  "runEnd": null
}
```

| Field | Meaning |
| --- | --- |
| `runId` | Azure's UUID for this run. Use the same ID for later observations. |
| `pipelineName` | Name of the pipeline that ran. |
| `status` | ADF's current status. The smoke pipeline recognizes `Queued`, `InProgress` and `Canceling` as pending, and `Succeeded`, `Failed` and `Cancelled` as terminal. |
| `runStart`, `runEnd` | Timestamp strings supplied by Azure. A missing timestamp is returned as JSON `null`. |

The private `ADF_REQUEST` Python procedure performs the HTTPS operations for both public calls. Only the owner holds a direct grant on that worker. [How federation works](../explanation/federation.md)
