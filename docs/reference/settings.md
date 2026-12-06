# Installation settings

Each administrator receives the same private installation file. Its `variables` mapping describes the Azure and Snowflake installation. Its `bootstrap` mapping identifies the tenant, private source commit and Azure DevOps destination approved for this setup. The two release pipelines read the project’s Library group. [Bootstrap with your administrators](../how-to/administrator-bootstrap.md)

| To look up… | Go to |
| --- | --- |
| The Azure factory, Snowflake names or managed identities | [Installation variables](#installation-variables) |
| The private repository, folder or approved commit | [Workstation coordinates](#workstation-coordinates) |
| Who receives a value and which settings reach a job | [Where values go](#where-values-go) and [administrator handoffs](#administrator-handoffs) |
| A setup option or pipeline input | [Command options](#command-options) and [pipeline parameters](#pipeline-parameters) |

## Installation file

The managed-identity installer reads the file shown below. The public model lives in `.ado/variables/installation.example.yml`. App-backed installations set their Library group values manually. [App-backed Library settings](../how-to/use-app-registrations.md#configure-the-app-that-calls-data-factory)

Run `uv run scripts/setup.py configure` to collect and save your choices. The default private file is `~/.config/snow-adf/installation.yml`. Use the same `--settings PATH` on subsequent commands when you choose a different location. If only a legacy `~/.config/snow-adf/settings.json` exists, the installer selects it. Run `configure` to add the new `bootstrap` mapping to older settings.

```yaml
variables:
  ADF_SUBSCRIPTION_ID: "<subscription UUID>"
  ADF_RESOURCE_GROUP: "<existing resource group>"
  ADF_FACTORY_NAME: "<existing classic Azure Data Factory>"
  SNOWFLAKE_ACCOUNT: "<organization>-<account>"
  SNOWFLAKE_DATABASE: "SNOW_ADF"
  SNOWFLAKE_WAREHOUSE: "<existing warehouse>"
  ADF_CI_IDENTITY_NAME: "id-snow-adf-ci"
  ADF_RUNTIME_IDENTITY_NAME: "id-snow-adf-runtime"

bootstrap:
  tenant: "<Microsoft Entra tenant UUID>"
  organization: "https://dev.azure.com/<organization>"
  project: "<private Azure DevOps project>"
  repository: "snow-adf"
  folder: '\Snow ADF'
  commit: "<40-character commit on the private repository main branch>"
```

### Installation variables

| Key | Meaning |
| --- | --- |
| `ADF_SUBSCRIPTION_ID` | UUID of the enabled Azure public cloud subscription containing the factory. |
| `ADF_RESOURCE_GROUP` | Existing resource group containing the factory and the two installation identities. |
| `ADF_FACTORY_NAME` | Name of the existing `Microsoft.DataFactory/factories` resource. The runtime role assignment is on this factory. Supply the individual pipeline name or run ID when calling the public procedures. |
| `SNOWFLAKE_ACCOUNT` | Snowflake account identifier in `organization-account` form. |
| `SNOWFLAKE_DATABASE` | Installation database, default `SNOW_ADF`. Setup uses its regular `API` schema and derives the `_CI` service user, `_OWNER` and `_CALLER` roles, and `_ADF_EGRESS` integration from this name. |
| `SNOWFLAKE_WAREHOUSE` | Existing warehouse used for deployment and SQL calls. Its usage is granted to the owner and caller roles. |
| `ADF_CI_IDENTITY_NAME` | Name of the user-assigned managed identity for the DevOps release. The default is `id-snow-adf-ci`. |
| `ADF_RUNTIME_IDENTITY_NAME` | Separate user-assigned managed identity for Snowflake’s calls to Azure. The default is `id-snow-adf-runtime`. |

Use unquoted Snowflake identifiers for the database and warehouse. Setup accepts 1–240 letters, digits or underscores starting with a letter or underscore, then uppercases the names for SQL. The managed identity names must differ even when compared without case. Each accepts 3–128 letters, digits, hyphens or underscores starting with a letter or digit. [Grant and verify identity access](../how-to/identity-access.md)

### Workstation coordinates

| Key | Meaning |
| --- | --- |
| `tenant` | Entra tenant UUID for the Azure subscription, both managed identities and Snowflake’s enterprise application. |
| `organization` | Azure DevOps Services organization URL in the form `https://dev.azure.com/<organization>`. |
| `project` | Private Azure DevOps project containing the source repository and product definitions. |
| `repository` | Private Azure Repos Git repository with default branch `main` and the reviewed `.ado/` YAML files. |
| `folder` | Dedicated GUI folder in **Pipelines → All**, for example `\Snow ADF` or `\Engineering\Snow ADF`. Single quotes preserve backslashes in YAML. |
| `commit` | Full 40-character lowercase Git commit ID of the reviewed private `refs/heads/main`. Copy it from the private repository after importing the public source. |

## Where values go

| Location | Contents and update behavior |
| --- | --- |
| Private settings file | Eight installation variables and six workstation coordinates. `configure` asks before writing changes. Use a private path outside Git. The writer also checks the resolved path and refuses a tracked or committable settings file inside the product checkout. |
| Private handoff directory | The six administrator records below. By default the path alongside your settings is `snow-adf-handoffs/<first-12-commit-characters>-<16-character-target-digest>/`. The digest covers both mappings, so another project, factory, database, folder or source revision receives its own directory. Each stage prints the exact path. |
| Azure DevOps Library group `snow-adf` | `finalize` creates or verifies the eight installation variables plus `RUNTIME_CLIENT_ID` from the Azure resources handoff. Together these are the **nine non-secret values** in the private project group. The `bootstrap` coordinates stay in the local settings and private handoffs. |
| `.ado/variables/runtime.yml` | Imports the fixed Library group for deploy and smoke. Changing a private settings file affects the next installer invocation. Linked pipeline runs consume the values saved in the project Library. |
| Release task environment | The WIF service connection `sc-snow-adf-deploy` supplies the CI tenant, client ID and short-lived assertion. The runtime client ID identifies the other principal used by the Snowflake worker. |

On adoption, the existing group must already match the six Azure and Snowflake target settings. Setup checks the identity names and runtime client ID that are present. A missing approved value can be supplied during finalization. A conflicting value, secret, unrelated key or shared project group needs its owner’s review. If the endpoint is already authorized for an existing release pair, adoption requires the complete, matching group and its exact release permissions.

Restrict who can edit the group. Azure DevOps pipeline permissions on a variable group protect its secret variables. These nine non-secret settings are project configuration and can be visible to project readers. The deployment identity is protected by the service connection, its authorized definitions, its branch control and the permissions of users managing those resources. [Azure DevOps variable groups](https://learn.microsoft.com/en-us/azure/devops/pipelines/library/variable-groups?view=azure-devops) · [Register the two definitions](../how-to/enroll-pipelines.md)

To inspect the stored key names and the runtime client ID, use your authenticated Azure DevOps workstation session. Use the URL-encoded name of your private project. Compare the returned client ID with `runtimeClientId` in `resources.json`.

```bash
project_url='https://dev.azure.com/<organization>/<project>'
az rest --method get --resource 499b84ac-1321-427f-aa17-267ca6975798 \
  --url "$project_url/_apis/distributedtask/variablegroups?groupName=snow-adf&api-version=7.1-preview.2" \
  --query 'value[].{group:name,keys:keys(variables),runtimeClient: variables.RUNTIME_CLIENT_ID.value}' -o json
```

## Administrator handoffs

Use the approved private change ticket, workspace or file transfer to exchange the following records. Each contains the target settings, source revision, stage name, timestamp and the listed identifiers. Verify the sender and target before using a record. The local target digest identifies the settings and revision. Authentication of the sender comes from the exchange channel. Credentials, assertions and cached tokens stay in each administrator’s own login.

| File | Producer and contents | Recipient |
| --- | --- | --- |
| `resources.json` | Azure resource administrator. Tenant, subscription, factory, both resource/client/principal IDs, runtime custom role ID and actual assignment IDs. | DevOps, Snowflake and the Azure identity binding operators. |
| `entra.json` | Entra administrator. Tenant, Snowflake’s publisher app ID, its enabled local service principal and object ID. | DevOps before final authorization. |
| `prepare.json` | DevOps administrator. Project, repository, commit, GUI folder, both definition IDs, endpoint ID, CI client ID and the endpoint’s exact issuer/subject. | Azure CI identity owner and DevOps finalization. |
| `snowflake.json` | Snowflake administrator. Account, database/schema, CI principal, DCM project and owner, WIF secret and issuer/subject, and the readiness of foundation, identity and egress. | Azure runtime identity owner after foundation and identity are ready. DevOps after egress is ready. |
| `bind-ci.json` | Azure CI identity owner. The CI identity resource ID, verified issuer, subject and exchange audience. | DevOps finalization. |
| `bind-runtime.json` | Azure runtime identity owner. The runtime resource ID, verified issuer, subject and exchange audience. | DevOps finalization. |

A successful `--mode verify` or `--mode apply` saves a ready producer’s handoff locally. `--mode plan` only reports the intended service changes. `finalize` and `migrate` report completion on the DevOps resources themselves. The Snowflake administrator can share its identity-ready record, then send the refreshed record after enabling egress. Keep the latest version for that target.

Use `--handoffs PATH` to select an explicit directory. Give a different installation or a different private source commit a separate directory. The installer checks existing records and its `.installation` marker against the full target. A handoff for another revision requires fresh verification. Keep local settings and records owner-readable and distribute each file only to its intended recipients.

## Command options

| Entry point or option | Use |
| --- | --- |
| `uv run scripts/setup.py overview` | Show the stages and owners offline. `configure` collects the private values. The script declares Python 3.11 or later and its pinned YAML dependency. |
| `resources`, `entra`, `prepare`, `snowflake`, `bind-ci`, `bind-runtime`, `finalize` | Run a single administrator’s stage. Plan is the default. `--mode apply` requests approval for missing service changes. `--mode verify` reads ready service state. |
| `--connection NAME`, `--phase PHASE` | Select the Snowflake administrator’s local CLI connection and one of `foundation`, `identity`, `egress` or `all`. The session must open on the configured account with `ACCOUNTADMIN` active. `all` is the default phase. |
| `--confirmed-check-id ID` | Supply the exact endpoint branch-control ID after its owner has confirmed the current check is enabled in **Approvals and checks**, when the API omits that flag. A disabled check requires its owner to enable it. |
| `--resume-deploy-id ID` | Reconcile the exact existing deploy definition after the first creation of a two-definition enrollment was interrupted. Verify the folder, repository and YAML before using its ID. |
| `migrate` | Retire the existing agent-based bootstrap while preserving the original deploy and smoke IDs. `--legacy-id` and `--archive-folder` identify the original definition and archive destination. `--agent-fenced` records that its agent is unavailable. Use the publisher options described in the migration guide when applicable. [Administrator handoff](../how-to/administrator-bootstrap.md) |
| `scripts/register.py --definitions-only` | Enroll only the two definitions using explicit organization, project, repository and GUI folder. `--verify-existing` checks an already enrolled pair. [Enrollment commands](../how-to/enroll-pipelines.md) |

On the Snowflake administrator’s workstation, `SNOW_ADF_ADMIN_CONNECTION` can supply the named connection when `--connection` is omitted. `SNOW_ADF_ADMIN_CLI` selects a different Snowflake CLI executable when needed. The default executable is `snow`.

## Pipeline parameters

| Pipeline and parameter | Values and effect |
| --- | --- |
| `snow-adf-deploy` · `mode` | `verify` checks the release identity and DCM project. The default `plan` previews changes. `deploy` calculates a fresh plan for its checked-out commit and applies approved types of changes when needed. |
| Deploy and smoke · `agentPool` | Default `hosted` selects Microsoft-hosted Ubuntu. An approved self-hosted Linux release pool is also supported. The pool must be trusted with the deployment identity. The dedicated maintainer docs pool and the legacy administrative pool are excluded. |
| `snow-adf-smoke` · `pipelineName` | Exact published Data Factory pipeline name used for the start or checked against the existing run. |
| `snow-adf-smoke` · `parametersJson` or `runId` | Supply exactly one. A JSON object such as `{}` starts a run once. An existing run UUID monitors that run. Keep the unused field at `none`. |
| `snow-adf-smoke` · `expectedStatus` | Choose `Succeeded` or `Failed`. The default prompt `choose` requires a selection. The job compares the observed terminal state with it. |

For a status-only smoke run, set `pipelineName` to the exact pipeline name recorded by ADF, set `runId` to that run’s UUID, and keep `parametersJson` at `none`. For a new run, set `parametersJson` to a JSON object and leave `runId` at `none`. The string `none` marks the unused field. The object `{}` asks the job to start a pipeline with an empty parameter object.

Smoke inputs are ordinary Azure DevOps queue-time parameters. Supply non-secret values suitable for pipeline history and ADF monitoring. Obtain credentials for the target workload through its normal secret mechanism. [Azure Pipelines runtime parameters](https://learn.microsoft.com/en-us/azure/devops/pipelines/process/runtime-parameters?view=azure-devops)

## Usage costs

A SQL call can use Snowflake warehouse time. Starting or monitoring an ADF pipeline can incur orchestration, activity or monitoring charges, including work done before a failure. Azure DevOps jobs consume hosted capacity or self-hosted agent resources under the organization’s plan. A status-only lookup reuses an existing ADF run. [ADF pricing](https://azure.microsoft.com/en-us/pricing/details/data-factory/data-pipeline/) · [Snowflake compute costs](https://docs.snowflake.com/en/user-guide/cost-understanding-compute) · [Azure Pipelines capacity](https://learn.microsoft.com/en-us/azure/devops/pipelines/licensing/concurrent-jobs?view=azure-devops)
