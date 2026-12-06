# Run Azure Data Factory pipelines from Snowflake

Use `TRIGGER_PIPELINE` to start a published pipeline in classic Azure Data Factory (ADF). Pass it the same JSON parameters it accepts in ADF. Use the returned `runId` with `GET_PIPELINE_RUN` to see which pipeline ran, when it ran, and how it finished.

## Choose your starting point

| Your goal | What you will do |
| --- | --- |
| **Deploy the tool** | Set up the two identities, deploy the Python procedures with Snowflake Database Change Management (DCM) in Azure DevOps, and make your first calls. You can install before the factory has any run history. [Deploy and verify](tutorials/deploy-and-run.md) |
| **Learn workload identity federation (WIF)** | With an existing installation and a known run ID, read a run from SQL and follow the exchange between Snowflake, Microsoft Entra ID and Azure Resource Manager. Your operator can supply the run ID and the public trust settings. [Learn Snowflake WIF](tutorials/snowflake-wif.md) |

[![The Azure DevOps release identity deploys Python procedures to Snowflake. At runtime a SQL call passes a pipeline’s parameters or a run ID. Snowflake exchanges its assertion with Entra for an ARM access token and returns the ADF run ID or status.](assets/federated-adf.png)](assets/federated-adf.png)

Azure DevOps signs in to Snowflake using the release identity. A procedure uses a separate runtime identity to call Azure. Your Snowflake user receives the run metadata. [How the two federated identities work](explanation/federation.md)

## Operate an installation

- [Complete your administrator setup step](how-to/administrator-bootstrap.md) or [look up the required identities and permissions](how-to/identity-access.md).
- [Use two Entra app registrations](how-to/use-app-registrations.md) for a directory-managed alternative.
- [Enroll the two Azure DevOps pipelines](how-to/enroll-pipelines.md) or [look up a configuration setting](reference/settings.md).
- [Check SQL arguments and return values](reference/procedures.md) or [diagnose a failed run](how-to/troubleshoot.md).

The repository contains the Python handlers, the DCM definitions and the Azure Pipelines YAML. Maintainers can publish these guides through a separate documentation pipeline. [Browse snow-adf on GitHub](https://github.com/MiguelElGallo/snow-adf) · [Publish the documentation](how-to/publish-docs.md)
