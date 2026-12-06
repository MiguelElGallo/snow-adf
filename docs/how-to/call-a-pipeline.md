# Start or check a pipeline from SQL

Use this guide when Snow ADF is already installed. You can look up an existing run, or start a published pipeline and follow the run you create. Each status call reads the current state once.

## Open a caller session

Ask your Snowflake administrator for the account role, warehouse and installation database. Ask the factory operator for the subscription UUID, resource group and factory name. To check a run, get its **Run ID** from **Data Factory Studio → Monitor → Pipeline runs**. To start one, get the published pipeline name and its required parameters.

In a Snowflake worksheet, replace the example role, warehouse and database with yours. Run the statements in the same session. With the default database, the last column should be `TRUE`. For another database, use its name in both `USE SCHEMA` and the role check. [Caller role grant](../reference/procedures.md#give-an-existing-role-permission-to-call-the-api)

```sql
USE ROLE ANALYTICS_OPERATOR;
USE SECONDARY ROLES NONE;
USE WAREHOUSE ANALYTICS_WH;
USE SCHEMA SNOW_ADF.API;
SELECT CURRENT_ROLE(), CURRENT_WAREHOUSE(), IS_ROLE_IN_SESSION('SNOW_ADF_CALLER');
```

Set the coordinates for your factory. Both procedures use these three values.

```sql
SET (sub_id, rg, factory) = ('<subscription UUID>', '<resource group>', '<factory name>');
```

## Check an existing run

Replace the placeholder with your run ID. This call reads the run without starting another one.

```sql
SET run_id = '<ADF run UUID>';
CALL GET_PIPELINE_RUN($sub_id, $rg, $factory, $run_id);
```

For example, a completed run might return this object. The values are illustrative.

```json
{
  "runId": "11111111-2222-4333-8444-555555555555",
  "pipelineName": "CheckLandingFiles",
  "status": "Succeeded",
  "runStart": "2026-01-15T10:00:00Z",
  "runEnd": "2026-01-15T10:00:08Z"
}
```

Match the ID and pipeline name with Monitor. If the run is still in progress, `runEnd` can be `null`. Repeat the status call for an update. If the result is `Failed`, open the run in Monitor and inspect its activities to find the failure.

## Start a new run

Choose the fifth argument **before submitting the call**. Use `OBJECT_CONSTRUCT()` for a pipeline with no required parameters. If your pipeline requires parameters, build the object with the names and types it declares. For example, an array named `filenames` can take two files.

```sql
OBJECT_CONSTRUCT('filenames', ARRAY_CONSTRUCT('incoming/orders.csv', 'incoming/returns.csv'))
```

Set the published pipeline name below. Replace the fifth argument if needed, then run the call **once**. Submitting it again can create another run.

```sql
SET pipeline_name = '<published pipeline name>';
CALL TRIGGER_PIPELINE($sub_id, $rg, $factory, $pipeline_name, OBJECT_CONSTRUCT());
```

An accepted start returns a receipt such as `{"runId":"11111111-2222-4333-8444-555555555555"}`. Copy the UUID from **your** receipt and use it in the status call above. If you lose the receipt, check Monitor for the submission before starting again. [Recover a run ID](troubleshoot.md#recover-a-run-id-after-an-uncertain-start) · [Procedure signatures and Python parameter binding](../reference/procedures.md)
