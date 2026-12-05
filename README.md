# snow-adf

Start a pipeline in an existing Azure Data Factory from Snowflake SQL. Pass the pipeline its usual parameters as a JSON object. Snowflake returns a run ID you can use to check progress and read the outcome.

| What do you want to do? | Start here |
| --- | --- |
| Install the procedures through Azure DevOps and Snowflake Database Change Management (DCM) | [Deploy and run the tool](https://miguelelgallo.github.io/snow-adf/tutorials/deploy-and-run/) |
| Learn how Python inside Snowflake calls Azure with workload identity federation (WIF) | [Follow a real run through the token exchange](https://miguelelgallo.github.io/snow-adf/tutorials/snowflake-wif/) |
| Set permissions or look up a SQL signature | [Identity setup](https://miguelelgallo.github.io/snow-adf/how-to/identity-access/) · [Procedure reference](https://miguelelgallo.github.io/snow-adf/reference/procedures/) |

Start the guided setup from the root of your private Azure Repos checkout.

```bash
uv run scripts/setup.py
```

The guide walks you through the prerequisites and the preview before you apply changes. Azure DevOps uses one federated identity to deploy the procedures. The running procedures use a second identity with permission to start and read runs in the selected factory. [Read the documentation](https://miguelelgallo.github.io/snow-adf/).
