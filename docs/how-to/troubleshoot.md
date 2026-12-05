# Troubleshoot a deployment or pipeline run

Use the identifier from the failed operation. The Azure DevOps run number opens the job log. A Snowflake query ID opens the failed SQL call. An ADF run UUID opens the pipeline execution in **Data Factory Studio → Monitor → Pipeline runs**.

| Symptom | Where to start |
| --- | --- |
| Administrator setup stops on a missing handoff or a changed private commit | Check the stage, settings and reviewed source with the administrator who produced the handoff. [Resume administrator setup](administrator-bootstrap.md) |
| Snowflake reports `509009` while checking external access | Check the account and rerun the Snowflake egress step. [Restore external access](#restore-snowflake-external-access) |
| `snow-adf-deploy` cannot sign in to Snowflake | Check the release service connection and Snowflake service user. [Check the Snowflake release](#check-the-snowflake-release) |
| A saved procedure reports `CERTIFICATE_VERIFY_FAILED` or `verify_code=20` | Check the worker’s deployed CA bundle and HTTPS connections. [Repair certificate verification](#repair-certificate-verification) |
| A procedure reports `ENTRA_TOKEN HTTP`, `ADF_START HTTP` or `ADF_STATUS HTTP` | Use the request ID and failing service to check the runtime trust or the factory assignment. [Check an Entra or Azure rejection](#check-an-entra-or-azure-rejection) |
| A start timed out before it returned a `runId` | Look up the original request in ADF. [Recover the run ID](#recover-a-run-id-after-an-uncertain-start) |

For SQL errors, open **Monitoring → Query History → Individual Queries** in Snowsight with a role that can see the call. Search for the query ID in the job log. If polling timed out, filter by the smoke service user and convert the UTC log time to the time zone displayed in Snowsight. Open the failed call's error details and keep its error code and request ID. [Use Snowflake Query History](https://docs.snowflake.com/en/user-guide/ui-snowsight-activity)

## Restore Snowflake external access

`509009` during the egress check means the trial account rejected external access. The Python worker needs a paid account that supports external network access. The Snowflake administrator can retain the foundation and WIF secret. After external access becomes available on the configured account, use the same private settings and handoffs to preview and complete egress.

```bash
uv run scripts/setup.py snowflake --phase egress --mode plan --connection '<admin connection>'
uv run scripts/setup.py snowflake --phase egress --mode apply --connection '<admin connection>'
```

The capability check uses an inline DCM plan for the network rule and integration. Once egress is ready, complete administrator setup and use the registered DCM project in `snow-adf-deploy` to deploy the procedures. [Administrator steps](administrator-bootstrap.md) · [Snowflake external network access](https://docs.snowflake.com/en/developer-guide/external-network-access/external-network-access-overview)

## Check the Snowflake release

Queue `snow-adf-deploy` on `main` with `mode=verify`. It checks the account, the `<DATABASE>_CI` service user, its `<DATABASE>_OWNER` role, and ownership of the DCM project. For a sign-in failure, check the DevOps issuer and subject on the release identity's federated credential. Then compare the CI identity's **principal ID** and Entra tenant issuer with the Snowflake service user's Azure workload identity. [Verify the two identities](identity-access.md)

If verification passes, run `mode=plan` on the intended commit to inspect changes to procedures and grants. `mode=deploy` checks the resulting DCM plan and the private worker's ownership. A runtime error after deployment belongs to the saved procedure call. [Deploy the procedures](../tutorials/deploy-and-run.md#deploy-the-procedures)

## Repair certificate verification

`SSLCertVerificationError: [SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate` with `verify_code=20` means Python could not build a certificate chain to a trusted issuer. If the error occurs on `ENTRA_TOKEN`, TLS failed before Entra received the token request.

Inspect the **saved private Python procedure** using its owner role. Replace `SNOW_ADF` with your database. The result should contain a pinned `certifi` package in `PACKAGES` and the explicit CA context in the Python handler.

```sql
SELECT GET_DDL('PROCEDURE',
  'SNOW_ADF.API.ADF_REQUEST(VARCHAR,VARCHAR,VARCHAR,VARCHAR,VARCHAR,VARCHAR,OBJECT)');
```

The common HTTPS helper uses the following pattern. It supplies the certifi CA bundle to `ssl.create_default_context` and passes that context to `HTTPSConnection` for **both** `login.microsoftonline.com` and `management.azure.com`. Python verifies the certificate chain and the hostname on each request. Installing `certifi` alone does not select its bundle for this connection. [Worker source](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/handler.py) · [Python SSL contexts](https://docs.python.org/3/library/ssl.html#ssl.create_default_context)

```python
import http.client
import ssl

import certifi


def azure_connection(host):
    context = ssl.create_default_context(cafile=certifi.where())
    return http.client.HTTPSConnection(host, timeout=20, context=context)
```

Deploy the matching worker with `snow-adf-deploy`. Test the permanent procedure from a caller's Snowflake session. Select the assigned caller role and warehouse, disable secondary roles, and call `GET_PIPELINE_RUN` with a known run ID. A successful response exercises both verified HTTPS connections and includes that ID and its ADF status. [Caller check](../tutorials/snowflake-wif.md#read-a-run-from-a-worksheet)

## Check an Entra or Azure rejection

For `ENTRA_TOKEN HTTP`, keep the AADSTS error code and request ID. As the Snowflake administrator, read the public issuer and subject from the configured WIF secret.

```sql
DESC SECRET SNOW_ADF.API.ADF_IDENTITY
  ->> SELECT "workload_identity_federation_issuer" AS issuer,
             "workload_identity_federation_subject" AS subject
      FROM $1;
```

Compare both values, including case, with the federated credential on the **runtime** managed identity. Its audience is `api://AzureADTokenExchange`. The worker posts the assertion to Entra with the runtime **client ID** and requests the ARM scope `https://management.azure.com/.default`. Use the public trust fields for this check and keep credentials out of logs. [Inspect identity assignments and trust](identity-access.md) · [Snowflake secret metadata](https://docs.snowflake.com/en/sql-reference/sql/desc-secret)

For an ARM `403`, check the role assignment for the runtime identity's **principal ID** on the exact factory. Starting a pipeline needs `Microsoft.DataFactory/factories/pipelines/createrun/action`. Reading its status needs `Microsoft.DataFactory/factories/pipelineruns/read`. For `404`, compare the factory, published pipeline name or run ID with Monitor. [Factory access](identity-access.md)

## Recover a run ID after an uncertain start

1. In **Data Factory Studio → Monitor → Pipeline runs**, filter by pipeline and request time. If several runs match, inspect their times and parameters before choosing one. Azure can accept a start even if the client loses the response.
2. Copy the matching **Run ID** and call `GET_PIPELINE_RUN`. If the result is `Failed`, open the run's activity details in Monitor. A completed status lookup can report a failed pipeline. [SQL status call](../reference/procedures.md#get_pipeline_run) · [Monitor ADF runs](https://learn.microsoft.com/en-us/azure/data-factory/monitor-visually)
3. To resume a timed-out smoke check, keep the same `pipelineName` and `runId`, leave `parametersJson` at `none`, and choose the expected `Succeeded` or `Failed` result. The job polls for up to ten minutes. Use the SQL status call directly for other outcomes such as `Cancelled`.
