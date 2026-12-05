# snow-adf

Start a pipeline in an existing Azure Data Factory from Snowflake SQL. Pass the pipeline its usual parameters as a JSON object. Snowflake returns a run ID you can use to check progress and read the outcome.

| What do you want to do? | Start here |
| --- | --- |
| Install the procedures through Azure DevOps and Snowflake Database Change Management (DCM) | [Deploy and verify the tool](docs/tutorials/deploy-and-run.md) |
| Learn how Python inside Snowflake calls Azure with workload identity federation (WIF) | [Follow an existing run through the token exchange](docs/tutorials/snowflake-wif.md) |
| Set permissions or look up a SQL signature | [Identity setup](docs/how-to/identity-access.md) · [Procedure reference](docs/reference/procedures.md) |

Put the reviewed project on the default `main` branch of a repository in your private Azure DevOps project. From a local copy of that revision, start the guided setup.

```bash
uv run scripts/setup.py
```

The wizard asks before registering the project resources, queueing the read-only preview, and applying the proposed changes. An existing Mac or Linux host can run the self-hosted bootstrap agent. Routine deployments and smoke tests default to Microsoft-hosted Ubuntu. [Agent setup and tested configurations](docs/tutorials/deploy-and-run.md#attach-the-administrative-agent-and-preview)

Azure DevOps uses one federated identity to deploy the procedures. The running procedures use a second identity with permission to start and read runs in the selected factory. [Published documentation](https://miguelelgallo.github.io/snow-adf/)
