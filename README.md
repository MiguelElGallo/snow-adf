# snow-adf

Start a published classic Azure Data Factory pipeline from Snowflake SQL, or check a run that already exists. `TRIGGER_PIPELINE` accepts the pipeline’s parameters and returns a run ID. `GET_PIPELINE_RUN` uses that ID to return the status and timestamps.

| What do you need to do? | Guide |
| --- | --- |
| Call an installed procedure from a worksheet | [Start or check a pipeline from SQL](https://miguelelgallo.github.io/snow-adf/how-to/call-a-pipeline/) |
| Install Snow ADF for the first time | [Deploy the procedures and verify your first run](https://miguelelgallo.github.io/snow-adf/tutorials/deploy-and-run/) |
| Complete your part of a managed-identity installation | [Find your administrator step and handoff](https://miguelelgallo.github.io/snow-adf/how-to/administrator-bootstrap/) |
| Use identities owned by your directory team | [Configure two Microsoft Entra app registrations](https://miguelelgallo.github.io/snow-adf/how-to/use-app-registrations/) |
| Understand how a SQL call gets access to Azure | [Trace an existing run lookup through federation](https://miguelelgallo.github.io/snow-adf/tutorials/snowflake-wif/) |

The standard setup uses two user-assigned managed identities. Azure DevOps uses the release identity to deploy the procedures. The running procedures use the runtime identity to call the factory. From a release checkout, you can list the setup steps and their owners without signing in to Azure or Snowflake.

```bash
uv run scripts/setup.py overview
```

[Documentation site](https://miguelelgallo.github.io/snow-adf/) · [SQL reference](https://miguelelgallo.github.io/snow-adf/reference/procedures/)
