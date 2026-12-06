# snow-adf

Start an existing classic Azure Data Factory pipeline from Snowflake SQL. Pass its parameters to `TRIGGER_PIPELINE`, save the returned `runId`, and call `GET_PIPELINE_RUN` to check the outcome. Both public procedures run Python in Snowflake.

| If you want to… | Start here |
| --- | --- |
| **Deploy the procedures** | [Configure the installation, deploy with Azure DevOps and make your first SQL calls](https://miguelelgallo.github.io/snow-adf/tutorials/deploy-and-run/) |
| **Learn workload identity federation (WIF)** | [Read an existing run, then follow Snowflake’s assertion through Microsoft Entra ID to Azure Resource Manager](https://miguelelgallo.github.io/snow-adf/tutorials/snowflake-wif/) |

The standard installer uses two user-assigned managed identities. Teams that manage credentials on directory applications can follow the [tested app-registration setup](https://miguelelgallo.github.io/snow-adf/how-to/use-app-registrations/).

From the reviewed checkout, see the setup steps with this command.

```bash
uv run scripts/setup.py overview
```

Each administrator performs their part of setup from a Mac or Linux workstation using their own service login. After setup, `snow-adf-deploy` uses Snowflake Database Change Management (DCM) to deploy the procedures. `snow-adf-smoke` checks them against an existing factory. Both Azure DevOps pipelines default to Microsoft-hosted Ubuntu. [Administrator instructions](https://miguelelgallo.github.io/snow-adf/how-to/administrator-bootstrap/) · [SQL reference](https://miguelelgallo.github.io/snow-adf/reference/procedures/) · [Documentation site](https://miguelelgallo.github.io/snow-adf/)
