"""Azure CLI commands and readback checks used by the local administrator workflow."""

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

if __package__:
    from .operator_log import announce, format_command
else:
    from operator_log import announce, format_command

ARM = "https://management.azure.com"
READER_ROLE = "acdd72a7-3385-48ef-bd42-f606fba81ae7"
AUDIENCE = "api://AzureADTokenExchange"
ROLE_FILE = Path(__file__).resolve().parents[1] / "infra" / "runtime-role.json"
CI_DEFAULT = "id-snow-adf-ci"
RUNTIME_DEFAULT = "id-snow-adf-runtime"


class AzureCLIError(RuntimeError):
    """Preserve Azure CLI diagnostics and the service error code used for retry decisions."""

    def __init__(self, detail):
        super().__init__(detail)
        code = re.search(
            r"^Code:\s*([\w.]+)\s*$|^ERROR:\s*\(([\w.]+)\)", detail, re.MULTILINE
        )
        self.code = (
            next((value for value in code.groups() if value), "") if code else ""
        )


class AzureCLI:
    """Run scoped Azure CLI reads and mediate writes according to the operator's mode."""

    def __init__(self, subscription, mode, confirm):
        if mode not in {"plan", "apply"}:
            raise ValueError("Choose plan or apply.")
        self.subscription = subscription
        self.mode = mode
        self.confirm = confirm

    def command(self, arguments):
        """Build a JSON-output command scoped to the subscription when one is configured."""
        scope = ["--subscription", self.subscription] if self.subscription else []
        return ["az", *arguments, *scope, "--only-show-errors", "-o", "json"]

    def execute(self, command):
        """Decode successful CLI output or raise AzureCLIError with the service diagnostic."""
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode:
            raise AzureCLIError(result.stderr.strip() or "Azure CLI request failed.")
        return json.loads(result.stdout) if result.stdout.strip() else None

    def read(self, *arguments, purpose):
        """Print the purpose and command before executing an Azure lookup."""
        command = self.command(arguments)
        announce(command, purpose)
        return self.execute(command)

    def change(self, *arguments, purpose, recheck=None, propagation_codes=()):
        """Preview a write or request approval and recheck before applying it.

        Only the supplied propagation error codes qualify for a retry.
        """
        command = self.command(arguments)
        if self.mode == "plan":
            print(
                f"[PROPOSED CHANGE] {purpose}\n  $ {format_command(command)}",
                file=sys.stderr,
                flush=True,
            )
            return
        announce(command, purpose, write=True)
        if self.confirm is None or not self.confirm(purpose):
            raise ValueError(
                "Change declined. Rerun plan to inspect the current state."
            )
        # Read again after the operator's prompt. Another administrator may have
        # completed the step, or changed the object, while approval was pending.
        for attempt in range(8):
            if recheck is not None and not recheck():
                return
            try:
                self.execute(command)
                return
            except AzureCLIError as error:
                # Retry only explicit rejections for a freshly created role or
                # principal. Timeouts and unknown outcomes require a new plan.
                if attempt == 7 or error.code not in propagation_codes:
                    raise
                print(
                    f"Azure reported {error.code}. Rechecking before retrying the approved assignment.",
                    flush=True,
                )
                time.sleep(3)


def installation(factory_id):
    """Derive the stable installation tag from the factory's ARM ID."""
    return str(uuid5(NAMESPACE_URL, factory_id.casefold() + "/snow-adf"))


def resource_role_id(factory_id):
    """Derive the factory-specific UUID used for the custom role definition."""
    return str(uuid5(NAMESPACE_URL, factory_id.casefold() + "/pipeline-runner"))


def role_definition(cli, group_id, factory_id):
    """Return the role ID and a creation body if the exact custom role is missing."""
    role_id = resource_role_id(factory_id)
    role_name = f"Snow ADF pipeline runner {role_id[:12]}"
    permission = json.loads(ROLE_FILE.read_text(encoding="utf-8"))
    roles = cli.read(
        "role",
        "definition",
        "list",
        "--scope",
        group_id,
        "--custom-role-only",
        "true",
        purpose=f"Check custom role {role_id}, its two factory actions and its assignable scope.",
    )
    matches = [
        r
        for r in roles
        if r["name"].casefold() == role_id
        or r["roleName"].casefold() == role_name.casefold()
    ]
    if matches:
        role = matches[0]
        if (
            len(matches) != 1
            or role["name"].casefold() != role_id
            or role["roleName"] != role_name
            or [s.casefold() for s in role["assignableScopes"]] != [group_id.casefold()]
            or len(role["permissions"]) != 1
            or any(
                set(role["permissions"][0].get(k) or []) != set(v)
                for k, v in permission.items()
            )
            or role["permissions"][0].get("condition")
        ):
            raise ValueError(
                f"Existing custom role {role_name} differs from the intended permissions or scope."
            )
        print(
            f"Verified role {role_id} at {group_id}. Actions: {', '.join(permission['actions'])}."
        )
        return role_id, None
    body = {
        "properties": {
            "roleName": role_name,
            "description": "Start classic Azure Data Factory pipelines and read their run status.",
            "type": "CustomRole",
            "assignableScopes": [group_id],
            "permissions": [permission],
        }
    }
    return role_id, body


def identity(cli, group_id, factory_id, name, purpose):
    """Return the verified identity, or None when Azure reports ResourceNotFound."""
    try:
        return read_identity(cli, group_id, factory_id, name, purpose)
    except AzureCLIError as error:
        if error.code == "ResourceNotFound":
            return None
        raise


