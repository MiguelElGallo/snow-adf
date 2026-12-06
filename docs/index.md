# Run Azure Data Factory pipelines from Snowflake

Call a published pipeline in classic Azure Data Factory (ADF) from a Snowflake worksheet or application. `TRIGGER_PIPELINE` starts the pipeline and returns a run ID. `GET_PIPELINE_RUN` reads that run’s status. If a colleague gives you a run ID, you can go straight to the lookup.

## Choose your starting point

| Your situation | Start here |
| --- | --- |
| You have a Snowflake caller role and a factory to use. | [Start or check a pipeline from SQL](how-to/call-a-pipeline.md) |
| You are setting up Snow ADF for the first time. | [Deploy the procedures and verify your first run](tutorials/deploy-and-run.md) |
| Another administrator asked you to complete one setup step. | [Find your step, inputs and recipient](how-to/administrator-bootstrap.md) |
| You want to see how Snowflake gets permission to call Azure. | [Trace a status lookup through federation](tutorials/snowflake-wif.md) |

## Operate an installation

- **Identity and permissions.** The standard installer uses two user-assigned managed identities. A directory team can also configure two single-tenant app registrations. [Managed identity access](how-to/identity-access.md) · [App registration setup](how-to/use-app-registrations.md)
- **Azure DevOps.** Register the deploy and smoke pipelines in your private project and check the values the jobs use. [Register Azure Pipelines](how-to/enroll-pipelines.md) · [Installation settings](reference/settings.md)
- **SQL calls.** Look up the exact arguments and returned fields, or use a run ID, query ID or error message to find a failed step. [Stored procedure reference](reference/procedures.md) · [Troubleshooting](how-to/troubleshoot.md)

Azure DevOps signs in to Snowflake with the release identity. During a SQL call, the procedures use the runtime identity to reach Azure Resource Manager. Select the diagram to enlarge it. [How federation works](explanation/federation.md)

[![Azure DevOps deploys to Snowflake. At runtime the procedure exchanges a Snowflake assertion for an Azure token, calls Data Factory and returns the run ID or status.](assets/federated-adf.png)](assets/federated-adf.png)

[Source repository](https://github.com/MiguelElGallo/snow-adf) · [Publish the documentation](how-to/publish-docs.md)
