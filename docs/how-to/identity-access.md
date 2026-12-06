# Grant and verify identity access

Use this guide to grant or check access for one classic Azure Data Factory and two user-assigned managed identities. For a first installation, the bootstrap guide gives each administrator the commands in handoff order. Use the checks below when you own a particular grant or need to inspect it directly. [Administrator handoff sequence](administrator-bootstrap.md#find-your-step)

| Your responsibility | Start here |
| --- | --- |
| Azure resource and role assignments | [Check the target](#check-the-tenant-and-factory), then [verify the assignments](#verify-the-two-azure-assignments). |
| Entra directory | [Check the Snowflake enterprise application](#check-the-enterprise-application-and-identity-names). For directory-owned release and runtime apps, follow [app registration setup](use-app-registrations.md). |
| Release or runtime managed identity | [Compare your credential with the issuing service](#bind-and-verify-each-federated-credential). |
| Snowflake | [Verify the release user and check a runtime call](#confirm-the-snowflake-end-of-both-trusts). |

## Agree on access with the administrators

| Principal | Required access and purpose |
| --- | --- |
| Azure resource and RBAC administrators | Read the factory, identities, provider registration, role definition and subscription-visible assignments. Managed Identity Contributor on the resource group can create the identities and their federated credentials. Creating the custom role needs `Microsoft.Authorization/roleDefinitions/write` at its assignable scope. Assigning the two roles needs `Microsoft.Authorization/roleAssignments/write` on the CI identity and the factory. Registering the provider needs `Microsoft.ManagedIdentity/register/action` at subscription scope. |
| Entra administrator | Read the tenant-local service principal for Snowflake’s published application. Creating it when absent needs permission to create service principals in the tenant. Application Administrator and Cloud Application Administrator are examples. |
| Azure DevOps administrator | Register the two release definitions, prepare the project’s private ARM service connection and manage its branch check, pipeline permissions and the installation Library group. |
| CI managed identity | Azure Reader on **its own identity resource**, allowing the Azure CLI release task to select the subscription. Snowflake binds its **principal ID** to the service user. The deploy job selects the owner role. The smoke job selects the caller role and disables secondary roles. |
| Runtime managed identity | A custom role on **one factory** allows it to start any published pipeline in that factory and read a pipeline run by UUID. The public procedures accept factory coordinates from the SQL caller. Additional Azure grants on this identity would expand the accessible factories. |
| Application caller | The Snowflake access administrator grants the installation’s `<DATABASE>_CALLER` to the application role. The caller uses their own Snowflake login, the configured warehouse and the two public procedures. |

Run `uv run scripts/setup.py resources --mode plan` for the Azure resource work and `uv run scripts/setup.py entra --mode plan` for the directory work, using the agreed private settings file. Each prints its native commands. Use `--mode apply` to approve individual missing changes, or `--mode verify` to read an existing configuration and save its handoff. Teams that separate identity creation and RBAC administration can perform the corresponding native commands below under their own authorizations, then run `resources --mode verify`. [Installation settings](../reference/settings.md)

## Check the tenant and factory

These Bash examples use Azure CLI and Python 3. Run them from the reviewed private checkout. Replace the placeholders with values from the installation file.

```bash
tenant='<Entra tenant UUID>'
sub='<Azure subscription UUID>'
group='<resource group>'
factory='<existing factory name>'
ci='id-snow-adf-ci'
runtime='id-snow-adf-runtime'

az account show --subscription "$sub" --query '{subscription:id,tenant:tenantId,state:state}' -o json
group_id="/subscriptions/$sub/resourceGroups/$group"
factory_path="$group_id/providers/Microsoft.DataFactory/factories/$factory"
az resource show --ids "$factory_path" --subscription "$sub" \
  --query '{id:id,region:location,type:type}' -o json
```

Require the agreed tenant, an enabled subscription and a resource of type `Microsoft.DataFactory/factories`. Copy the factory ID and region from the response. A denied read goes to the resource owner. An absent factory needs to be provisioned separately.

```bash
factory_id=$(az resource show --ids "$factory_path" --subscription "$sub" --query id -o tsv)
region=$(az resource show --ids "$factory_path" --subscription "$sub" --query location -o tsv)
az provider show -n Microsoft.ManagedIdentity --subscription "$sub" --query registrationState -o tsv
```

If the provider is `NotRegistered`, its subscription administrator can run the following command and repeat the read. For `Registering`, wait for `Registered` before proceeding.

```bash
az provider register -n Microsoft.ManagedIdentity --wait --subscription "$sub"
```

## Check the enterprise application and identity names

On the Entra administrator’s workstation, set `tenant` to the tenant UUID from the private settings. Run the directory commands in a session for that tenant. A directory-only administrator can sign in with `az login --tenant "$tenant" --allow-no-subscriptions`. First compare the active tenant to the private settings.

```bash
az account show --query tenantId -o tsv
snowflake_app='fd3f753b-eed3-462c-b6a7-a4b5bb650aad'
az ad sp list --all --filter "appId eq '$snowflake_app'" \
  --query '[].{app:appId,principal:id,enabled:accountEnabled}' -o json
```

Reuse one enabled local service principal for this published app ID. If the read succeeds and returns an empty list, an authorized Entra administrator can create the local instance. Repeat the list command and expect one enabled row. A disabled or ambiguous result needs its owner’s review. Snowflake owns the app registration. Azure creates a separate service principal for each user-assigned managed identity (UAMI). [Snowflake workload identity federation](https://docs.snowflake.com/en/user-guide/workload-identity-federation)

```bash
az ad sp create --id "$snowflake_app" --query '{app:appId,principal:id,enabled:accountEnabled}' -o json
```

## Create or verify the managed identities

Read each requested identity directly by name in the target resource group. On an existing identity, check its full ARM resource ID, tenant and both installation tags. A permission error requires access review. Only `ResourceNotFound` identifies a missing identity for this step.

```bash
stable_id() {
  python3 -c 'import sys, uuid; print(uuid.uuid5(uuid.NAMESPACE_URL, sys.argv[1].casefold()))' "$1"
}
tag=$(stable_id "$factory_id/snow-adf")
for name in "$ci" "$runtime"; do
  az identity show -g "$group" -n "$name" --subscription "$sub" \
    --query '{name:name,resource:id,tenant:tenantId,client:clientId,principal:principalId,tags:tags}' -o json
done
```

If the CI identity is absent and you approve creating it, run this command.

```bash
az identity create -g "$group" -n "$ci" -l "$region" --subscription "$sub" \
  --tags "snow-adf-installation=$tag" snow-adf-identity=ci
```

If the runtime identity is absent and you approve creating it, run this command.

```bash
az identity create -g "$group" -n "$runtime" -l "$region" --subscription "$sub" \
  --tags "snow-adf-installation=$tag" snow-adf-identity=runtime
```

Repeat the two identity reads. The `snow-adf-installation` tag must equal `$tag`. The `snow-adf-identity` tag identifies `ci` or `runtime`. A reused name with different tags requires a decision from the identity owner.

The **resource ID** sets an Azure scope. The **principal ID** identifies the tenant object for RBAC and, for CI, the Snowflake user binding. The **client ID** selects which identity to use for token exchange. Preserve all three identifiers for each identity.

## Create or verify the factory runner role

The Azure RBAC administrator can use this step for either a managed identity or an app registration. Run it at the root of the reviewed checkout. Set the subscription, resource group and existing factory name on this workstation. The role definition belongs to the resource group, and its UUID is derived from the exact factory resource ID returned by Azure.

```bash
sub='<subscription UUID>'
group='<resource group>'
factory='<factory name>'
group_id="/subscriptions/$sub/resourceGroups/$group"
factory_path="$group_id/providers/Microsoft.DataFactory/factories/$factory"
factory_id=$(az resource show --ids "$factory_path" --subscription "$sub" --query id -o tsv)
```

Check that the returned ID names the intended factory before continuing. Calculate the same role UUID and display name as the installer and look for the definition.

```bash
role_id=$(python3 -c 'import sys, uuid; print(uuid.uuid5(uuid.NAMESPACE_URL, sys.argv[1].casefold()))' "$factory_id/pipeline-runner")
role_name="Snow ADF pipeline runner $(printf '%s' "$role_id" | cut -c1-12)"
az role definition list --scope "$group_id" --custom-role-only true --subscription "$sub" \
  --query "[?name=='$role_id' || roleName=='$role_name'].{id:name,name:roleName,scopes:assignableScopes,permissions:permissions}" -o json
```

On an existing definition, verify the UUID, name and single assignable scope. Its one permission entry must contain exactly `Microsoft.DataFactory/factories/pipelines/createrun/action` and `Microsoft.DataFactory/factories/pipelineruns/read` in `actions`. The other action lists are empty. If a matching name has different settings, ask its owner to reconcile the definition.

When the definition is absent, the following command preserves the deterministic role ID for this installation. The public `infra/runtime-role.json` supplies the two allowed actions. Re-run the definition lookup before assigning the role.

```bash
role_body=$(python3 - "$group_id" "$role_name" <<'PY'
import json
import sys
from pathlib import Path

group_id, role_name = sys.argv[1:]
print(json.dumps({"properties": {
    "roleName": role_name,
    "description": "Start classic Azure Data Factory pipelines and read their run status.",
    "type": "CustomRole",
    "assignableScopes": [group_id],
    "permissions": [json.loads(Path("infra/runtime-role.json").read_text())],
}}))
PY
)
az rest --method put --subscription "$sub" --body "$role_body" \
  --url "https://management.azure.com$group_id/providers/Microsoft.Authorization/roleDefinitions/$role_id?api-version=2022-04-01"
```

After the readback matches, give the verified `role_id` and `factory_id` to whoever assigns the runtime principal. App-registration teams can now [assign the runtime app](use-app-registrations.md#configure-the-app-that-calls-data-factory).

## Verify the two Azure assignments

For managed identities, use the same shell as the identity and role checks above. Confirm the runtime assignment on the factory and Reader on the release identity’s own resource.

```bash
reader='acdd72a7-3385-48ef-bd42-f606fba81ae7'
ci_id=$(az identity show -g "$group" -n "$ci" --subscription "$sub" --query id -o tsv)
ci_principal=$(az identity show -g "$group" -n "$ci" --subscription "$sub" --query principalId -o tsv)
runtime_principal=$(az identity show -g "$group" -n "$runtime" --subscription "$sub" --query principalId -o tsv)
for principal in "$ci_principal" "$runtime_principal"; do
  az role assignment list --all --include-inherited --assignee-object-id "$principal" \
    --fill-principal-name false --fill-role-definition-name false --subscription "$sub" \
    --query '[].{id:id,principal:principalId,role:roleDefinitionId,scope:scope,condition:condition}' -o json
done
```

Each principal should have one unconditional assignment. For CI it is Reader on `ci_id`. For runtime it is the custom role on `factory_id`. The list covers assignments to those principals visible in this subscription. Review any group memberships, management-group grants and access in other subscriptions separately with the Azure access owner. [Check effective access to an Azure resource](https://learn.microsoft.com/en-us/azure/role-based-access-control/check-access)

Apply each missing grant at its exact scope after reviewing the principal and its current federated credentials. Restoring a missing grant gives the already-federated workload that access as soon as Azure propagates the change. The installer checks the corresponding `bind-ci.json` or `bind-runtime.json` in the same handoff directory. Obtain that record from the binding owner over your authenticated private channel. An Azure access owner can also verify the exact trust with its issuer, apply the reviewed repair, then repeat `resources --mode verify`.

```bash
ci_assignment=$(stable_id "$ci_id/$reader/$ci_principal")
```

If the verified CI identity is missing Reader on its own resource, approve this grant independently.

```bash
az role assignment create --assignee-object-id "$ci_principal" --assignee-principal-type ServicePrincipal \
  --role "$reader" --scope "$ci_id" --name "$ci_assignment" --subscription "$sub"
```

If the verified runtime identity is missing the reviewed factory role, approve this grant independently.

```bash
runtime_assignment=$(stable_id "$factory_id/$role_id/$runtime_principal")
az role assignment create --assignee-object-id "$runtime_principal" --assignee-principal-type ServicePrincipal \
  --role "$role_id" --scope "$factory_id" --name "$runtime_assignment" --subscription "$sub"
```

Repeat the assignment lookup. Match the entire scope, principal, role UUID and empty condition. The handoff records the actual assignment IDs, including an existing assignment that already grants the approved access.

## Bind and verify each federated credential

Each identity trusts a different workload. A federated identity credential (FIC) accepts a particular issuer, case-sensitive subject and audience on that identity.

| Identity and credential | Where the Azure identity owner gets the claims | Where the identity is used |
| --- | --- | --- |
| CI · `azure-devops` | The DevOps administrator supplies `prepare.json` from the ready private service connection `sc-snow-adf-deploy`. | The Snowflake connector requests an Entra token for resource `api://fd3f753b-eed3-462c-b6a7-a4b5bb650aad` and signs in as `<DATABASE>_CI`. |
| Runtime · `snowflake-runtime` | The Snowflake administrator supplies `snowflake.json` with verified foundation and identity, from `DESC SECRET <DATABASE>.API.ADF_IDENTITY`. | The private worker asks Entra for an access token with scope `https://management.azure.com/.default` and calls the authorized factory. |

To inspect either trust in the Azure portal, open **Managed Identities**, select the identity, then open **Settings → Federated credentials** and select its credential name. Compare the full issuer and subject in your portal with the values from the issuing service. Select a screenshot to enlarge it. Installation-specific values are masked. Use your own connection and secret for the full values.

**Release identity · `azure-devops`.** Match **Issuer URL** and **Subject identifier** to the values generated by the Azure DevOps service connection. In the installation shown, the issuer uses `login.microsoftonline.com` and the subject starts with `/eid1/`.

[![Release managed identity credential showing the Microsoft issuer, a masked service connection subject and the Azure AD token exchange audience.](../assets/managed-identity-release.png){ loading="lazy" }](../assets/managed-identity-release.png)

**Runtime identity · `snowflake-runtime`.** Match the same two fields to the output of `DESC SECRET` on the Snowflake WIF secret. The issuer uses `identity.snowflake.com` and the subject starts with `identity_`. Both credentials use the public audience `api://AzureADTokenExchange`.

[![Runtime managed identity credential showing the Snowflake issuer, a masked Snowflake subject and the same token exchange audience.](../assets/managed-identity-runtime.png){ loading="lazy" }](../assets/managed-identity-runtime.png)

In **Project settings → Service connections**, open the release connection. **Manage Managed Identity** links to its Azure identity. Compare the issuer and full subject here with the release identity’s federated credential. The deploy and smoke pipelines share this connection.

[![Azure DevOps ARM service connection showing Manage Managed Identity and the masked release issuer and subject.](../assets/devops-connection-managed.png){ loading="lazy" }](../assets/devops-connection-managed.png)

**Before the CI binding**, the DevOps owner checks the endpoint’s project, tenant, subscription and CI client ID. Under **Project settings → Service connections → sc-snow-adf-deploy → Security**, review the endpoint’s **User** and **Administrator** roles and any classic build or release pipelines that can use it. The pipeline permissions inventory covers YAML authorizations. A new endpoint must have **Open access** off and zero authorized pipeline IDs when its claims are handed to Azure. For adoption of an authorized endpoint, verify the existing deploy/smoke IDs, their private repository and YAML, the exact Library group and the enabled branch control. Limit who can edit these definitions, the repository, the endpoint and the group. [Azure Pipelines resource permissions](https://learn.microsoft.com/en-us/azure/devops/pipelines/policies/permissions?view=azure-devops)

The DevOps owner can read the endpoint’s generated values directly. Use the URL-encoded private project name. Preserve issuer and subject exactly, including case and trailing slashes.

```bash
project_url='https://dev.azure.com/<organization>/<project>'
ado_resource='499b84ac-1321-427f-aa17-267ca6975798'
az rest --method get --resource "$ado_resource" \
  --url "$project_url/_apis/serviceendpoint/endpoints?endpointNames=sc-snow-adf-deploy&api-version=7.1" \
  --query 'value[].{endpoint:id,tenant:authorization.parameters.tenantid,client:authorization.parameters.serviceprincipalid,issuer:authorization.parameters.workloadIdentityFederationIssuer,subject:authorization.parameters.workloadIdentityFederationSubject}' -o json
```

The Snowflake administrator uses the configured database. The following example uses `SNOW_ADF`.

```sql
DESC SECRET SNOW_ADF.API.ADF_IDENTITY
  ->> SELECT "workload_identity_federation_issuer" AS ISSUER,
             "workload_identity_federation_subject" AS SUBJECT FROM $1;
```

On a separate identity owner’s workstation, first set `sub` and `group` to the subscription UUID and resource group from the settings file. The Azure identity owner runs `bind-ci` or `bind-runtime` with the appropriate private handoffs. To review the native equivalent, set the four variables below for **one** identity at a time. List every credential first. An empty list permits creation after approval. Reuse an existing FIC only when it is the sole entry, its name matches, and the exact issuer, explicit subject and singleton audience match. An additional FIC, a claims-matching expression or a different tuple requires owner review.

```bash
identity_name='<the selected CI or runtime identity name>'
credential_name='<azure-devops or snowflake-runtime>'
issuer='<issuer from this credential’s issuing service>'
subject='<subject from the same service>'
az identity federated-credential list -g "$group" --identity-name "$identity_name" --subscription "$sub" \
  --query '[].{name:name,issuer:issuer,subject:subject,audiences:audiences,expression:claimsMatchingExpression}' -o json
```

For the single approved, absent credential, create it and repeat the list. Both FICs use the exchange audience `api://AzureADTokenExchange` in Azure public cloud. The tokens used to sign in to Snowflake and access ARM have their own destinations, as shown above. [Snowflake’s Microsoft Azure token resource](https://docs.snowflake.com/en/developer-guide/snowflake-rest-api/authentication)

```bash
az identity federated-credential create -g "$group" --identity-name "$identity_name" --name "$credential_name" \
  --issuer "$issuer" --subject "$subject" --audiences api://AzureADTokenExchange --subscription "$sub"
az identity federated-credential show -g "$group" --identity-name "$identity_name" --name "$credential_name" \
  --subscription "$sub" --query '{name:name,issuer:issuer,subject:subject,audiences:audiences}' -o json
```

**Before release authorization**, open **Approvals and checks** on the exact service connection. Require an enabled **Branch control** for `refs/heads/main`. If the API omits the enabled flag, inspect that exact check ID in the UI. A menu offering **Disable** confirms it is enabled. If it offers **Enable**, its owner must enable it and verify again. Supply `--confirmed-check-id <ID>` only after observing the enabled check. The installer also needs a readable current revision when the flag is missing. Configure repository pull-request policies separately and verify that the two release IDs are the only authorized YAML definitions after `finalize`. [Register the release pipelines](enroll-pipelines.md)

## Delegate federation on one identity

An Azure RBAC administrator can grant **Managed Identity Federated Identity Credential Contributor** on the resource ID of just the selected identity. Read the full built-in role and the delegate’s current access first. An operator who can add a federated credential can allow another workload to act as that identity, including its access to Snowflake or the factory.

```bash
fic_role='7e559ce2-48d7-4b27-9128-fa1b247f1308'
identity_id='<selected managed identity ARM resource ID>'
delegate_id='<Entra object ID of the approved user>'
az role definition list --name "$fic_role" --subscription "$sub" \
  --query '[].{name:roleName,permissions:permissions}' -o json
az role assignment list --assignee-object-id "$delegate_id" --scope "$identity_id" \
  --include-inherited --subscription "$sub" -o json
```

When the individual delegation is approved and missing, grant it and repeat the assignment lookup. Verify the delegate, role UUID and exact identity scope.

```bash
az role assignment create --assignee-object-id "$delegate_id" --assignee-principal-type User \
  --role "$fic_role" --scope "$identity_id" --subscription "$sub"
```

Some organizations separately delegate ownership of an **existing app registration** to an Entra user. An authorized Entra administrator can inspect, grant and read back that directory ownership with the commands below. This optional example applies to a corporate app registration. The standard Snow ADF bootstrap uses the two Azure managed identities and Snowflake’s existing publisher app.

```bash
app_object_id='<corporate app registration object ID>'
operator_id='<approved Entra user object ID>'
az ad app owner list --id "$app_object_id" --query '[].id' -o json
```

If the directory read succeeded, the approved user is absent and the app owner has authorized the delegation, add that user.

```bash
az ad app owner add --id "$app_object_id" --owner-object-id "$operator_id"
```

Read the owners again and confirm that the approved user's object ID is present.

```bash
az ad app owner list --id "$app_object_id" --query '[].id' -o json
```

## Confirm the Snowflake end of both trusts

The deployment login must have one active `AZURE` workload identity method with issuer `https://login.microsoftonline.com/<tenant-id>/v2.0` and the CI **principal ID** as subject. With the example database, a Snowflake administrator can check the service user as follows.

```sql
SHOW USER WORKLOAD IDENTITY AUTHENTICATION METHODS FOR USER SNOW_ADF_CI
  ->> SELECT "type", "status",
             TRY_PARSE_JSON("additional_info"::VARCHAR):issuer::VARCHAR AS ISSUER,
             TRY_PARSE_JSON("additional_info"::VARCHAR):subject::VARCHAR AS SUBJECT
      FROM $1;
SHOW GRANTS TO USER SNOW_ADF_CI;
```

The hosted `verify` job confirms the login and DCM project owner. To check the runtime trust without starting a pipeline, call `GET_PIPELINE_RUN` for a known factory run with the application caller role. [Trace both WIF exchanges](../tutorials/snowflake-wif.md) · [Deploy and verify the procedures](../tutorials/deploy-and-run.md)
