# snow-adf

Start an existing classic Azure Data Factory pipeline from Snowflake SQL. Pass its parameters to `TRIGGER_PIPELINE`, save the returned `runId`, and call `GET_PIPELINE_RUN` to check the outcome. Both public procedures run Python in Snowflake.

| If you want to… | Start here |
| --- | --- |
| **Deploy the procedures** | [Configure the installation, deploy with Azure DevOps and make your first SQL calls](docs/tutorials/deploy-and-run.md) |
| **Learn workload identity federation (WIF)** | [Read an existing run, then follow Snowflake’s assertion through Microsoft Entra ID to Azure Resource Manager](docs/tutorials/snowflake-wif.md) |

From the reviewed checkout, see the setup steps with this command.

```bash
uv run scripts/setup.py overview
```

Each administrator performs their part of setup from a Mac or Linux workstation using their own service login. After setup, `snow-adf-deploy` uses Snowflake Database Change Management (DCM) to deploy the procedures. `snow-adf-smoke` checks them against an existing factory. Both Azure DevOps pipelines default to Microsoft-hosted Ubuntu. [Administrator instructions](docs/how-to/administrator-bootstrap.md) · [SQL reference](docs/reference/procedures.md) · [Documentation site](https://miguelelgallo.github.io/snow-adf/)
