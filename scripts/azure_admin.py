"""Plan or apply one Azure or Entra administrator's part of an installation."""

import json
from uuid import UUID

if __package__:
    from . import azure_setup as arm
else:
    import azure_setup as arm

SNOWFLAKE_APP = "fd3f753b-eed3-462c-b6a7-a4b5bb650aad"
CREDENTIALS = {"ci": "azure-devops", "runtime": "snowflake-runtime"}


def enterprise_app(cli, tenant_id):
    """Check the tenant-local Snowflake service principal and handle a missing instance in the selected mode."""

    def tenant():
        active = cli.read(
            "account",
            "show",
            "--query",
            "tenantId",
            purpose=f"Confirm the active Azure CLI directory is tenant {tenant_id}.",
        )
        if str(UUID(active)) != tenant_id:
            raise ValueError(
                f"Sign Azure CLI into tenant {tenant_id} before performing directory operations."
            )

    def lookup():
        tenant()
        rows = cli.read(
            "ad",
            "sp",
            "list",
            "--all",
            "--filter",
            f"appId eq '{SNOWFLAKE_APP}'",
            "--query",
            "[].{id:id,appId:appId,enabled:accountEnabled}",
            purpose=f"Look up the tenant-local instance of Snowflake's published application {SNOWFLAKE_APP}.",
        )
        if not rows:
            return None
        row = rows[0]
        if (
            len(rows) != 1
            or row["appId"] != SNOWFLAKE_APP
            or row["enabled"] is not True
        ):
            raise ValueError(
                "Snowflake's published application must have exactly one enabled service principal."
            )
        return {
            "tenantId": tenant_id,
            "appId": SNOWFLAKE_APP,
            "principalId": str(UUID(row["id"])),
            "enabled": True,
        }

    found = lookup()
    if found is None:
        cli.change(
            "ad",
            "sp",
            "create",
            "--id",
            SNOWFLAKE_APP,
            "--query",
            "{id:id,appId:appId,enabled:accountEnabled}",
            purpose=f"Create the local service principal for Snowflake application {SNOWFLAKE_APP} in tenant {tenant_id}.",
            recheck=lambda: lookup() is None,
        )
        if cli.mode == "apply":
            found = arm.wait_for(
                lookup, "Entra has not confirmed the Snowflake enterprise application."
            )
    if found:
        print(
            f"Verified enabled enterprise application {SNOWFLAKE_APP}; tenant principal {found['principalId']}."
        )
    return found


def target(settings, subscription):
    """Build the resource group and factory IDs and validate the two managed identity names."""
    group = settings["ADF_RESOURCE_GROUP"]
    factory = settings["ADF_FACTORY_NAME"]
    names = {
        "ci": settings.get("ADF_CI_IDENTITY_NAME", arm.CI_DEFAULT),
        "runtime": settings.get("ADF_RUNTIME_IDENTITY_NAME", arm.RUNTIME_DEFAULT),
    }
    for value in (group, factory, *names.values()):
        if (
            not isinstance(value, str)
            or not value.strip()
            or value != value.strip()
            or any(c in value for c in "/\\?#<>\r\n")
        ):
            raise ValueError(
                "Provide existing Azure target coordinates and valid managed identity names."
            )
    if names["ci"].casefold() == names["runtime"].casefold():
        raise ValueError(
            "Choose different names for the CI and runtime managed identities."
        )
    group_id = f"/subscriptions/{subscription}/resourceGroups/{group}"
    return (
        group_id,
        f"{group_id}/providers/Microsoft.DataFactory/factories/{factory}",
        names,
    )


def subscription_account(cli, tenant_id):
    """Require an enabled subscription in the selected tenant and return its account record."""
    account = cli.read(
        "account",
        "show",
        "--query",
        "{id:id,name:name,tenantId:tenantId,state:state}",
        purpose=f"Verify subscription {cli.subscription} is enabled in the agreed tenant {tenant_id}.",
    )
    if (
        str(UUID(account["id"])) != cli.subscription
        or str(UUID(account["tenantId"])) != tenant_id
        or account["state"] != "Enabled"
    ):
        raise ValueError(
            "Azure CLI did not resolve the agreed tenant and enabled subscription."
        )
    return account