def read_identity(cli, group_id, factory_id, name, purpose):
    """Check the resource ID and installation tags and normalize the three identity UUIDs."""
    group = group_id.rsplit("/", 1)[-1]
    item = cli.read(
        "identity",
        "show",
        "-g",
        group,
        "-n",
        name,
        purpose=f"Verify the {purpose} managed identity, ownership tags and immutable identifiers.",
    )
    tags = item.get("tags") or {}
    expected_id = (
        f"{group_id}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{name}"
    )
    if (
        item["id"].casefold() != expected_id.casefold()
        or item["name"].casefold() != name.casefold()
        or tags.get("snow-adf-installation") != installation(factory_id)
        or tags.get("snow-adf-identity") != purpose
    ):
        raise ValueError(
            f"Existing identity {name} belongs to another installation or purpose."
        )
    for field in ("clientId", "principalId", "tenantId"):
        item[field] = str(UUID(item[field]))
    print(
        f"Verified {purpose} identity {item['id']}, client {item['clientId']}, principal {item['principalId']}."
    )
    return item


def assignment(cli, principal_id, scope, role_id):
    """Return the expected assignment ID, or None for a principal with no visible grants."""
    rows = cli.read(
        "role",
        "assignment",
        "list",
        "--all",
        "--include-inherited",
        "--assignee-object-id",
        principal_id,
        "--fill-principal-name",
        "false",
        "--fill-role-definition-name",
        "false",
        purpose=f"Check subscription-visible direct grants to {principal_id}; expected role {role_id} only at {scope}.",
    )
    if not rows:
        return None
    row = rows[0]
    if (
        len(rows) != 1
        or row["scope"].casefold() != scope.casefold()
        or row["roleDefinitionId"].rsplit("/", 1)[-1].casefold() != role_id
        or row["principalId"].casefold() != principal_id
        or row.get("condition")
    ):
        raise ValueError(
            f"Principal {principal_id} has an unexpected role, assignment count, condition or scope."
        )
    assignment_parent, _, assignment_name = row["id"].rpartition("/")
    if (
        assignment_parent.casefold()
        != f"{scope}/providers/Microsoft.Authorization/roleAssignments".casefold()
    ):
        raise ValueError(f"The role assignment ID is outside {scope}.")
    UUID(assignment_name)
    print(f"Verified assignment {row['id']} for principal {principal_id}.")
    return row["id"]


def wait_for(read, message):
    """Allow short propagation delays after a successful write, without replaying it."""
    for attempt in range(8):
        result = read()
        if result is not None:
            return result
        if attempt != 7:
            time.sleep(2)
    raise RuntimeError(
        message + " Rerun plan and reconcile the identifiers before retrying."
    )


def grant(cli, principal_id, scope, role_id, *, verify_identity, trust=None):
    """Plan or apply a missing scoped grant and verify its assignment ID after propagation."""
    name = str(uuid5(NAMESPACE_URL, f"{scope.casefold()}/{role_id}/{principal_id}"))

    def missing():
        verify_identity()
        return assignment(cli, principal_id, scope, role_id) is None

    trust_note = (
        f" The existing issuer {trust['issuer']} and subject {trust['subject']} gain this access."
        if trust
        else ""
    )
    cli.change(
        "role",
        "assignment",
        "create",
        "--assignee-object-id",
        principal_id,
        "--assignee-principal-type",
        "ServicePrincipal",
        "--role",
        role_id,
        "--scope",
        scope,
        "--name",
        name,
        purpose=f"Grant role {role_id} to principal {principal_id} at {scope}.{trust_note}",
        recheck=missing,
        propagation_codes=("RoleDefinitionDoesNotExist", "PrincipalNotFound"),
    )
    if cli.mode == "apply":
        return wait_for(
            lambda: assignment(cli, principal_id, scope, role_id),
            f"Azure has not confirmed the role assignment at {scope}.",
        )
    return None


def validate_trust_input(issuer, subject):
    """Validate the HTTPS issuer and exact subject before using them as credential metadata."""
    if (
        not isinstance(issuer, str)
        or not issuer.isascii()
        or any(ord(c) < 33 or ord(c) == 127 for c in issuer)
    ):
        raise ValueError("Use the exact HTTPS issuer from the authenticated source.")
    url = urlsplit(issuer)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError("Use the exact HTTPS issuer from the authenticated source.")
    if (
        not isinstance(subject, str)
        or not subject.strip()
        or subject.strip() != subject
        or any(ord(c) < 32 or ord(c) == 127 for c in subject)
        or re.fullmatch(r"eyJ[\w-]+\.[\w-]+\.[\w-]+", subject)
    ):
        raise ValueError("Use the exact subject identifier from the issuing service.")


def credential(cli, group, identity_name, name, expected=None):
    """Read the sole federated credential and check its audience and optional issuer/subject pair."""
    rows = cli.read(
        "identity",
        "federated-credential",
        "list",
        "-g",
        group,
        "--identity-name",
        identity_name,
        purpose=f"Inspect every federated credential on {identity_name} before using or changing trust.",
    )
    if not rows:
        return None
    item = rows[0]
    if (
        len(rows) != 1
        or item["name"] != name
        or item.get("claimsMatchingExpression")
        or item.get("audiences") != [AUDIENCE]
    ):
        raise ValueError(
            f"Managed identity {identity_name} has a different or additional federated credential."
        )
    validate_trust_input(item["issuer"], item["subject"])
    if expected is not None and (item["issuer"], item["subject"]) != expected:
        raise ValueError(
            f"The issuer or exact subject on {identity_name}/{name} differs from its source."
        )
    print(
        f"Observed {identity_name}/{name}: issuer {item['issuer']}, subject {item['subject']}, audience {AUDIENCE}."
    )
    return item
