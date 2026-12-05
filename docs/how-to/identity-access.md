# Grant and verify identity access

Use the subscription, resource group and name of your existing classic Azure Data Factory to review one installation on Azure public cloud. Run each **Read** check as someone who can inspect that service. The **Change** blocks show commands used by the administrative pipeline. To apply the setup you have reviewed, queue `snow-adf-bootstrap` with `phase=complete`. [Deploy and run a pipeline](../tutorials/deploy-and-run.md)

## Agree on access with the administrators

| Who or what | Access to grant |
| --- | --- |
| Azure bootstrap operator | Read the factory, identities, role definitions, provider registration and assignments to the two principals in the selected subscription. Managed Identity Contributor in the factory’s resource group covers creation of both identities and their federated credentials. Creating the custom role also needs `Microsoft.Authorization/roleDefinitions/write` at that group. Granting the CI and runtime roles needs `Microsoft.Authorization/roleAssignments/write` on the CI identity and the factory, respectively. Registering an unregistered provider needs `Microsoft.ManagedIdentity/register/action` at subscription scope. [Built-in identity roles](https://learn.microsoft.com/en-us/azure/role-based-access-control/built-in-roles/identity#managed-identity-contributor) |
| Entra tenant administrator | Allow the operator to look up app registrations and service principals. If the Snowflake enterprise application is missing, a principal permitted to create service principals in this tenant must perform that part of bootstrap. Microsoft lists Cloud Application Administrator and Application Administrator for this operation. Azure subscription ownership and Entra directory permissions are separate grants. |
| Azure DevOps administrator | Allow the enrollment operator to read the private repository, create GUI definitions and folders, and manage the project Library group and its pipeline permissions. Full enrollment can create an **organization agent pool** and its **project queue**. It sets the queue’s pipeline permissions and branch check. The bootstrap operator also needs to create or verify the project service connection, its branch check and its authorized pipelines, and add the runtime client ID to the Library group. [Enroll the definitions](enroll-pipelines.md) |
| Snowflake bootstrap administrator | Configure an unattended Snowflake CLI connection for the OS user running the `snow-adf-bootstrap` agent. Its session must open on the selected account with `CURRENT_ROLE() = 'ACCOUNTADMIN'`, including for preview. The same agent user needs Azure CLI access to the target tenant, subscription and Azure DevOps project. Use a reviewed `main` commit for the administrative job. |
| Release identity | Azure Reader on **its own identity resource** lets the `AzureCLI@2` job select the subscription. Authorize `snow-adf-deploy` and `snow-adf-smoke` on the federated service connection. In Snowflake the `<database>_CI` service user receives `<database>_OWNER` for DCM and `<database>_CALLER` to call the procedures during smoke tests. The smoke job starts a pipeline through Snowflake using the runtime identity’s factory access. |
| Runtime identity | Assign the custom role on the single factory. The role permits starting **any pipeline in that factory** and reading a run by ID. Its federated credential trusts the designated Snowflake secret. Azure RBAC enforces the boundary on the subscription, resource group and factory supplied to SQL. Giving this identity equivalent rights elsewhere would extend the set of factories a caller could address. |
| SQL caller | A Snowflake administrator grants `<database>_CALLER` to the caller’s user or role. It includes warehouse, database, schema and public procedure usage. The caller uses their normal Snowflake login. |

**Read the Azure DevOps controls.** In **Project settings → Agent pools → snow-adf-bootstrap → Security**, expect only the bootstrap definition under **Pipeline permissions**. This list controls YAML pipelines. If your project allows classic Azure DevOps pipelines, also review who has the pool’s **User** role. In **Project settings → Service connections → sc-snow-adf-deploy → More actions → Security**, expect only deploy and smoke under **Pipeline permissions**. [Azure Pipelines resource permissions](https://learn.microsoft.com/en-us/azure/devops/pipelines/policies/permissions?view=azure-devops) · [Agent pool permissions](https://learn.microsoft.com/en-us/azure/devops/pipelines/agents/pools-queues?view=azure-devops#security)

Open **Approvals and checks** on each resource and confirm that **Branch control** is enabled and allows only `refs/heads/main`. Setup reuses an existing check when its allowed branch matches, even if an administrator has disabled it. For required pull-request reviews, configure the private repository’s `main` branch policies separately. The supplied branch check selects the branch by name and leaves the branch-protection option off. [Azure DevOps resource checks](https://learn.microsoft.com/en-us/azure/devops/pipelines/process/approvals?view=azure-devops#branch-control) · [Azure Repos branch policies](https://learn.microsoft.com/en-us/azure/devops/repos/git/branch-policies?view=azure-devops)

## Check the tenant and factory

Set these Bash variables to the values selected in the wizard. Later commands share them. Use a URL-encoded project name in `project_url` if it contains spaces.

```bash
export ADF_SUBSCRIPTION_ID='<subscription UUID>'
export ADF_RESOURCE_GROUP='<existing resource group>'
export ADF_FACTORY_NAME='<existing factory name>'
export ADF_CI_IDENTITY_NAME='id-snow-adf-ci'
export ADF_RUNTIME_IDENTITY_NAME='id-snow-adf-runtime'
sub="$ADF_SUBSCRIPTION_ID"
group="$ADF_RESOURCE_GROUP"
ci="$ADF_CI_IDENTITY_NAME"
runtime="$ADF_RUNTIME_IDENTITY_NAME"
project_url='https://dev.azure.com/<organization>/<project>'
devops_resource='499b84ac-1321-427f-aa17-267ca6975798'
```

**Read.** Check the target subscription and the active directory for Graph lookups. The first result must say `Enabled`. Its `tenantId` must equal the second result. If the CLI is signed out, sign in with `az login --tenant '<tenant UUID>'` and select the target using `az account set --subscription "$sub"`.

```bash
az account show --subscription "$sub" --query '{subscription:id,tenantId:tenantId,state:state}' -o json
az account show --query tenantId -o tsv
```

**Read.** Resolve the factory’s actual resource ID and region. One row of type `Microsoft.DataFactory/factories` confirms the target. An empty result means the deployment needs an existing factory at this location.

```bash
az resource list -g "$group" -n "$ADF_FACTORY_NAME" --resource-type Microsoft.DataFactory/factories \
  --subscription "$sub" --query '[].{id:id,location:location,type:type}' -o json
```

Use the returned values here. `group_id` is the resource path up to and including the resource group.

```bash
factory_id='<id from the factory row>'
region='<location from the factory row>'
group_id="/subscriptions/$sub/resourceGroups/$group"
```

## Check the enterprise application and identity names

Snowflake publishes the application that Azure tokens for Snowflake address. Its global application ID is the same in every customer installation. Its **service principal** is the tenant’s local instance. Each of the two managed identities also gets its own service principal from Azure. [Snowflake’s Azure WIF setup](https://docs.snowflake.com/en/user-guide/workload-identity-federation)

**Read.** Look up the publisher’s application by immutable app ID in the active tenant. One enabled result can be reused. An empty list means the local enterprise application needs to be added.

```bash
snowflake_app='fd3f753b-eed3-462c-b6a7-a4b5bb650aad'
az ad sp list --filter "appId eq '$snowflake_app'" \
  --query '[].{id:id,name:displayName,appId:appId,enabled:accountEnabled}' --only-show-errors -o json
```

**Change, then read back.** When that lookup is empty, the job adds the local service principal for the published app. Repeat the preceding lookup and expect one enabled row with the same `appId` and a tenant-local `id`. These Graph commands use the signed-in directory.

```bash
az ad sp create --id "$snowflake_app" \
  --query '{id:id,name:displayName,appId:appId}' --only-show-errors -o json
```

**Read.** The wizard searches both kinds of directory object for each selected identity name. Multiple directory objects can share a display name. The resource ID, installation tags and existing role assignments determine whether the job can reuse a managed identity.

```bash
for name in "$ci" "$runtime"; do
  az ad app list --all --filter "displayName eq '$name'" \
    --query '[].{name:displayName,objectId:id,applicationId:appId}' --only-show-errors -o json
  az ad sp list --all --filter "displayName eq '$name'" \
    --query '[].{name:displayName,principalId:id,applicationId:appId,type:servicePrincipalType}' \
    --only-show-errors -o json
done
```

## Create or verify the managed identities

**Read.** Check provider registration and inventory. `Registered` means the provider is ready. A matching identity name means bootstrap reads its tags. A missing name means bootstrap will create that identity in the **factory’s** region.

```bash
az provider show -n Microsoft.ManagedIdentity --query registrationState --subscription "$sub" -o tsv
az resource list -g "$group" --resource-type Microsoft.ManagedIdentity/userAssignedIdentities \
  --query '[].name' --subscription "$sub" -o json
```

**Change if required.** Register the provider only when the first read reports another state. Repeat `az provider show` to confirm `Registered`.

```bash
az provider register -n Microsoft.ManagedIdentity --wait --subscription "$sub" --only-show-errors -o json
```

**Prepare locally.** These public identifiers use the same deterministic UUID calculation as bootstrap. The installation tag distinguishes one factory’s identities from another’s. Run the role-body example below from the repository root.

```bash
stable_id() {
  python3 -c 'import sys, uuid; print(uuid.uuid5(uuid.NAMESPACE_URL, sys.argv[1].casefold()))' "$1"
}
installation_tag=$(stable_id "$factory_id/snow-adf")
runtime_role_id=$(stable_id "$factory_id/pipeline-runner")
```

**Change.** The job creates each missing identity with its purpose and installation tags. A matching name owned by a different installation stops the job.

```bash
az identity create -g "$group" -n "$ci" -l "$region" \
  --tags "snow-adf-installation=$installation_tag" snow-adf-identity=ci \
  --subscription "$sub" --only-show-errors -o json

az identity create -g "$group" -n "$runtime" -l "$region" \
  --tags "snow-adf-installation=$installation_tag" snow-adf-identity=runtime \
  --subscription "$sub" --only-show-errors -o json
```

**Read back.** Expect two different `clientId` and `principalId` values and the requested tags. The **client ID** selects an identity during token exchange. The **principal ID** identifies the directory object for Azure role assignments and, for CI, Snowflake login. The **resource ID** is the ARM path used as a permission scope.

```bash
for name in "$ci" "$runtime"; do
  az identity show -g "$group" -n "$name" --subscription "$sub" \
    --query '{name:name,clientId:clientId,principalId:principalId,id:id,tags:tags}' -o json
done
```

## Verify the two Azure assignments

Set the following values from the identity readback.

```bash
ci_id='<CI resource ID>'
ci_principal='<CI principal ID>'
runtime_principal='<runtime principal ID>'
reader='acdd72a7-3385-48ef-bd42-f606fba81ae7'
```

**Read.** Examine the custom role at the resource group and the assignments made directly to each principal that the operator can see in the selected subscription. Expect Reader on `ci_id` for CI and the custom role on `factory_id` for runtime, both with an empty condition. Bootstrap stops if this inventory contains an unexpected role, condition or scope.

```bash
az role definition list --scope "$group_id" --custom-role-only true --subscription "$sub" \
  --query "[?name=='$runtime_role_id'].{id:name,scope:assignableScopes,permissions:permissions}" -o json
for principal in "$ci_principal" "$runtime_principal"; do
  az role assignment list --all --include-inherited --assignee-object-id "$principal" \
    --fill-principal-name false --fill-role-definition-name false --subscription "$sub" \
    --query '[].{principal:principalId,role:roleDefinitionId,scope:scope,condition:condition}' -o json
done
```

For an effective-access review, ask the Azure administrator to check group memberships, management-group grants and any other subscriptions where these identities have access. At a particular resource, open **Access control (IAM) → Check access** and select the managed identity. The subscription query above omits group memberships and cannot establish tenant-wide exclusivity. [List Azure role assignments](https://learn.microsoft.com/en-us/azure/role-based-access-control/role-assignments-list-cli) · [Check access to an Azure resource](https://learn.microsoft.com/en-us/azure/role-based-access-control/check-access)

**Change.** When the role definition is missing, bootstrap creates it with the resource group as its only **assignable scope**. The permission file contains exactly `Microsoft.DataFactory/factories/pipelines/createrun/action` and `Microsoft.DataFactory/factories/pipelineruns/read`. This command defines the role. The assignments below grant access. [Role permission file](https://github.com/MiguelElGallo/snow-adf/blob/main/infra/runtime-role.json)

```bash
role_body=$(python3 - "$group_id" "$runtime_role_id" <<'PY'
import json
import sys
from pathlib import Path

group_id, role_id = sys.argv[1:]
print(json.dumps({"properties": {
    "roleName": "Snow ADF pipeline runner " + role_id[:12],
    "description": "Start classic Azure Data Factory pipelines and read their run status.",
    "type": "CustomRole",
    "assignableScopes": [group_id],
    "permissions": [json.loads(Path("infra/runtime-role.json").read_text())],
}}))
PY
)
az rest --method put \
  --url "https://management.azure.com$group_id/providers/Microsoft.Authorization/roleDefinitions/$runtime_role_id?api-version=2022-04-01" \
  --body "$role_body" --subscription "$sub" --only-show-errors -o json
```

**Change, then read back.** The job grants Reader on the CI identity itself and the custom role on the single factory. The assignment IDs are stable across reruns. Repeat the preceding `az role assignment list` calls. Compare the principal, final role UUID and entire scope of each row.

```bash
ci_assignment=$(stable_id "$ci_id/$reader/$ci_principal")
runtime_assignment=$(stable_id "$factory_id/$runtime_role_id/$runtime_principal")
az role assignment create --assignee-object-id "$ci_principal" --assignee-principal-type ServicePrincipal \
  --role "$reader" --scope "$ci_id" --name "$ci_assignment" --subscription "$sub" --only-show-errors -o json
az role assignment create --assignee-object-id "$runtime_principal" --assignee-principal-type ServicePrincipal \
  --role "$runtime_role_id" --scope "$factory_id" --name "$runtime_assignment" \
  --subscription "$sub" --only-show-errors -o json
```

## Bind and verify each federated credential

**Read the CI claim source.** Bootstrap creates or verifies `sc-snow-adf-deploy` as a private Azure Resource Manager service connection, using the CI **client ID**. Azure DevOps supplies its issuer and subject. Copy the pair exactly, including case and trailing slashes. The representation can differ between new and older service connections. Now check that the subscription, tenant and client belong to this installation. [Microsoft’s service connection guide](https://learn.microsoft.com/en-us/azure/devops/pipelines/release/configure-workload-identity?view=azure-devops)

```bash
endpoint_url="$project_url/_apis/serviceendpoint/endpoints?endpointNames=sc-snow-adf-deploy&api-version=7.1"
az rest --method get --url "$endpoint_url" --resource "$devops_resource" \
  --query 'value[].{name:name,subscription:data.subscriptionId,tenant:authorization.parameters.tenantid,client:authorization.parameters.serviceprincipalid,issuer:authorization.parameters.workloadIdentityFederationIssuer,subject:authorization.parameters.workloadIdentityFederationSubject}' -o json
```

**Read the runtime claim source.** In Snowflake replace `SNOW_ADF` with your selected database and use an authorized role to read the public issuer and subject of its stable WIF secret. Bootstrap creates the secret in the foundation phase and preserves it on subsequent deployments. Investigate a changed pair before rebinding.

```sql
USE DATABASE SNOW_ADF;
DESC SECRET API.ADF_IDENTITY
  ->> SELECT "workload_identity_federation_issuer" AS ISSUER,
             "workload_identity_federation_subject" AS SUBJECT FROM $1;
```

**Read.** List both identities’ federated credentials. An empty list indicates a credential to create. Compare each stored issuer and subject to its source above and check the audience below. The bootstrap preview displays stored claims. The apply phase verifies the issuer and subject from their issuing services and stops on conflicting or additional credentials.

```bash
for name in "$ci" "$runtime"; do
  az identity federated-credential list -g "$group" --identity-name "$name" --subscription "$sub" \
    --query '[].{name:name,issuer:issuer,subject:subject,audiences:audiences}' -o json
done
```

**Change.** The job uses the pair supplied by Azure DevOps on CI and the pair from `DESC SECRET` on runtime. In Azure public cloud both credentials accept exactly the audience `api://AzureADTokenExchange`. [Entra federated credentials](https://learn.microsoft.com/en-us/entra/workload-id/workload-identity-federation-create-trust-user-assigned-managed-identity)

```bash
ci_issuer='<issuer returned by Azure DevOps>'
ci_subject='<subject returned by Azure DevOps>'
sf_issuer='<ISSUER returned by DESC SECRET>'
sf_subject='<SUBJECT returned by DESC SECRET>'
aud='api://AzureADTokenExchange'
az identity federated-credential create -g "$group" --identity-name "$ci" --name azure-devops \
  --issuer "$ci_issuer" --subject "$ci_subject" --audiences "$aud" --subscription "$sub" --only-show-errors -o json
az identity federated-credential create -g "$group" --identity-name "$runtime" --name snowflake-runtime \
  --issuer "$sf_issuer" --subject "$sf_subject" --audiences "$aud" --subscription "$sub" --only-show-errors -o json
```

**Read back.** Check each named credential against its original source. Both `audiences` arrays should contain just the exchange audience.

```bash
az identity federated-credential show -g "$group" --identity-name "$ci" --name azure-devops \
  --subscription "$sub" --query '{issuer:issuer,subject:subject,audiences:audiences}' -o json
az identity federated-credential show -g "$group" --identity-name "$runtime" --name snowflake-runtime \
  --subscription "$sub" --query '{issuer:issuer,subject:subject,audiences:audiences}' -o json
```

## Confirm the Snowflake end of both trusts

**Read.** With the default product database, run the statements below as the bootstrap administrator. For a different database, substitute its name in the user and object names.

```sql
SHOW USER WORKLOAD IDENTITY AUTHENTICATION METHODS FOR USER SNOW_ADF_CI
  ->> SELECT "type", "status",
             TRY_PARSE_JSON("additional_info"::VARCHAR):issuer::VARCHAR AS ISSUER,
             TRY_PARSE_JSON("additional_info"::VARCHAR):subject::VARCHAR AS SUBJECT
      FROM $1;
SHOW GRANTS TO USER SNOW_ADF_CI;
DESC NETWORK RULE SNOW_ADF.API.ADF_HOSTS;
```

Expect one active `AZURE` method with issuer `https://login.microsoftonline.com/<tenant-id>/v2.0` and the **CI principal ID** as its subject. The Snowflake connector requests a token for the published Snowflake application, whose resource URI is `api://fd3f753b-eed3-462c-b6a7-a4b5bb650aad`.

The owner role can create the DCM project, procedures and stages in the `API` schema. It can use the configured warehouse, Snowflake’s PyPI package repository, the external access integration and the WIF secret. The caller role can use the warehouse and the two public procedures. The private worker runs under the owner’s rights. [Snowflake foundation grants](https://github.com/MiguelElGallo/snow-adf/blob/main/snowflake/bootstrap/foundation.sql)

The runtime uses the secret’s assertion with its **runtime client ID** at `login.microsoftonline.com` and asks Entra for `https://management.azure.com/.default`. Its network rule permits those two services on port 443, `login.microsoftonline.com:443` and `management.azure.com:443`. Verify an existing run through the public `GET_PIPELINE_RUN` procedure. [Learn WIF in a working installation](../tutorials/snowflake-wif.md) · [How the two trusts work](../explanation/federation.md)