def check_existing_binding(mode, purpose, identity, trust, proof):
    """Restoring RBAC on a federated principal extends the source workload's access."""
    if proof is not None:
        if proof.get("identityResourceId", "").casefold() != identity[
            "id"
        ].casefold() or (
            proof.get("issuer"),
            proof.get("subject"),
            proof.get("audience"),
        ) != (trust["issuer"], trust["subject"], arm.AUDIENCE):
            raise ValueError(
                f"The verified {purpose} binding differs from the current identity or its trust."
            )
        return
    message = (
        f"Restoring rights on {identity['name']} would grant access to an existing federated workload. "
        f"Verify this issuer and subject with its source administrator and supply the matching bind-{purpose} handoff, "
        "or have the Azure access owner apply the reviewed scoped grant and rerun verification."
    )
    if mode == "apply":
        raise ValueError(message)
    print(message)


def resources(cli, settings, tenant_id, bindings=None):
    """Inspect the factory, identities and RBAC, then plan or apply missing resources and assignments."""
    account = subscription_account(cli, tenant_id)
    group_id, factory_id, names = target(settings, cli.subscription)
    group = settings["ADF_RESOURCE_GROUP"]
    factory = cli.read(
        "resource",
        "show",
        "--ids",
        factory_id,
        "--query",
        "{id:id,location:location,type:type}",
        purpose=f"Read the existing classic Data Factory {factory_id} and its deployment region.",
    )
    if (
        factory["id"].casefold() != factory_id.casefold()
        or factory["type"].casefold() != "microsoft.datafactory/factories"
        or not factory["location"]
    ):
        raise ValueError(
            "The factory ID, type or region differs from the intended existing classic Data Factory."
        )
    factory_id = factory["id"]

    def provider():
        return cli.read(
            "provider",
            "show",
            "-n",
            "Microsoft.ManagedIdentity",
            "--query",
            "registrationState",
            purpose="Check registration of the Managed Identity resource provider.",
        )

    registration = provider()
    if registration not in {"Registered", "Registering", "NotRegistered"}:
        raise ValueError(
            f"Managed Identity provider state {registration!r} requires subscription-owner review."
        )
    role_id, role_body = arm.role_definition(cli, group_id, factory_id)
    identities = {}
    assignments = {}
    existing_trust = {}
    for purpose, name in names.items():
        item = arm.identity(cli, group_id, factory_id, name, purpose)
        identities[purpose] = item
        if item:
            if item["tenantId"] != tenant_id:
                raise ValueError(f"Managed identity {name} belongs to another tenant.")
            # Inventory trust before granting access to a pre-existing identity.
            existing_trust[purpose] = arm.credential(
                cli, group, name, CREDENTIALS[purpose]
            )
            scope = item["id"] if purpose == "ci" else factory_id
            role = arm.READER_ROLE if purpose == "ci" else role_id
            assignments[purpose] = arm.assignment(cli, item["principalId"], scope, role)
            if existing_trust[purpose] and not assignments[purpose]:
                stage = "bind-" + purpose
                proof = (
                    bindings(stage)
                    if callable(bindings)
                    else (bindings or {}).get(stage)
                )
                check_existing_binding(
                    cli.mode,
                    purpose,
                    item,
                    existing_trust[purpose],
                    proof,
                )
    if registration == "NotRegistered":
        cli.change(
            "provider",
            "register",
            "-n",
            "Microsoft.ManagedIdentity",
            "--wait",
            purpose=f"Register Microsoft.ManagedIdentity in subscription {cli.subscription}.",
            recheck=lambda: provider() == "NotRegistered",
        )
    if (
        registration != "Registered"
        and cli.mode == "apply"
        and provider() != "Registered"
    ):
        raise ValueError(
            "Provider registration is pending. Rerun after its state becomes Registered."
        )
    if role_body is not None:
        # Keep the deterministic role ID used by existing installations.
        url = f"{arm.ARM}{group_id}/providers/Microsoft.Authorization/roleDefinitions/{role_id}?api-version=2022-04-01"
        cli.change(
            "rest",
            "--method",
            "put",
            "--url",
            url,
            "--body",
            json.dumps(role_body),
            purpose=f"Create the two-action custom role {role_id} with assignable scope {group_id}.",
            recheck=lambda: (
                arm.role_definition(cli, group_id, factory_id)[1] is not None
            ),
        )
        if cli.mode == "apply":
            arm.wait_for(
                lambda: (
                    role_id
                    if arm.role_definition(cli, group_id, factory_id)[1] is None
                    else None
                ),
                "Azure has not confirmed the scoped custom role.",
            )
    result = {
        "tenantId": tenant_id,
        "subscriptionId": cli.subscription,
        "subscriptionName": account["name"],
        "factoryId": factory_id,
        "runtimeRoleId": role_id,
    }
    for purpose, name in names.items():
        item = identities[purpose]
        if item is None:

            def lookup(name=name, purpose=purpose):
                return arm.identity(cli, group_id, factory_id, name, purpose)

            cli.change(
                "identity",
                "create",
                "-g",
                group,
                "-n",
                name,
                "-l",
                factory["location"],
                "--tags",
                f"snow-adf-installation={arm.installation(factory_id)}",
                f"snow-adf-identity={purpose}",
                purpose=f"Create the {purpose} managed identity {name} in {group_id} ({factory['location']}).",
                recheck=lambda: lookup() is None,
            )
            if cli.mode == "apply":
                item = arm.wait_for(
                    lookup, f"Azure has not confirmed managed identity {name}."
                )
        role = arm.READER_ROLE if purpose == "ci" else role_id
        intended_id = f"{group_id}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{name}"
        scope = intended_id if purpose == "ci" else factory_id
        if item is None:
            # Fresh UAMIs receive their actual principal IDs from Azure after creation.
            cli.change(
                "role",
                "assignment",
                "create",
                "--assignee-object-id",
                f"<{purpose} principal ID>",
                "--assignee-principal-type",
                "ServicePrincipal",
                "--role",
                role,
                "--scope",
                scope,
                purpose=f"After Azure allocates the {purpose} principal ID, grant role {role} at {scope}.",
            )
            continue
        if item["tenantId"] != tenant_id:
            raise ValueError(f"Managed identity {name} belongs to another tenant.")
        assignment_id = assignments.get(purpose)
        if assignment_id is None:
            trust = existing_trust.get(purpose)

            def verify_identity(item=item, name=name, purpose=purpose, trust=trust):
                current = arm.read_identity(cli, group_id, factory_id, name, purpose)
                if (
                    current["tenantId"],
                    current["clientId"],
                    current["principalId"],
                ) != (tenant_id, item["clientId"], item["principalId"]):
                    raise ValueError(f"Identity {name} changed during resource setup.")
                claims = (trust["issuer"], trust["subject"]) if trust else None
                current_trust = arm.credential(
                    cli, group, name, CREDENTIALS[purpose], claims
                )
                if bool(current_trust) != bool(trust):
                    raise ValueError(
                        f"Federated credentials on {name} changed while reviewing the role assignment."
                    )

            assignment_id = arm.grant(
                cli,
                item["principalId"],
                scope,
                role,
                verify_identity=verify_identity,
                trust=trust,
            )
        result[purpose + "ResourceId"] = item["id"]
        result[purpose + "ClientId"] = item["clientId"]
        result[purpose + "PrincipalId"] = item["principalId"]
        if assignment_id:
            result[purpose + "AssignmentId"] = assignment_id
    if len(
        {result.get("ciPrincipalId"), result.get("runtimePrincipalId")}
    ) == 1 and result.get("ciPrincipalId"):
        raise ValueError(
            "Azure returned the same principal for both managed identities."
        )
    if not all(p + "AssignmentId" in result for p in names) or (
        cli.mode == "plan" and (registration != "Registered" or role_body is not None)
    ):
        print("The Azure resource handoff is pending the identified prerequisites.")
        return None
    return result


