# Troubleshoot a deployment or pipeline run

First identify the operation that failed. The Azure DevOps run number locates the job log. A Snowflake query ID locates the SQL or procedure execution. An ADF run UUID locates the pipeline run. Save each one the job reports.

The smoke job limits its error output. In Snowsight, open **Monitoring → Query History → Individual Queries** under a role authorized to see the run. Find the Snowflake query ID from the log. If polling timed out, filter by the smoke service user and convert the UTC log time to the time zone displayed in Snowsight. Open the failed call's error details. The prefix `ENTRA_TOKEN`, `ADF_START` or `ADF_STATUS` identifies the request, and the error or request ID helps correlate it. To test a fix, use a status lookup on a known run. [Use Snowflake Query History](https://docs.snowflake.com/en/user-guide/ui-snowsight-activity)

| What you see | First check |
| --- | --- |
| The job cannot sign in to Snowflake | Check the CI service connection, identity and Snowflake service user. |
| DCM plans or deploys successfully, then a procedure call fails | Check the runtime identity and the failing service in the Snowflake error. CI and runtime use separate identities. |
| `verify_code=20` or `unable to get local issuer certificate` | Check the deployed private worker's certifi SSL context. |
| `ENTRA_TOKEN HTTP` with an AADSTS code | Compare the runtime FIC with the Snowflake issuer, subject and audience. |
| `ADF_START HTTP 403` or `ADF_STATUS HTTP 403` | Check the runtime principal's exact Azure role and factory scope. |
| A start has no confirmed run ID | Check Data Factory Monitor before submitting any further start. |
| The stored procedure returned a run ID and the run later says `Failed` | Open the run's activity details in Data Factory Monitor. Azure already accepted the start. |

## Recover a run ID after an uncertain start

