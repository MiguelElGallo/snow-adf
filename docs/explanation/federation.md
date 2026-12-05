# How federation connects Snowflake and Data Factory

When Azure DevOps deploys the Python procedures, it signs in **to Snowflake**. When an application calls one of those procedures, Snowflake authenticates **to Azure**. Each direction has its own user-assigned managed identity. The release identity can publish the code. The runtime identity can start pipelines and read runs in the designated factory.

[![The release job exchanges its assertion for access to Snowflake. The runtime worker exchanges a Snowflake assertion for access to Azure Resource Manager.](../assets/federated-adf.png)](../assets/federated-adf.png)

## How Azure DevOps signs in to Snowflake

The administrators establish the trusts from their own environments. The Azure DevOps project then uses two product pipelines, `snow-adf-deploy` and `snow-adf-smoke`. Both use the `sc-snow-adf-deploy` service connection. Its federated identity credential on the CI managed identity trusts the issuer and exact subject reported by that connection. [Deploy and verify the procedures](../tutorials/deploy-and-run.md) · [Federated service connections](https://learn.microsoft.com/en-us/azure/devops/pipelines/release/configure-workload-identity?view=azure-devops)

During a job, Azure DevOps supplies a short-lived assertion for the service connection. The release helper makes it available to the Snowflake driver in a per-job temporary file. The driver uses Azure workload identity federation to obtain an Entra token for Snowflake. Snowflake matches the tenant issuer and the CI identity’s **principal ID** to the configured `<DATABASE>_CI` service user. The deployment selects `<DATABASE>_OWNER` to manage the DCM project. The smoke job selects `<DATABASE>_CALLER` and disables secondary roles to exercise the application’s permissions. [Release helper](https://github.com/MiguelElGallo/snow-adf/blob/main/scripts/wif.py) · [Snowflake inbound federation](https://docs.snowflake.com/en/user-guide/workload-identity-federation)

CI has Azure Reader on its own identity resource so the Azure CLI job can select the subscription. Its Snowflake owner role can change the code responsible for runtime access. Restrict changes to the deployment YAML, the authorized definition and the source it releases. [Administrator permissions](../how-to/identity-access.md)

## How a Snowflake call reaches an existing factory

1. An application uses its own Snowflake login to call `TRIGGER_PIPELINE` or `GET_PIPELINE_RUN`. These are **owner-rights Python stored procedures**. Their handlers submit a fixed Snowpark `CALL` to `ADF_REQUEST`, a private, secure Python procedure. Target coordinates, run IDs and payloads are passed as bound values. [Procedure definitions](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/sources/definitions/procedures.sql) · [Public handlers](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/api.py)
2. Snowflake evaluates `SYSTEM$ISSUE_WORKLOAD_IDENTITY_FEDERATION_TOKEN` as the first argument of that internal `CALL`. It uses the installation’s stable `ADF_IDENTITY` secret to identify the workload and sets the assertion’s `aud` claim to `api://AzureADTokenExchange`. The private worker receives the assertion. [Snowflake SQL token issuer](https://docs.snowflake.com/en/sql-reference/functions/system_issue_workload_identity_federation_token)
3. The worker requests a token from `login.microsoftonline.com` with the runtime identity’s **client ID**, the signed assertion as `client_assertion`, the `client_credentials` grant and the scope `https://management.azure.com/.default`. Entra verifies the assertion against the federated credential on that identity and returns an access token for **Azure Resource Manager (ARM)**. The assertion’s *audience* identifies the token exchange. The requested *scope* identifies the API that will receive the resulting access token. [Entra client credentials flow](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-client-creds-grant-flow#third-case-access-token-request-with-a-federated-credential)
4. The worker presents that access token to `management.azure.com`. For a start it makes one `POST` to the published pipeline’s `createRun` action. For status it makes one `GET` for the supplied run UUID. ARM checks the runtime identity’s **principal ID** against the Azure role assignment on the factory. The application receives the new run UUID or the requested run metadata. [Worker implementation](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/handler.py) · [Factory role actions](https://github.com/MiguelElGallo/snow-adf/blob/main/infra/runtime-role.json)

## Which values belong to each trust

| Trusted workload | Issuer and subject | Where to check them |
| --- | --- | --- |
| Azure DevOps job using the CI identity | The service connection’s own issuer and subject | Compare the connection with the `azure-devops` credential on the CI identity. |
| CI identity signing in to Snowflake | `https://login.microsoftonline.com/<tenant-id>/v2.0` and the CI identity’s principal ID | Inspect the Azure workload identity authentication method on `<DATABASE>_CI`. |
| Snowflake calling Azure as the runtime identity | The `workload_identity_federation_issuer` and `workload_identity_federation_subject` fields of `<DATABASE>.API.ADF_IDENTITY` | Compare `DESC SECRET` with the `snowflake-runtime` credential on the runtime identity. |

The local Snowflake administrator command creates the `WORKLOAD_IDENTITY_FEDERATION` secret when it is absent. On an existing installation, it checks ownership and reads back the issuer and subject. DCM manages the procedures separately. If an administrator intentionally replaces the secret, compare its new public values with the Azure credential before the next call. [Snowflake administrator implementation](https://github.com/MiguelElGallo/snow-adf/blob/main/scripts/snowflake_admin.py) · [Snowflake outbound federation](https://docs.snowflake.com/en/user-guide/workload-identity-federation-outbound)

## How the worker verifies Azure

The owner has `USAGE` on the WIF secret and the external access integration. The integration permits outbound HTTPS to `login.microsoftonline.com:443` and `management.azure.com:443`. The SQL issuer passes the assertion to the worker, so the integration needs only its network rule. [Snowflake administrator implementation](https://github.com/MiguelElGallo/snow-adf/blob/main/scripts/snowflake_admin.py)

The network rule limits which hosts the worker can reach. TLS verifies which host actually answered. The procedure pins `certifi` in `PACKAGES`. Its shared HTTP helper creates `ssl.create_default_context(cafile=certifi.where())` and supplies that context to `HTTPSConnection` for **both** hosts. Python checks the remote certificate chain against those trusted certificate authorities and verifies the requested hostname. An Entra TLS failure occurs before its token endpoint can evaluate the assertion. [Worker code](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/handler.py) · [Python SSL contexts](https://docs.python.org/3/library/ssl.html#ssl.create_default_context) · [Certificate troubleshooting](../how-to/troubleshoot.md#repair-certificate-verification)

The Power BI example uses the same Snowflake issuer and Entra exchange with an access token scoped to the Power BI API. [Power BI walkthrough](https://medium.com/@miguelperedo/snowflake-secretless-communication-with-powerbi-337e38cd65b7) · [Power BI example repository](https://github.com/MiguelElGallo/Snow_WIF_PBI)
