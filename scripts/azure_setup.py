"""Attach federated CI and runtime identities to an existing classic Data Factory."""

import argparse
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

if __package__:
    from .operator_log import announce
else:
    from operator_log import announce

ARM = "https://management.azure.com"
READER_ROLE = "acdd72a7-3385-48ef-bd42-f606fba81ae7"
AUDIENCE = "api://AzureADTokenExchange"
ROLE_FILE = Path(__file__).resolve().parents[1] / "infra" / "runtime-role.json"
CI_DEFAULT = "id-snow-adf-ci"
RUNTIME_DEFAULT = "id-snow-adf-runtime"


def az(*arguments, purpose, write=False):
    subscription = str(UUID(os.environ["ADF_SUBSCRIPTION_ID"]))
    command = [
        "az",
        *arguments,
        "--subscription",
        subscription,
        "--only-show-errors",
        "-o",
        "json",
    ]
    announce(command, purpose, write=write)
    result = subprocess.run(
        command,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Azure CLI request failed.")
    return json.loads(result.stdout) if result.stdout.strip() else None


def installation(factory_id):
    return str(uuid5(NAMESPACE_URL, factory_id.casefold() + "/snow-adf"))


def describe_role(role_id):
    name = "Reader" if role_id == READER_ROLE else "Data Factory pipeline runner"
    return f"{name} ({role_id})"


def identity_ids(purpose, identity):
    return {
        purpose + "ClientId": str(UUID(identity["clientId"])),
        purpose + "PrincipalId": str(UUID(identity["principalId"])),
    }


def require_ownership(identity, factory_id, purpose):
    tags = identity.get("tags") or {}
    if (
        tags.get("snow-adf-installation") != installation(factory_id)
        or tags.get("snow-adf-identity") != purpose
    ):
        raise ValueError(
            f"Existing identity {identity['name']} belongs to another installation."
        )


def existing_role(group_id, factory_id):
    """Only reuse the same definition with exactly the reviewed permissions and scope."""
    role_id = str(uuid5(NAMESPACE_URL, factory_id.casefold() + "/pipeline-runner"))
    role_name = f"Snow ADF pipeline runner {role_id[:12]}"
    permissions = json.loads(ROLE_FILE.read_text())
    roles = az(
        "role",
        "definition",
        "list",
        "--scope",
        group_id,
        "--custom-role-only",
        "true",
        purpose=f"Check whether custom role '{role_name}' ({role_id}) exists and has exactly the required permissions at {group_id}.",
    )
    for role in roles:
        if role["name"] != role_id and role["roleName"] != role_name:
            continue
        actual = role["permissions"]
        if (
            role["name"] != role_id
            or role["roleName"] != role_name
            or {s.casefold() for s in role["assignableScopes"]} != {group_id.casefold()}
            or len(actual) != 1
            or any(
                set(actual[0].get(k) or []) != set(v) for k, v in permissions.items()
            )
            or actual[0].get("condition")
        ):
            raise ValueError(
                f"Existing custom role {role_name} differs from the expected definition."
            )
        print(
            f"Custom role '{role_name}' ({role_id}) exists and will be reused. "
            f"Assignable scope {group_id}. Actions: {', '.join(permissions['actions'])}.",
            flush=True,
        )
        return role_id, None
    print(
        f"Custom role '{role_name}' ({role_id}) is missing. Apply will create its definition with assignable "
        f"scope {group_id} and actions {', '.join(permissions['actions'])}.",
        flush=True,
    )
    body = {
        "properties": {
            "roleName": role_name,
            "description": "Start classic Azure Data Factory pipelines and read their run status.",
            "type": "CustomRole",
            "assignableScopes": [group_id],
            "permissions": [permissions],
        }
    }
    return role_id, body


def has_expected_assignment(identity, scope, role_id):
    assignments = az(
        "role",
        "assignment",
        "list",
        "--all",
        "--include-inherited",
        "--assignee-object-id",
        identity["principalId"],
        "--fill-principal-name",
        "false",
        "--fill-role-definition-name",
        "false",
        purpose=f"Read direct and inherited Azure roles for {identity['name']} (principal {identity['principalId']}) "
        f"to check its assignment of {describe_role(role_id)} at {scope}.",
    )
    for item in assignments:
        actual_role = item["roleDefinitionId"].rsplit("/", 1)[-1].lower()
        if (
            item["scope"].casefold() != scope.casefold()
            or actual_role != role_id
            or item.get("condition")
        ):
            raise ValueError(
                f"Identity {identity['name']} has an unexpected role {actual_role} at {item['scope']}. "
                f"Expected {describe_role(role_id)} at {scope}."
            )
    if assignments:
        print(
            f"The assignment of {describe_role(role_id)} to {identity['name']} (principal {identity['principalId']}) "
            f"at {scope} exists and will be reused.",
            flush=True,
        )
    else:
        print(
            f"Assignment is missing. Apply will grant {describe_role(role_id)} to {identity['name']} "
            f"(principal {identity['principalId']}) at {scope}.",
            flush=True,
        )
    return bool(assignments)


def assign_role(identity, scope, role_id):
    principal = identity["principalId"]
    assignment_name = str(
        uuid5(NAMESPACE_URL, f"{scope.casefold()}/{role_id}/{principal}")
    )
    for attempt in range(10):
        try:
            az(
                "role",
                "assignment",
                "create",
                "--assignee-object-id",
                principal,
                "--assignee-principal-type",
                "ServicePrincipal",
                "--role",
                role_id,
                "--scope",
                scope,
                "--name",
                assignment_name,
                purpose=f"Grant {describe_role(role_id)} to {identity['name']} (client {identity['clientId']}, principal {principal}) "
                f"only at {scope}. The assignment ID is {assignment_name}.",
                write=True,
            )
            assignment_url = f"{ARM}{scope}/providers/Microsoft.Authorization/roleAssignments/{assignment_name}"
            live = az(
                "rest",
                "--method",
                "get",
                "--url",
                assignment_url + "?api-version=2022-04-01",
                purpose=f"Read the new role assignment {assignment_name} from Azure and verify its principal, role and scope.",
            )["properties"]
            if (
                live["principalId"].lower() != principal.lower()
                or live["roleDefinitionId"].rsplit("/", 1)[-1].lower() != role_id
                or live["scope"].casefold() != scope.casefold()
            ):
                raise ValueError(
                    f"Role assignment readback failed for {identity['name']}."
                )
            print(
                f"Azure confirmed assignment {assignment_name} granting principal {principal} "
                f"{describe_role(role_id)} at {scope}.",
                flush=True,
            )
            return
        except RuntimeError as error:
            transient = (
                "RoleDefinitionDoesNotExist",
                "RoleAssignmentNotFound",
                "PrincipalNotFound",
                "doesn't exist",
            )
            if attempt == 9 or not any(marker in str(error) for marker in transient):
                raise
            time.sleep(6)


def configure_identities(group, factory, names, preview=False, expected_trust=None):
    group_id = "/".join(factory["id"].split("/")[:5])
    factory_id = factory["id"]
    namespace = "Microsoft.ManagedIdentity"
    provider = az(
        "provider",
        "show",
        "-n",
        namespace,
        "--query",
        "registrationState",
        purpose=f"Check whether the subscription has registered {namespace} to create user-assigned managed identities.",
    )
    if provider != "Registered":
        print(
            f"{namespace} registration state is {provider}. Apply will register this provider.",
            flush=True,
        )
        if not preview:
            az(
                "provider",
                "register",
                "-n",
                namespace,
                "--wait",
                write=True,
                purpose=f"Register {namespace} in subscription {os.environ['ADF_SUBSCRIPTION_ID']} and wait for it to be ready.",
            )
            print(f"Azure completed registration of {namespace}.", flush=True)
    else:
        print(f"{namespace} is registered and ready to reuse.", flush=True)

    inventory = az(
        "resource",
        "list",
        "-g",
        group,
        "--resource-type",
        f"{namespace}/userAssignedIdentities",
        "--query",
        "[].name",
        purpose=f"Find existing managed identity names in resource group {group}.",
    )
    present = {name.casefold() for name in inventory}
    print(f"Found {len(present)} managed identities in {group}.", flush=True)
    identities = {}
    role_id, role_body = existing_role(group_id, factory_id)
    needed_roles = {}
    for purpose, name in names.items():
        runtime = purpose == "runtime"
        identity_scope = (
            f"{group_id}/providers/{namespace}/userAssignedIdentities/{name}"
        )
        scope = factory_id if runtime else identity_scope
        expected = role_id if runtime else READER_ROLE
        if name.casefold() in present:
            existing = az(
                "identity",
                "show",
                "-g",
                group,
                "-n",
                name,
                purpose=f"Read {purpose} identity {name}, its identifiers and ownership tags before reusing it.",
            )
            require_ownership(existing, factory_id, purpose)
            identities[purpose] = existing
            print(
                f"Managed identity {name} exists and will be reused. Client ID {existing['clientId']}, "
                f"principal ID {existing['principalId']}, resource ID {existing['id']}.",
                flush=True,
            )
            needed_roles[purpose] = not has_expected_assignment(
                existing, scope, expected
            )
            if preview:
                options = (expected_trust or {}).get(purpose, {})
                credential_name = "snowflake-runtime" if runtime else "azure-devops"
                inspect_trust(group, existing, credential_name, **options)
        else:
            location = (
                factory.get("location")
                or "the existing factory's region once available"
            )
            print(
                f"Managed identity {name} is missing. Apply will create it in {location} at {identity_scope}. "
                f"Azure will allocate its client and principal IDs. Apply will grant {describe_role(expected)} only at {scope}.",
                flush=True,
            )
            if preview:
                source = (
                    "Snowflake's DESCRIBE SECRET"
                    if runtime
                    else "the Azure DevOps service connection"
                )
                print(
                    f"{name} has no federated credential yet. Apply will use the issuer and subject returned by "
                    f"{source} with audience {AUDIENCE}.",
                    flush=True,
                )

    if preview:
        print("Read-only Azure preview complete.", flush=True)
        observed = {}
        for purpose, identity in identities.items():
            observed.update(identity_ids(purpose, identity))
        return observed

    if role_body is not None:
        url = f"{ARM}{group_id}/providers/Microsoft.Authorization/roleDefinitions/{role_id}"
        az(
            "rest",
            "--method",
            "put",
            "--url",
            url + "?api-version=2022-04-01",
            "--body",
            json.dumps(role_body),
            purpose=f"Create custom role {role_id} with the two displayed Data Factory actions and {group_id} "
            "as its only assignable scope. This step grants no principal access.",
            write=True,
        )
        print(f"Azure created the custom role definition {role_id}.", flush=True)

    output = {}
    for purpose, name in names.items():
        identity = identities.get(purpose)
        if identity is None:
            identity = az(
                "identity",
                "create",
                "-g",
                group,
                "-n",
                name,
                "-l",
                factory["location"],
                "--tags",
                f"snow-adf-installation={installation(factory_id)}",
                f"snow-adf-identity={purpose}",
                purpose=f"Create the dedicated {purpose} managed identity {name} in {group} at {factory['location']}. "
                "Azure will allocate its Entra service principal and client ID without a client secret.",
                write=True,
            )
            print(
                f"Azure created {name}. Client ID {identity['clientId']}, principal ID {identity['principalId']}, "
                f"resource ID {identity['id']}.",
                flush=True,
            )
        if needed_roles.get(purpose, True):
            scope = identity["id"] if purpose == "ci" else factory_id
            assign_role(identity, scope, READER_ROLE if purpose == "ci" else role_id)
        output.update(identity_ids(purpose, identity))
    return output


def validate_trust_input(issuer_url, subject, name):
    issuer = urlsplit(issuer_url)
    if (
        issuer.scheme != "https"
        or not issuer.hostname
        or issuer.username
        or issuer.password
        or issuer.query
        or issuer.fragment
    ):
        raise ValueError(
            "The issuer must be the HTTPS issuer URL returned by the identity provider."
        )
    if (
        not isinstance(subject, str)
        or not subject.strip()
        or subject != subject.strip()
    ):
        raise ValueError(
            "Use the exact nonempty subject returned by the identity provider."
        )
    if re.fullmatch(r"eyJ[\w-]+\.[\w-]+\.[\w-]+", subject):
        raise ValueError("Supply the subject identifier from the identity provider.")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{2,119}", name):
        raise ValueError(
            "Use a valid Azure federated credential name (3 to 120 characters)."
        )


def verify_trust(group, identity, name, issuer=None, subject=None):
    credential = az(
        "identity",
        "federated-credential",
        "show",
        "-g",
        group,
        "--identity-name",
        identity["name"],
        "--name",
        name,
        purpose=f"Check the exact issuer, subject and audience on {identity['name']}/{name}.",
    )
    expected = {"audiences": [AUDIENCE]}
    if issuer is not None and subject is not None:
        expected.update(issuer=issuer, subject=subject)
    if credential.get("claimsMatchingExpression") or not isinstance(
        credential.get("subject"), str
    ):
        raise ValueError(
            f"Credential {name} has a different trust model. An exact subject is required."
        )
    validate_trust_input(credential["issuer"], credential["subject"], name)
    print(
        f"Federated credential {name} exists on {identity['name']}. Issuer {credential.get('issuer')}, "
        f"subject {credential.get('subject')}, audiences {credential.get('audiences')}.",
        flush=True,
    )
    if any(credential.get(k) != v for k, v in expected.items()):
        raise ValueError(f"Credential {name} differs from the requested exact trust.")
    if issuer is None:
        print(
            "Apply will compare issuer and subject with the source metadata before reusing this trust.",
            flush=True,
        )
    else:
        print(
            "Issuer, subject and audience match. Apply can reuse this trust.",
            flush=True,
        )


def inspect_trust(group, identity, name, issuer=None, subject=None):
    credentials = az(
        "identity",
        "federated-credential",
        "list",
        "-g",
        group,
        "--identity-name",
        identity["name"],
        purpose=f"List the federated credentials on {identity['name']} before selecting or creating {name}.",
    )
    other = [c["name"] for c in credentials if c["name"].casefold() != name.casefold()]
    if other:
        raise ValueError(
            f"Identity {identity['name']} has other federated credentials: {', '.join(other)}."
        )
    if credentials:
        verify_trust(group, identity, name, issuer, subject)
        return True
    print(
        f"Federated credential {name} is missing on {identity['name']}. Apply will create an exact trust with "
        f"audience {AUDIENCE}.",
        flush=True,
    )
    if issuer is not None and subject is not None:
        print(
            f"The requested issuer is {issuer} and the exact subject is {subject}.",
            flush=True,
        )
    else:
        print(
            "Apply obtains the issuer and exact subject from the source provider.",
            flush=True,
        )
    return False


def federate(group, factory_id, names, args):
    purpose = next(
        (p for p, n in names.items() if args.identity.casefold() == n.casefold()), None
    )
    if purpose is None:
        raise ValueError("Select the configured CI or runtime identity.")
    validate_trust_input(args.issuer, args.subject, args.credential)
    identity = az(
        "identity",
        "show",
        "-g",
        group,
        "-n",
        args.identity,
        purpose=f"Verify the {purpose} identity {args.identity}, its identifiers and ownership before configuring federation.",
    )
    require_ownership(identity, factory_id, purpose)
    print(
        f"Reusing {args.identity}. Client ID {identity['clientId']}, principal ID {identity['principalId']}, "
        f"resource ID {identity['id']}.",
        flush=True,
    )
    if inspect_trust(group, identity, args.credential, args.issuer, args.subject):
        return
    az(
        "identity",
        "federated-credential",
        "create",
        "-g",
        group,
        "--identity-name",
        args.identity,
        "--name",
        args.credential,
        "--issuer",
        args.issuer,
        "--subject",
        args.subject,
        "--audiences",
        AUDIENCE,
        purpose=f"Create {args.credential} only on {identity['id']} (client {identity['clientId']}, "
        f"principal {identity['principalId']}). Trust issuer {args.issuer}, exact subject {args.subject}, "
        f"and audience {AUDIENCE}.",
        write=True,
    )
    verify_trust(group, identity, args.credential, args.issuer, args.subject)


def write_outputs(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        json.dump(data, handle)
        handle.write("\n")
    os.replace(handle.name, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    preview = modes.add_parser(
        "preview",
        help="Inspect Azure resources, permissions and federation without making changes",
    )
    preview.add_argument(
        "--output",
        type=Path,
        help="Save public identifiers for identities observed on the existing target",
    )
    for purpose_name in ("ci", "runtime"):
        preview.add_argument(f"--{purpose_name}-issuer")
        preview.add_argument(f"--{purpose_name}-subject")
    identities = modes.add_parser(
        "identities", help="Create or verify the two identities and roles"
    )
    identities.add_argument("--output", type=Path, required=True)
    trust = modes.add_parser(
        "federate", help="Create or verify one exact trust on an owned identity"
    )
    for option in ("identity", "credential", "issuer", "subject"):
        trust.add_argument("--" + option, required=True)
    args = parser.parse_args()
    group, factory_name = (
        os.environ["ADF_RESOURCE_GROUP"],
        os.environ["ADF_FACTORY_NAME"],
    )
    names = {
        "ci": os.environ.get("ADF_CI_IDENTITY_NAME", CI_DEFAULT),
        "runtime": os.environ.get("ADF_RUNTIME_IDENTITY_NAME", RUNTIME_DEFAULT),
    }
    if names["ci"].casefold() == names["runtime"].casefold():
        parser.error("Use a separate identity name for CI and runtime.")
    subscription = str(UUID(os.environ["ADF_SUBSCRIPTION_ID"]))
    expected = f"/subscriptions/{subscription}/resourceGroups/{group}/providers/Microsoft.DataFactory/factories/{factory_name}"
    print(
        f"Azure mode {args.mode}. Subscription {subscription}, resource group {group}, existing factory {factory_name}, "
        f"CI identity {names['ci']}, runtime identity {names['runtime']}.",
        flush=True,
    )
    account = az(
        "account",
        "show",
        purpose=f"Check the signed-in tenant and enabled state of Azure subscription {subscription}.",
    )
    if account["id"].casefold() != subscription or account["state"] != "Enabled":
        raise ValueError(f"Subscription {subscription} must be accessible and enabled.")
    print(
        f"Using subscription {account['name']} ({account['id']}) in tenant {account['tenantId']}.",
        flush=True,
    )
    if not az(
        "group",
        "exists",
        "-n",
        group,
        purpose=f"Check whether target resource group {group} exists before looking for the factory.",
    ):
        message = (
            f"Resource group {group} is missing, so factory {factory_name} and the two named identities do not exist "
            f"in that group. Provide an existing classic factory before apply. Planned identities: {names['ci']} "
            f"and {names['runtime']}. CI will receive Reader on itself; runtime will receive the run-start and "
            f"run-read actions at {expected}. Each will receive an exact federated credential."
        )
        if args.mode == "preview":
            print(message, flush=True)
            if args.output:
                write_outputs(args.output, {})
            return
        raise ValueError(message)
    print(f"Resource group {group} exists and will be reused.", flush=True)
    factories = az(
        "resource",
        "list",
        "-g",
        group,
        "-n",
        factory_name,
        "--resource-type",
        "Microsoft.DataFactory/factories",
        purpose=f"Find the existing classic Data Factory {factory_name} in {group} and read its actual region.",
    )
    if not factories:
        message = f"Factory {factory_name} is missing in {group}. Apply requires an existing classic Data Factory."
        if args.mode != "preview":
            raise ValueError(message)
        print(message, flush=True)
        factory = {"id": expected, "location": None}
    else:
        factory = factories[0]
        print(
            f"Factory {factory['id']} exists in {factory['location']} and will be reused.",
            flush=True,
        )
    if (
        not isinstance(factory["id"], str)
        or factory["id"].casefold() != expected.casefold()
    ):
        raise ValueError(
            "The resolved factory differs from the configured subscription, group or name."
        )
    if args.mode == "preview":
        expected_trust = {}
        for purpose_name in names:
            issuer = getattr(args, f"{purpose_name}_issuer")
            subject = getattr(args, f"{purpose_name}_subject")
            if bool(issuer) != bool(subject):
                parser.error(
                    f"Pass both --{purpose_name}-issuer and --{purpose_name}-subject to compare live trust."
                )
            if issuer:
                credential = (
                    "snowflake-runtime" if purpose_name == "runtime" else "azure-devops"
                )
                validate_trust_input(issuer, subject, credential)
                expected_trust[purpose_name] = {"issuer": issuer, "subject": subject}
        observed = configure_identities(
            group, factory, names, preview=True, expected_trust=expected_trust
        )
        if args.output:
            write_outputs(args.output, observed if factories else {})
            print(
                f"Wrote the observed public identity IDs for this target to {args.output}.",
                flush=True,
            )
    elif args.mode == "identities":
        result = configure_identities(group, factory, names)
        write_outputs(args.output, result)
        print(
            f"Verified role bindings for {names['ci']} and {names['runtime']}. "
            f"Wrote their client and principal IDs to {args.output}.",
            flush=True,
        )
    else:
        federate(group, factory["id"], names, args)


if __name__ == "__main__":
    main()
