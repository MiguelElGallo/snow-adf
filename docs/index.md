# Run Azure Data Factory pipelines from Snowflake

Use a SQL call to start an existing pipeline in classic Azure Data Factory. Pass the same JSON parameters the pipeline already accepts. Keep the returned run ID and use a second call to see whether the run is queued, running, or finished.

## Choose your starting point

| Your goal | What you will do |
| --- | --- |
| **Deploy the tool** | Connect a private Azure DevOps project to Snowflake and an existing factory. Preview the changes and deploy the Python procedures with Snowflake Database Change Management (DCM). You can install before the factory has any run history. [Deploy and verify](tutorials/deploy-and-run.md) |
| **Learn workload identity federation** | On an existing installation, use your caller role and a known run ID to check a run from SQL. Follow the request through Snowflake, Microsoft Entra ID, and Azure Resource Manager. Your operator can supply the run ID and the public trust settings used in the exercise. [Learn Snowflake WIF](tutorials/snowflake-wif.md) |

[![Azure DevOps deploys the procedures to Snowflake. A Snowflake procedure exchanges an assertion with Microsoft Entra ID, calls Azure Resource Manager with the resulting access token, and returns a Data Factory run ID or status.](assets/federated-adf.png)](assets/federated-adf.png)

The release identity can deploy the procedures. The runtime identity can start and read runs at the designated factory. The SQL caller receives run metadata. [Follow both trust relationships](explanation/federation.md).

## Operate an installation

- [Set up and verify identities and access](how-to/identity-access.md)
- [Register the three Azure DevOps pipelines](how-to/enroll-pipelines.md)
- [Diagnose a failed deployment or run](how-to/troubleshoot.md)
- [Look up installation settings](reference/settings.md)
- [Check procedure signatures and return values](reference/procedures.md)

The repository includes the Python handlers, DCM definitions, and Azure Pipelines YAML. [Browse snow-adf on GitHub](https://github.com/MiguelElGallo/snow-adf).