def bind(cli, settings, tenant_id, purpose, azure, source):
    """Reconcile one managed identity's credential with the issuer and subject in its source handoff."""
    group_id, factory_id, names = target(settings, cli.subscription)
    if azure is None or source is None:
        if cli.mode == "plan":
            print(
                f"The {purpose} binding needs the Azure resource handoff and its issuing service's validated handoff."
            )
            return None
        raise ValueError(
            f"Supply the verified Azure and source handoffs before binding {purpose}."
        )
    if (
        azure["tenantId"] != tenant_id
        or azure["subscriptionId"] != cli.subscription
        or azure["factoryId"].casefold() != factory_id.casefold()
        or source["tenantId"] != tenant_id
    ):
        raise ValueError(
            "The Azure and source handoffs belong to another target or tenant."
        )
    if purpose == "ci":
        if (
            source.get("trustBindingReady") is not True
            or source["subscriptionId"] != cli.subscription
            or source["ciClientId"] != azure["ciClientId"]
        ):
            raise ValueError(
                "The DevOps endpoint handoff lacks verified controls or belongs to another identity or subscription."
            )
        UUID(source["endpointId"])
    else:
        db = settings["SNOWFLAKE_DATABASE"].upper()
        if (
            source.get("identityReady") is not True
            or source.get("foundationReady") is not True
            or source["account"].casefold() != settings["SNOWFLAKE_ACCOUNT"].casefold()
            or source["ciPrincipalId"] != azure["ciPrincipalId"]
            or source["database"] != db
            or source["schema"] != "API"
            or source["secretName"] != f"{db}.API.ADF_IDENTITY"
        ):
            raise ValueError(
                "The Snowflake handoff lacks verified foundation/secret ownership or belongs to another installation."
            )
    issuer, subject = source["issuer"], source["subject"]
    arm.validate_trust_input(issuer, subject)
    # A delegated FIC administrator only needs access on the selected UAMI.
    # No factory, subscription RBAC inventory, DevOps or Snowflake reads here.
    subscription_account(cli, tenant_id)
    name = names[purpose]
    group = settings["ADF_RESOURCE_GROUP"]
    credential_name = CREDENTIALS[purpose]

    def read_binding():
        identity = arm.read_identity(cli, group_id, factory_id, name, purpose)
        if (
            identity["id"].casefold() != azure[purpose + "ResourceId"].casefold()
            or identity["clientId"] != azure[purpose + "ClientId"]
            or identity["principalId"] != azure[purpose + "PrincipalId"]
            or identity["tenantId"] != tenant_id
        ):
            raise ValueError(
                "The live managed identity differs from the approved Azure handoff."
            )
        return arm.credential(cli, group, name, credential_name, (issuer, subject))

    found = read_binding()
    if found is None:
        cli.change(
            "identity",
            "federated-credential",
            "create",
            "-g",
            group,
            "--identity-name",
            name,
            "--name",
            credential_name,
            "--issuer",
            issuer,
            "--subject",
            subject,
            "--audiences",
            arm.AUDIENCE,
            purpose=f"Bind {azure[purpose + 'ResourceId']} to the verified {purpose} issuer and exact subject.",
            recheck=lambda: read_binding() is None,
        )
        if cli.mode == "plan":
            return None
        arm.wait_for(
            read_binding, f"Azure has not confirmed the exact {purpose} credential."
        )
    return {
        "identityResourceId": azure[purpose + "ResourceId"],
        "issuer": issuer,
        "subject": subject,
        "audience": arm.AUDIENCE,
    }


def run(settings, action, *, mode, tenant_id, azure=None, source=None, confirm=None):
    """Return only verified public handoff fields. The coordinator stores the envelope."""
    tenant_id = str(UUID(tenant_id))
    if action == "entra":
        return enterprise_app(arm.AzureCLI(None, mode, confirm), tenant_id)
    cli = arm.AzureCLI(str(UUID(settings["ADF_SUBSCRIPTION_ID"])), mode, confirm)
    if action == "resources":
        return resources(cli, settings, tenant_id, bindings=source)
    if action in {"bind-ci", "bind-runtime"}:
        return bind(
            cli, settings, tenant_id, action.removeprefix("bind-"), azure, source
        )
    raise ValueError("Choose resources, entra, bind-ci or bind-runtime.")
