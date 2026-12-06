# Bootstrap federation outside Azure DevOps

Use this guide for an installation with two user-assigned managed identities. Each administrator runs their step on their own workstation and sends a small JSON file, called a *handoff*, to the next administrator. One person can cover several roles. Once the final check passes, Azure DevOps can deploy the procedures. For directory-owned applications, follow the separate app registration guide. [Use Entra app registrations](use-app-registrations.md)

## Agree on a target

Put the reviewed product source on the default `main` branch of a private Azure Repos repository. Record the full 40-character commit from that repository. Use a shell with Python 3.11 or later and `uv` for the installer. The Azure and DevOps administrators need Azure CLI, and the Snowflake administrator needs Snowflake CLI with a named connection. [Prepare the private repository](enroll-pipelines.md#put-the-product-on-private-main) · [Identity permissions](identity-access.md)

One administrator runs the configuration wizard from the private repository root. If another administrator has already sent you the settings file, use that file and go to your row in the handoff table.

```bash
uv run scripts/setup.py configure
```

The wizard asks for the existing factory, Snowflake account and warehouse, two managed identity names, DevOps folder and private source commit. It shows where it will save the settings. Share the same private `installation.yml` with each administrator through an authenticated internal channel. The default location is `~/.config/snow-adf/installation.yml`. [Installation settings and model](../reference/settings.md)

Each command defaults to `--mode plan`. This contacts the relevant service, shows the checks and previews changes. In `--mode apply`, read the native command or SQL and approve each change you intend. Use `--mode verify` for resources already in place. A completed step records its verified identifiers locally.

The command prints the private handoff directory. Transfer the named JSON files into that directory on the recipient’s machine. For a known destination, add `--handoffs "$HOME/.config/snow-adf/change-01"` to each command for this installation. Use a separate directory for each target and private source revision. Verify who supplied each file before approving the issuer, subject or principal it contains.

## Find your step

All administrators need the same settings file. The two Azure identity owners can finish their bindings independently once their inputs arrive. Send each completed record to the DevOps administrator for the final check as well as to the next person who needs it.

| Step | Administrator | Inputs in addition to the settings file | Output |
| --- | --- | --- | --- |
| `resources` | Azure resources and RBAC | None | `resources.json` |
| `entra` | Entra directory | None | `entra.json` |
| `prepare` | Azure DevOps project | `resources.json` | `prepare.json` |
| `snowflake` | Snowflake account | `resources.json` | `snowflake.json` |
| `bind-ci` | Azure CI identity | `resources.json`, `prepare.json` | `bind-ci.json` |
| `bind-runtime` | Azure runtime identity | `resources.json`, `snowflake.json` | `bind-runtime.json` |
| `finalize` | Azure DevOps project | All six JSON files | Verified release access |

## Establish the Azure identities

The Azure administrator runs the following commands while signed into the tenant and subscription in the settings.

```bash
uv run scripts/setup.py resources
uv run scripts/setup.py resources --mode apply
```

CI receives Reader on its own user-assigned managed identity. Runtime receives a custom role with two operations on the selected factory. Send the resulting `resources.json` to the Snowflake, DevOps and identity administrators. If identity management and RBAC belong to separate people, route the displayed native commands to the appropriate owners, then run `resources --mode verify`. [Azure role and assignment commands](identity-access.md)

The directory administrator can work independently. This step looks up Snowflake’s published enterprise application by its application ID. It creates a tenant service principal only if one is missing and the administrator approves.

```bash
uv run scripts/setup.py entra
uv run scripts/setup.py entra --mode apply
```

Send the verified `entra.json` to the DevOps administrator.

## Prepare the two issuing services

**Azure DevOps administrator.** Choose the GUI folder in the private settings. Confirm it is empty for a new installation. The script lists both definitions, their YAML paths and the source before registration. It registers missing definitions without starting them. It also prepares the manual ARM service connection and reads its issuer and subject.

```bash
uv run scripts/setup.py prepare
uv run scripts/setup.py prepare --mode apply
```

Before sending `prepare.json`, inspect the service connection’s **Security** and **Pipeline permissions**. Review the people and groups with **User** or **Administrator** access and any classic pipelines that can use it. A new endpoint has open access off and zero authorized YAML definitions. For an installation with the earlier agent-based bootstrap, complete the migration first. [Folder registration and migration](enroll-pipelines.md)

**Snowflake administrator.** Choose a local connection to the target account with `ACCOUNTADMIN` active. This step creates or verifies the database, schema, deployment user, grants, DCM project, stable WIF secret and network access. The deployment user is bound to the Azure CI identity’s **principal ID**. Send `snowflake.json` with the verified secret issuer and subject to the runtime identity administrator. DevOps needs the version with egress verified.

```bash
uv run scripts/setup.py snowflake --connection my_admin
uv run scripts/setup.py snowflake --connection my_admin --mode apply
```

You can review `--phase foundation`, `--phase identity` or `--phase egress` independently. Finish with `snowflake --connection my_admin --mode verify` to record all three readiness checks. Preserve the existing WIF secret during upgrades so its subject remains usable. [Follow the runtime exchange](../tutorials/snowflake-wif.md)

## Bind the two trusts

Each managed identity trusts a different issuer and subject. [Compare the two managed identity screens](identity-access.md#bind-and-verify-each-federated-credential). The Azure identity administrators preview the exact tuple from the issuing service, approve its creation if missing and send their verified results to DevOps.

```bash
uv run scripts/setup.py bind-ci
uv run scripts/setup.py bind-ci --mode apply

uv run scripts/setup.py bind-runtime
uv run scripts/setup.py bind-runtime --mode apply
```

Both federated credentials trust the assertion audience `api://AzureADTokenExchange`. During a procedure call, the worker asks Entra for an access token scoped to `https://management.azure.com/.default`. [How the two identities work](../explanation/federation.md)

## Authorize deployment

The DevOps administrator gathers all six handoffs, verifies the private Library settings and authorizes only the two registered pipeline IDs on the service connection. On the service connection, **Approvals and checks → Branch control** must allow `refs/heads/main` and be enabled.

```bash
uv run scripts/setup.py finalize
uv run scripts/setup.py finalize --mode apply
uv run scripts/setup.py finalize --mode verify
```

If Azure DevOps omits the check’s enabled status, the installer prints its ID. Open the exact service connection’s **Approvals and checks**, select the matching Branch control and inspect its menu. **Disable** is offered for an enabled check. If it offers **Enable**, have the resource owner enable it. After independently confirming the exact check, repeat the command with its numeric ID.

```bash
uv run scripts/setup.py finalize --mode apply --confirmed-check-id "$CHECK_ID"
uv run scripts/setup.py finalize --mode verify --confirmed-check-id "$CHECK_ID"
```

Keep write access to private `main`, the YAML definitions, the Library group and the service connection with the people authorized to change a release. After `finalize --mode verify` succeeds, open your chosen folder in **Pipelines → All**. You should see both `snow-adf-deploy` and `snow-adf-smoke`. The deployment tutorial starts with the hosted `verify` and `plan` runs. [Deploy the procedures](../tutorials/deploy-and-run.md#deploy-the-procedures)
