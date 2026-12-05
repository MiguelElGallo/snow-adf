# How federation connects Snowflake and Data Factory

Azure DevOps releases code **into Snowflake**. Later, Snowflake calls **out to Azure** when a user starts or checks an ADF pipeline. Each direction has its own user-assigned managed identity (UAMI), trust relationship and destination. The deployment identity can publish the procedures. The runtime identity can start and inspect runs in the selected factory.

[![Azure DevOps signs in to Snowflake with the CI identity. The public Snowflake procedures call a private Python worker that exchanges a Snowflake assertion with Entra and uses the runtime identity to call Data Factory.](../assets/federated-adf.png)](../assets/federated-adf.png)

## How Azure DevOps signs in to Snowflake

1. The release job uses the Azure Resource Manager service connection `sc-snow-adf-deploy`. The job requests a short-lived assertion for that connection. A federated identity credential (FIC) on the **CI** managed identity trusts the issuer and exact subject returned by Azure DevOps for that connection.
2. The Snowflake driver uses Azure workload identity federation to obtain an Entra token for Snowflake. The published Snowflake enterprise application has application ID `fd3f753b-eed3-462c-b6a7-a4b5bb650aad`. The bootstrap can establish its service principal in the tenant.
3. Snowflake matches the Entra tenant issuer and the CI identity's **principal ID** to its `TYPE=SERVICE` user, `<DATABASE>_CI`. The release selects `<DATABASE>_OWNER` for the DCM plan and deployment. The smoke test selects `<DATABASE>_CALLER` and disables secondary roles to exercise the customer-facing API. [Snowflake inbound workload identity federation](https://docs.snowflake.com/en/user-guide/workload-identity-federation) · [Microsoft service connections with workload identity federation](https://learn.microsoft.com/en-us/azure/devops/pipelines/release/configure-workload-identity?view=azure-devops)

Azure grants the CI identity Reader on its own managed-identity resource. A CI job with the Snowflake caller role can still request an ADF run through the public procedures. The runtime identity authorizes that Azure operation. Control who can change and release the owner-rights procedure code on `main`.

## How a Snowflake call reaches an existing factory

1. A caller invokes one of the two public Python stored procedures, `TRIGGER_PIPELINE` or `GET_PIPELINE_RUN`. Both execute using the owner's privileges. The caller needs permission to invoke the public procedure and use its database, schema and warehouse. [Procedure reference and role handoff](../reference/procedures.md)
2. The public procedure submits a fixed Snowpark `CALL` to `ADF_REQUEST`, a private **SECURE Python stored procedure**. Snowflake evaluates `SYSTEM$ISSUE_WORKLOAD_IDENTITY_FEDERATION_TOKEN` directly as the first argument of that call. The issuer uses the stable secret `<DATABASE>.API.ADF_IDENTITY` and sets the assertion audience to `api://AzureADTokenExchange`. Caller-supplied values are passed as separate bound arguments. Only the worker's ADF result is collected and returned. [Snowflake token issuer](https://docs.snowflake.com/en/sql-reference/functions/system_issue_workload_identity_federation_token) · [Public Python implementation](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/api.py)
3. The worker sends that assertion to the tenant's Entra token endpoint. The **runtime** managed identity's FIC requires an exact match for the Snowflake issuer, subject and audience. The request names the runtime identity's **client ID**, uses the OAuth client-credentials grant, and requests the scope `https://management.azure.com/.default`. Entra returns an ARM access token. [Microsoft client credentials with a federated assertion](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-client-creds-grant-flow#third-case-access-token-request-with-a-federated-credential)
4. The worker presents that access token to Azure Resource Manager (ARM). A start makes one `POST` to the factory pipeline's `createRun` action. A status lookup makes one `GET` for the run UUID. The custom Azure role grants `Microsoft.DataFactory/factories/pipelines/createrun/action` and `Microsoft.DataFactory/factories/pipelineruns/read` at the designated factory. Changing the resource names in a SQL call still leaves Azure RBAC in force. [Azure role definition](https://github.com/MiguelElGallo/snow-adf/blob/main/infra/runtime-role.json)

## Which values belong to each trust

| Value | Where it comes from | Where it is checked or used |
| --- | --- | --- |
| DevOps issuer and subject | The service connection's federation metadata | FIC on the CI identity |
| Entra issuer and CI principal ID | `https://login.microsoftonline.com/<tenant-id>/v2.0` and the CI identity's Azure object ID | Snowflake service user's `WORKLOAD_IDENTITY` |
| Runtime issuer and subject | `DESC SECRET <DATABASE>.API.ADF_IDENTITY` fields `workload_identity_federation_issuer` and `workload_identity_federation_subject` | FIC on the runtime identity |
| `api://AzureADTokenExchange` | Audience supplied to the Snowflake SQL issuer | Entra checks the assertion's `aud` against the runtime FIC |
| Runtime client ID and ARM scope | Runtime identity's application/client ID and `https://management.azure.com/.default` | Entra token request for ARM access |

Bootstrap uses `CREATE SECRET IF NOT EXISTS` to preserve the WIF secret across releases. Its subject identifies this Snowflake workload. After an intentional replacement, compare the issuer and subject from `DESC SECRET` with the runtime FIC. If either value differs, update the trust through the approved identity process and verify an existing run. [Snowflake outbound federation](https://docs.snowflake.com/en/user-guide/workload-identity-federation-outbound) · [Inspect or configure identity access](../how-to/identity-access.md)

## How the worker verifies Azure

The `<DATABASE>_OWNER` role has `USAGE` on the WIF secret for the SQL issuer and `USAGE` on the external access integration. The integration allows HTTPS to `login.microsoftonline.com:443` and `management.azure.com:443`. The worker receives its assertion as an internal call argument. Its external access integration needs only the network rule, and the worker has no `SECRETS` binding. [Egress and grants](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/bootstrap/egress.sql)

Host permission and certificate trust are separate checks. Python verifies Azure's certificate chain and hostname using an SSL context created with `ssl.create_default_context(cafile=certifi.where())`. Both HTTPS connections receive this context. A certificate failure can therefore occur before Entra has inspected a valid assertion. [Python TLS context](https://docs.python.org/3/library/ssl.html#ssl.create_default_context) · [Certificate troubleshooting](../how-to/troubleshoot.md#repair-certificate-verification)

The Power BI example demonstrates the same Snowflake-issuer and Entra exchange with a different Microsoft API. Here, all three procedures are Python and the worker targets ARM for classic Azure Data Factory. [Snowflake Secretless communication with PowerBI](https://medium.com/@miguelperedo/snowflake-secretless-communication-with-powerbi-337e38cd65b7) · [Power BI example source](https://github.com/MiguelElGallo/Snow_WIF_PBI)