1. Note the subscription, resource group, factory, pipeline name and UTC time of the request. Open the factory in **Data Factory Studio → Monitor → Pipeline runs**. Filter by pipeline and time.
2. Locate the matching run. If several runs match, inspect their start times and parameters in Monitor to identify the intended run. Copy its **Run ID**. An ADF run can exist even if a network error prevented Snowflake from returning its receipt. [Monitor Data Factory runs](https://learn.microsoft.com/en-us/azure/data-factory/monitor-visually)
3. Use `GET_PIPELINE_RUN` with that ID, or queue `snow-adf-smoke` with `runId` set to the copied UUID, `pipelineName` set to the matching pipeline, `parametersJson` set to `none`, and `expectedStatus` set to `Succeeded` or `Failed`. This path reads the existing run. For a cancelled run, use the public status procedure directly to observe `Cancelled`. The smoke job asks for an expected success or failure. Only submit another start once you have reconciled the original request. [Status call example](../reference/procedures.md#get_pipeline_run)

To check Azure independently, run the following as an operator with run-read access. Set the four shell variables to the target and the known ADF run UUID. The command displays only run metadata.

```bash
factory="/subscriptions/${ADF_SUBSCRIPTION_ID}/resourceGroups/${ADF_RESOURCE_GROUP}/providers/Microsoft.DataFactory/factories/${ADF_FACTORY_NAME}"
az rest --method get \
  --url "https://management.azure.com${factory}/pipelineruns/${ADF_RUN_ID}?api-version=2018-06-01" \
  --query '{runId:runId,pipelineName:pipelineName,status:status,runStart:runStart,runEnd:runEnd}' \
  --output json
```

During smoke verification, `Queued`, `InProgress` and `Canceling` continue polling. The job polls around every five seconds for up to ten minutes. A timeout ends observation, so you can resume with the same run ID. A fixture deliberately configured to fail passes its smoke check when `expectedStatus=Failed` and Azure reports `Failed`. [ADF run API](https://learn.microsoft.com/en-us/rest/api/datafactory/pipeline-runs/get?view=rest-datafactory-2018-06-01)

## Check the Snowflake release

Open the failing Azure DevOps job. On `snow-adf-deploy`, run `mode=verify` to check the native Azure WIF login as `<DATABASE>_CI` using `<DATABASE>_OWNER` and its DCM project ownership. Run `mode=plan` to see the proposed procedure and grant changes. When the deployment applies changes, it runs the registered project's plan again. A successful `mode=deploy` reports zero remaining changes and verifies that the private worker's only direct grant is ownership. [Deployment tutorial](../tutorials/deploy-and-run.md)

If sign-in fails, compare the CI identity's **principal ID** with the Snowflake service user's Azure subject. Check the tenant issuer and the service connection's own issuer and subject. Use the bootstrap preview to show the configured values. A Snowflake error `509009` during the bootstrap egress plan means the account rejected external access. Confirm the account's external-access capability before repeating `phase=complete`. In the tested installation the same inline capability plan succeeded after conversion from trial to paid. That plan simulates a network rule and integration. Use the registered project's plan to check procedure drift. [Identity checks](identity-access.md) · [Snowflake workload identity setup](https://docs.snowflake.com/en/user-guide/workload-identity-federation)

If an authorized operator needs to distinguish an older procedure from the currently deployed release, inspect the metadata. These examples use the default names.

```sql
SHOW GRANTS ON PROCEDURE SNOW_ADF.API.ADF_REQUEST(
  VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR, OBJECT
);
SHOW GRANTS ON SECRET SNOW_ADF.API.ADF_IDENTITY;
DESC NETWORK RULE SNOW_ADF.API.ADF_HOSTS;
```

The worker's direct grant should be `OWNERSHIP` by `SNOW_ADF_OWNER`. On the secret, expect `USAGE` for `SNOW_ADF_OWNER` and ownership for the administrator. The network rule should list both Azure hosts on port 443. An old build that reports `XP protocol error in issue-wif-token` or `Secret not found by ID` from Python's `get_wif_token` failed before reaching Entra. Deploy the current DCM definitions, which issue the assertion inline in the private worker call. Reuse an existing ADF run for the next check. [Current federation design](../explanation/federation.md)

## Repair certificate verification

`SSLCertVerificationError` with `verify_code=20` means Python could not build the remote certificate chain to a trusted local issuer. On the Entra leg, such a failure occurs before Entra receives the token request. The earlier saved procedure reported a generic `ENTRA_TOKEN transport error`. A separate operator diagnostic identified the certificate-chain error. The verified worker supplies the pinned certifi CA bundle **explicitly** to the SSL context used for both Azure hosts. Installing certifi alone leaves the default trust-store selection in place.

```python
import http.client
import ssl
from functools import cache


@cache
def tls_context():
    import certifi

    return ssl.create_default_context(cafile=certifi.where())


# host is login.microsoftonline.com or management.azure.com.
connection = http.client.HTTPSConnection(host, timeout=20, context=tls_context())
```

Check that the deployed worker's `PACKAGES` includes the certifi version in the repository and that **each** `HTTPSConnection` receives this context. Deploy the matching DCM revision and repeat the existing-run lookup. The hostname is used for SNI and certificate verification. A successful call makes one Entra token request and one ARM request, each with a 20-second socket timeout and a 4 MiB response limit. [Worker source](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/handler.py) · [Python SSL contexts](https://docs.python.org/3/library/ssl.html#ssl.create_default_context) · [certifi](https://pypi.org/project/certifi/)

## Check an Entra or Azure rejection

For `ENTRA_TOKEN HTTP`, keep the AADSTS code and the worker's request ID. As the Snowflake administrator, read the public federation metadata from the stable secret.

```sql
DESC SECRET SNOW_ADF.API.ADF_IDENTITY
  ->> SELECT "workload_identity_federation_issuer" AS ISSUER,
             "workload_identity_federation_subject" AS SUBJECT
      FROM $1;
```

Compare these exact values to the **runtime** managed identity's FIC. Its audience must be `api://AzureADTokenExchange`. Verify the request is configured with that managed identity's **client ID**, the same Entra tenant, and the ARM scope `https://management.azure.com/.default`. An AADSTS message about no matching federated credential points to this comparison. Compare these public configuration fields without viewing a token. Keep assertions, access tokens and authorization headers out of logs. [Snowflake secret metadata](https://docs.snowflake.com/en/sql-reference/sql/desc-secret) · [Microsoft federation troubleshooting](https://learn.microsoft.com/en-us/entra/workload-id/workload-identity-federation-considerations)

For an ARM `403`, check the role assignment for the runtime managed identity's **principal ID** on the exact factory resource. Starting needs `Microsoft.DataFactory/factories/pipelines/createrun/action`. Reading a run needs `Microsoft.DataFactory/factories/pipelineruns/read`. For a `404`, check the factory path, published pipeline name or run UUID against Monitor. Keep the error code and request ID so an Azure operator can investigate a remaining failure. [Identity and access steps](identity-access.md)
