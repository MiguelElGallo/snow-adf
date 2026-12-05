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

ARM = "https://management.azure.com"
READER_ROLE = "acdd72a7-3385-48ef-bd42-f606fba81ae7"
AUDIENCE = "api://AzureADTokenExchange"
ROLE_FILE = Path(__file__).resolve().parents[1] / "infra" / "runtime-role.json"
CI_DEFAULT = "id-snow-adf-ci"
RUNTIME_DEFAULT = "id-snow-adf-runtime"


def az(*arguments):
    subscription = str(UUID(os.environ["ADF_SUBSCRIPTION_ID"]))
    result = subprocess.run(
        [
            "az",
            *arguments,
            "--subscription",
            subscription,
            "--only-show-errors",
            "-o",
            "json",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Azure CLI request failed.")
    return json.loads(result.stdout) if result.stdout.strip() else None


def installation(factory_id):
    return str(uuid5(NAMESPACE_URL, factory_id.casefold() + "/snow-adf"))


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
        "role", "definition", "list", "--scope", group_id, "--custom-role-only", "true"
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
        return role_id, None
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
    )
    for item in assignments:
        actual_role = item["roleDefinitionId"].rsplit("/", 1)[-1].lower()
        if (
            item["scope"].casefold() != scope.casefold()
            or actual_role != role_id
            or item.get("condition")
        ):
            raise ValueError(
                f"Identity {identity['name']} has an unexpected role at {item['scope']}."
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
            )
            assignment_url = f"{ARM}{scope}/providers/Microsoft.Authorization/roleAssignments/{assignment_name}"
            live = az(
                "rest",
                "--method",
                "get",
                "--url",
                assignment_url + "?api-version=2022-04-01",
            )["properties"]
            if (
                live["principalId"].lower() != principal.lower()
                or live["roleDefinitionId"].rsplit("/", 1)[-1].lower() != role_id
                or live["scope"].casefold() != scope.casefold()
            ):
                raise ValueError(
                    f"Role assignment readback failed for {identity['name']}."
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


def configure_identities(group, factory, names):
    group_id = "/".join(factory["id"].split("/")[:5])
    factory_id = factory["id"]
    namespace = "Microsoft.ManagedIdentity"
    if az("provider", "show", "-n", namespace)["registrationState"] != "Registered":
        az("provider", "register", "-n", namespace, "--wait")

    identities = {i["name"].casefold(): i for i in az("identity", "list", "-g", group)}
    role_id, role_body = existing_role(group_id, factory_id)
    needed_roles = {}
    for purpose, name in names.items():
        existing = identities.get(name.casefold())
        if existing:
            require_ownership(existing, factory_id, purpose)
            scope = existing["id"] if purpose == "ci" else factory_id
            expected = READER_ROLE if purpose == "ci" else role_id
            needed_roles[purpose] = not has_expected_assignment(
                existing, scope, expected
            )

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
        )

    output = {}
    for purpose, name in names.items():
        identity = identities.get(name.casefold())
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
            )
        if needed_roles.get(purpose, True):
            scope = identity["id"] if purpose == "ci" else factory_id
            assign_role(identity, scope, READER_ROLE if purpose == "ci" else role_id)
        output[purpose + "ClientId"] = str(UUID(identity["clientId"]))
        output[purpose + "PrincipalId"] = str(UUID(identity["principalId"]))
    return output


def federate(group, factory_id, names, args):
    purpose = next(
        (p for p, n in names.items() if args.identity.casefold() == n.casefold()), None
    )
    if purpose is None:
        raise ValueError("Select the configured CI or runtime identity.")
    identity = az("identity", "show", "-g", group, "-n", args.identity)
    require_ownership(identity, factory_id, purpose)
    issuer = urlsplit(args.issuer)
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
    if not args.subject.strip() or args.subject != args.subject.strip():
        raise ValueError(
            "Use the exact nonempty subject returned by the identity provider."
        )
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{2,119}", args.credential):
        raise ValueError(
            "Use a valid Azure federated credential name (3 to 120 characters)."
        )
    command = ["identity", "federated-credential"]
    params = ["-g", group, "--identity-name", args.identity]
    credentials = az(*command, "list", *params)
    if any(c["name"].casefold() != args.credential.casefold() for c in credentials):
        raise ValueError(f"Identity {args.identity} has another federated credential.")
    expected = {"issuer": args.issuer, "subject": args.subject, "audiences": [AUDIENCE]}
    if not credentials:
        az(
            *command,
            "create",
            *params,
            "--name",
            args.credential,
            "--issuer",
            args.issuer,
            "--subject",
            args.subject,
            "--audiences",
            AUDIENCE,
        )
    credential = az(*command, "show", *params, "--name", args.credential)
    if any(credential.get(k) != v for k, v in expected.items()) or credential.get(
        "claimsMatchingExpression"
    ):
        raise ValueError(
            f"Credential {args.credential} differs from the requested exact trust."
        )
    print(f"Verified federated credential {args.credential} on {args.identity}.")


def write_outputs(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        json.dump(data, handle)
        handle.write("\n")
    os.replace(handle.name, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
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
    factory = az(
        "resource",
        "show",
        "-g",
        group,
        "-n",
        factory_name,
        "--resource-type",
        "Microsoft.DataFactory/factories",
        "--api-version",
        "2018-06-01",
    )
    subscription = str(UUID(os.environ["ADF_SUBSCRIPTION_ID"]))
    expected = f"/subscriptions/{subscription}/resourceGroups/{group}/providers/Microsoft.DataFactory/factories/{factory_name}"
    if factory["id"].casefold() != expected.casefold():
        raise ValueError(
            "The resolved factory differs from the configured subscription, group or name."
        )
    if args.mode == "identities":
        result = configure_identities(group, factory, names)
        write_outputs(args.output, result)
        print(f"Verified role bindings for {names['ci']} and {names['runtime']}.")
    else:
        federate(group, factory["id"], names, args)


if __name__ == "__main__":
    main()
