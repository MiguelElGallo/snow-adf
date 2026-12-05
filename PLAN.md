# Deployment plan

This is the original design and its implementation history. For the current setup, including agent choices and the active Snowflake role, follow the [deployment tutorial](docs/tutorials/deploy-and-run.md). The [documentation evidence audit](reviews/documentation-audit.md) records how those instructions were checked.

The product connects Snowflake to an existing classic Azure Data Factory. An independent, private Azure Repos fixture supplies a factory and 20 no-I/O pipelines for acceptance testing.

1. Deploy the fixture through its own Azure Pipeline. Give every demo pipeline a filename array, an additional parameter object and a random default outcome. Allow deterministic outcomes so verification can exercise both branches.
2. Register the product’s manual YAML pipelines from `.ado/` in Azure DevOps. Use an explicitly authorized administrative runner for the initial trust setup. Supply the target subscription, resource group, factory, Snowflake account, database and warehouse in one place. Keep operator credentials on that runner and reserve it for the reviewed bootstrap job.
3. Give the release and runtime separate user-assigned managed identities. Configure the release identity using the issuer and subject returned by its Azure DevOps service connection. Give it Reader on its own identity so the Azure CLI task can select the subscription. Map its principal ID to a Snowflake service user with a dedicated DCM role. Bind the runtime identity to the issuer and subject of a stable Snowflake WIF secret, and grant only pipeline creation-of-run and run-read actions on the designated factory.
4. Bootstrap Snowflake’s DCM project and access roles independently of the external-access capability check. Allow outbound HTTPS to the Entra token endpoint and Azure Resource Manager. Deploy two owner-rights Python procedures through a reviewed DCM plan. The release guard checks object names, operations and grants and rejects drops and unexpected ownership transfers. Reviewers inspect the Python that runs under the procedure owner. Preserve the WIF secret across redeployments.
5. Test the normal release identity, DCM plan, deploy and repeat plan. On the external fixture, start real runs through Snowflake with one and multiple filenames, check success and intentional failure, and read the same run IDs back from Azure. Starting a customer pipeline is an explicit opt-in operation. Never replay a start after an ambiguous response.
6. After the live gate passes, write and publish the Zensical site. Organize it around the four Diátaxis reader needs, use copyable examples, link to the source repository and include the exact Azure CLI commands for each identity and role. Four specialists review the documentation through three passes before publication.

## Review checkpoints

| Pass | Azure and Entra | Snowflake | Usability and architecture |
| --- | --- | --- | --- |
| 1 — feasibility | Verified subscription, tenant, provider registration and ARM operations. | Verified the target account and identified native inbound and outbound federation. | Defined the procedure contract, bootstrap boundary and independent acceptance tests. |
| 2 — design | Scoped each identity separately and tied federation to service-returned metadata. | Selected native Azure WIF for DCM, a procedure-bound WIF secret for runtime, and separate foundation and external-access checks. | Separated the disposable fixture, required one-shot starts and made live smoke tests opt-in. |
| 3 — implementation readiness | Approved per-pipeline authorization, identity-level CI Reader, factory-level run rights and live RBAC verification. | Proposed a native Python accessor for the stable WIF secret. The saved-procedure test led to the inline SQL issuer described below. Reviewed the DCM ownership boundary and plan guard. | Approved caller-role testing, finite polling and independent ARM verification. Documentation starts after live acceptance. |

The first external-access plan returned Snowflake error `509009` on the trial account. After its conversion to paid, the same plan succeeded. The bootstrap defaults to a read-only preview. The guided setup prompts for both identity names and shows commands, privileges and resource scopes before applying changes.

## Decisions from live testing

The saved Python procedures use Snowflake's SQL token issuer inside a bound call to a private, secure Python worker. The original Python secret accessor failed in the saved procedure. An explicit `ssl.create_default_context(cafile=certifi.where())` verified the certificate chain for both the Entra token request and the Azure Resource Manager call. The public API remains two owner-rights Python procedures.

An Azure-hosted deployment completed with an empty follow-up DCM plan. Caller-role pipeline runs passed a filename and a two-filename array with nested parameters. Azure Resource Manager returned the same run IDs and confirmed both a successful activity and an intentional failure. A separate status-only smoke run read the prior failed run through the saved procedure. The installation guide and WIF tutorial were written after these checks passed.

The documentation review records the tests and corrections from each specialist. [Documentation review](reviews/documentation.md)
