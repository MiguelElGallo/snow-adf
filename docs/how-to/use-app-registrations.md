# Use Entra app registrations for federation

Snow ADF can deploy and call Data Factory with two single-tenant **app registrations**. Use this route when your directory team owns application credentials. The standard `setup.py` workflow provisions two **user-assigned managed identities** and verifies their Azure resource IDs. For app registrations, the directory, Azure and DevOps administrators configure the bindings below. The Snowflake procedures and release commands are shared by both routes. [Managed identity setup](administrator-bootstrap.md) · [How the Power BI example compares](../explanation/federation.md#could-an-app-registration-call-data-factory)

Start with a reviewed private checkout on `main`, an existing factory, a Snowflake warehouse and administrators for Entra, Azure RBAC, Azure DevOps and Snowflake. The steps below finish with a deploy job and a status lookup. [Import the release](enroll-pipelines.md#put-the-product-on-private-main)

The application owner or an authorized Entra administrator manages the federated credentials. An Azure RBAC administrator grants the two service principals access at their resource scopes. Creating the custom factory role also requires permission to write role definitions at its assignable scope.

## Identify the two principals

In **Microsoft Entra ID → App registrations**, register a release app and a separate runtime app in the factory’s tenant. Use federated credentials for both. The client credentials flow requires no redirect URI, password or certificate. For each app, record the **Application (client) ID** from its Overview and the **Object ID** of its service principal from **Enterprise applications**. The app registration also has its own object ID, which identifies the application object when managing credentials through Microsoft Graph. [Microsoft’s app registration guide](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app) · [Application objects and service principals](https://learn.microsoft.com/en-us/entra/identity-platform/app-objects-and-service-principals)

| Where the value goes | Release app | Runtime app |
| --- | --- | --- |
| Application (client) ID | Azure DevOps ARM service connection | `RUNTIME_CLIENT_ID` in the release job |
| Enterprise application object ID | Snowflake service user’s Azure WIF subject and the scoped Azure Reader grant | Azure role assignment on the target factory |
| Issuer and subject trusted by the app | Exact values from the Azure DevOps service connection | Exact values from `DESC SECRET <DATABASE>.API.ADF_IDENTITY` |
| Audience on the app’s credential | `api://AzureADTokenExchange` | `api://AzureADTokenExchange` |

## Choose where the pipelines will run

One installation uses **one Azure DevOps service connection**. Deploy and smoke share it to sign in to Snowflake as the release principal. When either public procedure calls Data Factory, Snowflake uses the runtime app credential. It needs no Azure DevOps service connection.

- **New private project.** Use the shipped names `sc-snow-adf-deploy` and `snow-adf` for the connection and Library group. For an empty folder, enroll the two product YAML definitions with `register.py --definitions-only`. If they already exist, use `--verify-existing` with `--definitions-only` and record their IDs. [Folder enrollment](enroll-pipelines.md#select-and-inspect-a-dedicated-folder)
- **Alongside a managed-identity installation in the same project.** Create a second, distinctly named ARM service connection, a separate Library group, separate pipeline definitions and a separate Snowflake database. In the alternative installation’s private repository, set `inputs.azureSubscription` in `.ado/templates/release-job.yml` to the new connection name and `group` in `.ado/variables/runtime.yml` to the new Library group. Point the new definitions at this repository’s deploy and smoke YAML on private `main`. Give only those definitions access to the new resources.

## Configure deployment access

1. In a private Azure DevOps project, create an **Azure Resource Manager** service connection using **App registration or Managed identity (manual) → Workload identity federation**. Enter the **release app’s client ID**, directory ID and subscription. Leave **Grant access permission to all pipelines** unchecked and select **Keep as draft**. Open the draft and copy its generated issuer and full subject. [Azure DevOps manual connection setup](https://learn.microsoft.com/en-us/azure/devops/pipelines/release/configure-workload-identity?view=azure-devops)
2. Open the **release app registration → Certificates & secrets → Federated credentials → Add credential → Other issuer**. Enter those two values exactly, choose an explicit subject, and set the audience from the table. Give the release service principal enough visibility for the Azure CLI task to select the subscription. The test used **Reader on one resource** within the subscription. Once the credential and Reader assignment have propagated, return to Azure DevOps and select **Verify and save**. Snowflake grants the DCM deployment privileges. [Configure an external issuer](https://learn.microsoft.com/en-us/entra/workload-id/workload-identity-federation-create-trust)
3. In the target Entra tenant, verify the enterprise application for Snowflake’s published resource. The Snowflake bootstrap command below binds the dedicated service user to `TYPE = AZURE`, issuer `https://login.microsoftonline.com/<tenant-id>/v2.0`, and the **release service principal’s object ID**. Snowflake’s Azure WIF guide illustrates this binding with a managed identity. The app-registration result below was tested with the pinned Python connector. [Tenant enterprise application check](identity-access.md#check-the-enterprise-application-and-identity-names) · [Snowflake Azure WIF](https://docs.snowflake.com/en/user-guide/workload-identity-federation)

In **Project settings → Service connections**, the app-backed connection links to **Manage App registration**. Copy its issuer and entire subject from the live connection. Select a screenshot on this page to enlarge it. Installation-specific values are masked.

[![Azure DevOps ARM service connection showing Manage App registration and its masked federation settings.](../assets/devops-connection-app.png){ loading="lazy" }](../assets/devops-connection-app.png)

In Entra, check the release app’s **Explicit subject identifier** and token-exchange audience against that connection.

[![Release app registration showing the Microsoft issuer, the masked DevOps subject and the Azure AD token exchange audience.](../assets/entra-app-release.png){ loading="lazy" }](../assets/entra-app-release.png)

The Snowflake administrator can run the bootstrap module from the root of the reviewed release checkout with Python 3.11 or later and Snowflake CLI on the path. Select an existing warehouse, a dedicated target database name and a named local connection with `ACCOUNTADMIN`. Set these variables in the Snowflake administrator’s shell. Use the release **enterprise application** object ID for `RELEASE_SP_OBJECT_ID`.

```bash
export SNOWFLAKE_ACCOUNT='<organization>-<account>'
export SNOWFLAKE_DATABASE='<installation database>'
export SNOWFLAKE_WAREHOUSE='<existing warehouse>'
export SNOW_ADF_ADMIN_CONNECTION='<named admin connection>'
export ENTRA_TENANT_ID='<factory tenant UUID>'
export RELEASE_SP_OBJECT_ID='<release enterprise application object ID>'
```

```bash
BOOTSTRAP_MODE=plan python3 -c '
import os
from scripts import snowflake_admin, snowflake_deploy

config = snowflake_deploy.configuration()
config["connection"] = os.environ["SNOW_ADF_ADMIN_CONNECTION"]
snowflake_admin.run(
    config,
    os.environ["ENTRA_TENANT_ID"],
    os.environ["RELEASE_SP_OBJECT_ID"],
    mode=os.environ["BOOTSTRAP_MODE"],
)
'
```

Review the proposed SQL, then repeat with `BOOTSTRAP_MODE=apply` to approve individual changes. Repeat with `verify` to check the service user, roles, project, secret and egress. This module targets the database named in your environment. Use a distinct database when testing alongside an existing installation. [Snowflake bootstrap source](https://github.com/MiguelElGallo/snow-adf/blob/main/scripts/snowflake_admin.py)

## Configure the app that calls Data Factory

1. Run `DESC SECRET <DATABASE>.API.ADF_IDENTITY` as the Snowflake administrator. On the **runtime app registration**, add an **Other issuer** credential using the returned `workload_identity_federation_issuer` and `workload_identity_federation_subject`. Use an explicit subject and the audience in the table.
2. Assign the [two-action pipeline-runner role](https://github.com/MiguelElGallo/snow-adf/blob/main/infra/runtime-role.json) to the **runtime service principal’s object ID** at the **factory resource**. The Azure RBAC administrator can create or verify the definition using just the factory coordinates, then supply the role UUID and factory ARM resource ID. [Create or verify the factory runner role](identity-access.md#create-or-verify-the-factory-runner-role)

    In an Azure CLI session for the target subscription, set the three values below. Check the existing assignments first. Create the assignment only if it is missing, then repeat the list command and match the role and full factory scope.

    ```bash
    RUNTIME_SP_OBJECT_ID='<runtime enterprise application object ID>'
    ROLE_ID='<custom pipeline-runner role UUID>'
    FACTORY_ID='<factory ARM resource ID>'
    az role assignment list --assignee-object-id "$RUNTIME_SP_OBJECT_ID" \
      --scope "$FACTORY_ID" --query '[].{role:roleDefinitionId,scope:scope}' -o table
    ```

    ```bash
    az role assignment create --assignee-object-id "$RUNTIME_SP_OBJECT_ID" \
      --assignee-principal-type ServicePrincipal --role "$ROLE_ID" --scope "$FACTORY_ID"
    ```

3. In the private Library group you selected for this installation, set `ADF_SUBSCRIPTION_ID`, `ADF_RESOURCE_GROUP`, `ADF_FACTORY_NAME`, `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_DATABASE` and `SNOWFLAKE_WAREHOUSE`. Set `RUNTIME_CLIENT_ID` to the **runtime app’s client ID**. Restrict access to the group and connection to the deploy and smoke definitions, review access by users and classic pipelines, and enable the server-side branch control on the connection for private `main`. [Folder enrollment](enroll-pipelines.md#select-and-inspect-a-dedicated-folder) · [Target settings](../reference/settings.md) · [Access checks](identity-access.md#bind-and-verify-each-federated-credential)
4. With the connection, Library group and both credentials in place, continue at **Deploy the procedures** in the deployment tutorial. Follow its single sequence for `verify`, `plan`, `deploy` and the first SQL call. If you already have a run ID, its status-only path lets you verify the installation without starting a new run. [Deploy the procedures](../tutorials/deploy-and-run.md#deploy-the-procedures)

The runtime app’s **Issuer** comes from Snowflake. Compare the full subject from the secret to the credential’s **Value** field. Its audience is the same one used by the release app.

[![Runtime app registration showing the Snowflake issuer, its masked identity subject and the Azure AD token exchange audience.](../assets/entra-app-runtime.png){ loading="lazy" }](../assets/entra-app-runtime.png)

## What was verified for 0.2.0

Release 0.3.0 updates the documentation. The results below come from the 0.2.0 deployment test.

A Microsoft-hosted Azure Pipelines job used the release app, Snowflake CLI 3.35.0 and Snowflake Python Connector 4.8.1 to deploy into the `API` schema of a separate Snowflake test database. Query and login history confirmed the dedicated service user used workload identity authentication. Deployments ran with the installation’s owner role. The smoke checks used its caller role.

| Check | Observed result |
| --- | --- |
| Install 0.1.0 through the app-backed connection | DCM planned five changes. The deployment succeeded and a second plan reported zero drift. All three live procedure bodies matched the rendered 0.1.0 Git source. |
| Upgrade the same test schema to 0.2.0 | DCM planned three procedure changes. All three stored bodies matched the rendered 0.2.0 source, including the updated Python docstrings. The worker contained the runtime app’s client ID, and the next plan reported zero drift. |
| Call Data Factory from the upgraded procedures | `TRIGGER_PIPELINE` returned a new run ID for a control-flow-only ADF pipeline. `GET_PIPELINE_RUN` reported `Succeeded`. A separate Azure Resource Manager request matched all five returned fields (`runId`, `pipelineName`, `status`, `runStart` and `runEnd`). The app-backed status procedure also read a known failed run during testing. |
| Check the existing managed-identity installation | Its hosted verification succeeded, and its status procedure matched ARM on a known failed run. All three original procedure definitions retained their pre-test hashes after the upgrade in the separate database. |
