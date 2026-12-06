"""Azure DevOps control-plane calls using the signed-in operator's Azure CLI."""

import json
import os
import subprocess
import tempfile
from collections.abc import Callable
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

if __package__:
    from .operator_log import announce, format_command
else:
    from operator_log import announce, format_command

DEVOPS_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"
GROUP = "snow-adf"
ENDPOINT = "sc-snow-adf-deploy"
BOOTSTRAP_POOL = "snow-adf-bootstrap"
IDENTITY_NAMES = {
    "ADF_CI_IDENTITY_NAME": "id-snow-adf-ci",
    "ADF_RUNTIME_IDENTITY_NAME": "id-snow-adf-runtime",
}
TARGET_SETTINGS = {
    "ADF_SUBSCRIPTION_ID",
    "ADF_RESOURCE_GROUP",
    "ADF_FACTORY_NAME",
    "SNOWFLAKE_ACCOUNT",
    "SNOWFLAKE_DATABASE",
    "SNOWFLAKE_WAREHOUSE",
}
GROUP_SETTINGS = TARGET_SETTINGS | IDENTITY_NAMES.keys() | {"RUNTIME_CLIENT_ID"}
BRANCH_TASK = "86b05a0c-73e6-4f7d-b3cf-e38f3b39a75b"


def az(*args: str, purpose: str, write: bool = False) -> Any:
    """Log the purpose of an Azure CLI command and decode its JSON result."""
    command = ["az", *args, "--only-show-errors", "-o", "json"]
    announce(command, purpose, write=write)
    result = subprocess.run(
        command,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
    )
    return json.loads(result.stdout) if result.stdout.strip() else None


class DevOps:
    """Access one Azure DevOps organization and project through the operator's Azure CLI login."""

    def __init__(
        self,
        organization: str,
        project: str,
        *,
        confirm_write: Callable[[str], bool] | None = None,
    ):
        parts = urlsplit(organization.rstrip("/"))
        if (
            parts.scheme != "https"
            or parts.netloc != "dev.azure.com"
            or parts.path.count("/") != 1
            or not parts.path[1:]
            or parts.query
            or parts.fragment
        ):
            raise ValueError(
                "Use the Azure DevOps organization URL https://dev.azure.com/<organization>"
            )
        self.org = organization.rstrip("/")
        self.project = project
        self.base = self.org + "/" + quote(project, safe="")
        self.confirm_write = confirm_write

    @classmethod
    def from_job(cls):
        """Select the organization and project of the current Azure Pipelines job."""
        return cls(os.environ["SYSTEM_COLLECTIONURI"], os.environ["SYSTEM_TEAMPROJECT"])

    def request(
        self,
        route: str,
        method: str = "GET",
        data: Any = None,
        *,
        org: bool = False,
        version: str = "7.1",
        purpose: str = "",
        private_body: bool = False,
        before_send: Callable[[], None] | None = None,
    ) -> Any:
        """Call a project or organization REST route and decode its response.

        Use private_body for payloads that must stay out of operator logs. The
        before_send callback can recheck state after the operator approves a write.
        """
        if private_body:
            # A build definition can carry unrelated variables. Its serialized contents stay out of terminal logs.
            path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", suffix=".json", delete=False
                ) as body:
                    path = body.name
                    json.dump(data, body)
                return self._request(
                    route, method, "@" + path, org, version, purpose, before_send
                )
            finally:
                if path is not None:
                    os.unlink(path)
        return self._request(
            route,
            method,
            json.dumps(data) if data is not None else None,
            org,
            version,
            purpose,
            before_send,
        )

    def _request(self, route, method, body, org, version, purpose, before_send):
        url = (self.org if org else self.base) + "/_apis/" + route
        url += ("&" if "?" in url else "?") + "api-version=" + version
        args = ["rest", "--method", method, "--resource", DEVOPS_RESOURCE, "--url", url]
        if body is not None:
            args.extend(
                [
                    "--headers",
                    "Content-Type=application/json",
                    "--body",
                    body,
                ]
            )
        read = method == "GET"
        if not purpose:
            action = {
                "GET": "Look up",
                "POST": "Create",
                "PUT": "Update",
                "PATCH": "Update",
            }[method]
            purpose = f"{action} Azure DevOps {route.split('?')[0]} in {self.org if org else self.base}."
        if (
            not read
            and self.confirm_write is not None
            and not self.confirm_write(
                f"{purpose}\n  $ {format_command(['az', *args])}"
            )
        ):
            raise ValueError(
                "The operator stopped before the proposed Azure DevOps change."
            )
        if before_send is not None:
            before_send()
        return az(*args, purpose=purpose, write=not read)

    def permitted(self, kind: str, resource_id: str | int) -> set[int]:
        """Return the authorized definition IDs, raising if the resource has open access."""
        route = f"pipelines/pipelinepermissions/{kind}/{resource_id}"
        state = self.request(
            route,
            version="7.1-preview.1",
            purpose=f"Read the effective permissions on {kind} {resource_id}.",
        )
        # A closed resource can omit allPipelines entirely. Open access returns authorized=true.
        if not isinstance(state, dict) or not any(
            k in state for k in ("resource", "pipelines", "allPipelines")
        ):
            raise ValueError(
                f"Azure DevOps did not return recognizable permissions for {kind} {resource_id}."
            )
        resource = state.get("resource") or {}
        if resource and (
            str(resource.get("id")) != str(resource_id) or resource.get("type") != kind
        ):
            raise ValueError(f"Azure DevOps returned permissions for another {kind}.")
        if (state.get("allPipelines") or {}).get("authorized"):
            raise ValueError(
                f"{kind} {resource_id} is open to every pipeline. Restrict its pipeline permissions first."
            )
        return {
            int(row["id"])
            for row in state.get("pipelines") or []
            if row.get("authorized")
        }

    def authorize(
        self,
        kind: str,
        resource_id: str | int,
        definitions: list[int],
        *,
        exclusive: bool = False,
        before_send: Callable[[], None] | None = None,
    ) -> None:
        """Grant missing pipeline IDs and read back the resulting permissions.

        Exclusive mode also rejects existing grants to definitions outside the list.
        """
        route = f"pipelines/pipelinepermissions/{kind}/{resource_id}"
        version = "7.1-preview.1"

        def read_permissions() -> set[int]:
            granted = self.permitted(kind, resource_id)
            extra = granted.difference(definitions)
            if exclusive and extra:
                raise ValueError(
                    f"{kind} {resource_id} authorizes additional pipelines {sorted(extra)}. Review those permissions before continuing."
                )
            return granted

        authorized = read_permissions()
        missing = [i for i in definitions if i not in authorized]
        print(
            f"Currently authorized on {kind} {resource_id}: {sorted(authorized)}. Requested pipeline IDs: {definitions}.",
            flush=True,
        )
        if missing:

            def recheck_after_approval():
                if before_send is not None:
                    before_send()
                if read_permissions() != authorized:
                    raise ValueError(
                        f"Pipeline permissions on {kind} {resource_id} changed during approval. Review the current grants before retrying."
                    )

            self.request(
                route,
                "PATCH",
                {"pipelines": [{"id": i, "authorized": True} for i in missing]},
                version=version,
                purpose=f"Authorize only the listed additional pipeline IDs {missing} on {kind} {resource_id}.",
                before_send=recheck_after_approval,
            )
            granted = read_permissions()
            if not set(definitions).issubset(granted):
                raise RuntimeError(
                    f"Pipeline authorization did not persist for {kind} {resource_id}"
                )
            print(
                f"Verified pipeline access for {definitions} on {kind} {resource_id}.",
                flush=True,
            )

    def restrict_main(
        self,
        kind: str,
        resource_id: str | int,
        name: str,
        *,
        apply=True,
        confirmed_id=None,
    ) -> int | None:
        """Bind the protected resource to main on the server, outside the YAML."""
        check = self.main_control(
            kind, resource_id, name, apply=apply, confirmed_id=confirmed_id
        )
        return check["id"] if check else None

    def main_control(
        self,
        kind: str,
        resource_id: str | int,
        name: str,
        *,
        apply=True,
        confirmed_id=None,
    ) -> dict | None:
        """Read the exact control and its revision so a permission grant can detect edits during approval."""
        api = "pipelines/checks/configurations"
        version = "7.1-preview.1"
        route = f"{api}?resourceType={kind}&resourceId={resource_id}&$expand=settings"
        checks = [
            row
            for row in self.request(route, version=version)["value"]
            if row.get("settings", {}).get("definitionRef", {}).get("id") == BRANCH_TASK
        ]
        if len(checks) > 1:
            raise ValueError(
                f"Multiple branch controls protect {name}. Review them with the resource owner."
            )
        if checks:
            check = checks[0]
            resource = check.get("resource") or {}
            if resource.get("type") != kind or str(resource.get("id")) != str(
                resource_id
            ):
                raise ValueError(
                    f"Azure DevOps returned a branch control for another {kind}."
                )
            settings = check.get("settings", {})
            if settings.get("inputs", {}).get("allowedBranches") != "refs/heads/main":
                raise ValueError(
                    f"{name} already has a different branch control policy"
                )
            number = int(check["id"])
            detail = self.request(f"{api}/{number}?$expand=settings", version=version)
            changed_at = detail.get("modifiedOn")
            if (
                detail.get("id") != number
                or detail.get("settings") != settings
                or detail.get("resource") != resource
                or (check.get("modifiedOn") and check["modifiedOn"] != changed_at)
            ):
                raise ValueError(f"Branch control {number} changed while reading it.")
            flags = (check.get("isDisabled"), detail.get("isDisabled"))
            if any(flag is True for flag in flags):
                raise ValueError(
                    f"Branch control {number} on {name} is disabled. Ask its owner to enable it before authorizing a release."
                )
            if flags == (None, None) and confirmed_id == number and not changed_at:
                raise ValueError(
                    f"Azure DevOps omitted both the enabled state and modification time of branch control {number}. Its owner must establish the current revision before authorizing a release."
                )
            if not any(flag is False for flag in flags) and not (
                flags == (None, None) and confirmed_id == number and changed_at
            ):
                target = (
                    f"{self.base}/_settings/adminservices?resourceId={resource_id}&view=checks"
                    if kind == "endpoint"
                    else self.base + "/_settings/agentqueues"
                )
                raise ValueError(
                    f"The enabled state of branch control {number} on {name} is unconfirmed. Open {target}, then Approvals and checks. Open the menu on the matching refs/heads/main check. If it offers Disable, leave it enabled and repeat with --confirmed-check-id {number}. An Enable action means the check is disabled."
                )
            return {
                "id": number,
                "resource": resource,
                "settings": settings,
                "modifiedOn": changed_at,
            }
        if not apply:
            return None
        self.request(
            api,
            "POST",
            {
                "type": {
                    "id": "fe1de3ee-a436-41b4-bb20-f6eb4cb879a7",
                    "name": "Task Check",
                },
                "resource": {"type": kind, "id": str(resource_id), "name": name},
                "isDisabled": False,
                "timeout": 5,
                "settings": {
                    "displayName": "Require main for Snow ADF",
                    "definitionRef": {
                        "id": BRANCH_TASK,
                        "name": "evaluatebranchProtection",
                        "version": "0.0.1",
                    },
                    "inputs": {
                        "allowedBranches": "refs/heads/main",
                        "ensureProtectionOfBranch": "false",
                    },
                },
            },
            version=version,
            purpose=f"Require refs/heads/main in the server-side policy protecting {name}.",
        )
        saved = self.main_control(
            kind, resource_id, name, apply=False, confirmed_id=confirmed_id
        )
        if saved is None:
            raise RuntimeError(
                f"Azure DevOps did not persist the branch control on {name}."
            )
        return saved

    def list_items(
        self, route: str, *, version: str = "7.1", purpose: str
    ) -> list[dict]:
        """Read every Azure DevOps page, including continuation tokens in HTTP headers."""
        url = (
            self.base
            + "/_apis/"
            + route
            + ("&" if "?" in route else "?")
            + urlencode({"api-version": version})
        )
        announce(
            [
                "az",
                "rest",
                "--method",
                "get",
                "--resource",
                DEVOPS_RESOURCE,
                "--url",
                url,
            ],
            f"{purpose} Equivalent CLI for the first page is shown below. The script follows continuation headers using the same signed-in identity.",
        )
        token = subprocess.run(
            [
                "az",
                "account",
                "get-access-token",
                "--resource",
                DEVOPS_RESOURCE,
                "--query",
                "accessToken",
                "-o",
                "tsv",
                "--only-show-errors",
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        pages = build_opener(NoRedirect())
        items = []
        seen = set()
        next_page = url
        while True:
            request = Request(
                next_page,
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json",
                    "X-TFS-FedAuthRedirect": "Suppress",
                },
            )
            try:
                with pages.open(request, timeout=30) as response:
                    items.extend(json.load(response)["value"])
                    continuation = response.headers.get("x-ms-continuationtoken")
            except HTTPError as error:
                raise RuntimeError(
                    f"Azure DevOps inventory request returned HTTP {error.code}"
                ) from None
            if not continuation:
                return items
            if continuation in seen:
                raise ValueError(
                    "Azure DevOps repeated a pagination token; the folder inventory is incomplete"
                )
            seen.add(continuation)
            print(
                f"[READ ONLY] Reading the next Azure DevOps inventory page ({len(items)} items so far).",
                flush=True,
            )
            next_page = url + "&" + urlencode({"continuationToken": continuation})

    def definition(self, name: str, *, folder: str) -> dict:
        """Resolve one pipeline by name and folder and fetch its full definition."""
        route = "build/definitions?" + urlencode({"name": name, "path": folder})
        matches = [
            item
            for item in self.list_items(
                route, purpose=f"Find pipeline {name} in GUI folder {folder}."
            )
            if item["name"] == name and item["path"].casefold() == folder.casefold()
        ]
        if len(matches) != 1:
            raise ValueError(
                f"Expected exactly one registered pipeline {name} in folder {folder}"
            )
        return self.request(f"build/definitions/{matches[0]['id']}")

    def group(self) -> dict:
        """Fetch the installation's Library variable group, requiring a unique match."""
        groups = self.request(
            "distributedtask/variablegroups?groupName=" + GROUP, version="7.1-preview.2"
        )["value"]
        if len(groups) != 1:
            raise ValueError("Register the snow-adf variable group first")
        return groups[0]

    def save_group_values(
        self, group: dict, updates: dict[str, str], expected_names: set[str]
    ) -> None:
        """Add missing nonsecret values and verify the group's contents and project binding."""
        values = group["variables"]
        if set(values) - expected_names or any(
            v.get("isSecret") for v in values.values()
        ):
            raise ValueError(
                "The snow-adf group contains unrelated settings or secrets. Review its ownership before updating it."
            )
        changed = {}
        for key, value in updates.items():
            previous = values.get(key, {}).get("value")
            if previous not in (None, value):
                raise ValueError(
                    f"{key} already identifies a different resource. Review the existing binding."
                )
            if previous is None:
                changed[key] = {"value": value}
        if not changed:
            print(
                f"Existing settings in {GROUP} match the requested identities.",
                flush=True,
            )
            return
        project = self.request("projects/" + quote(self.project, safe=""), org=True)

        def require_same_record():
            if self.group() != group:
                raise ValueError(
                    "The Library group changed during review. Re-read it and coordinate one DevOps writer before retrying."
                )

        require_same_record()
        refs: list[dict] = group.get("variableGroupProjectReferences") or []
        if not refs and group.get("isShared") is False:
            refs = [
                {
                    "name": GROUP,
                    "projectReference": {"id": project["id"], "name": project["name"]},
                }
            ]
        if len(refs) != 1 or refs[0]["projectReference"]["id"] != project["id"]:
            raise ValueError(
                "The Library group must belong exclusively to the selected private project."
            )
        desired_values = {**values, **changed}
        self.request(
            f"distributedtask/variablegroups/{group['id']}",
            "PUT",
            {
                "name": GROUP,
                "type": "Vsts",
                "description": group.get("description"),
                "variables": desired_values,
                "variableGroupProjectReferences": refs,
            },
            org=True,
            version="7.1-preview.2",
            purpose=f"Record the missing non-secret settings {sorted(changed)} in {GROUP}. Confirm that you are the sole Library writer until readback.",
            before_send=require_same_record,
        )
        saved = self.group()
        if (
            saved.get("id") != group["id"]
            or saved.get("variables") != desired_values
            or (
                saved.get("isShared") is not False
                and not saved.get("variableGroupProjectReferences")
            )
            or (
                saved.get("variableGroupProjectReferences")
                and saved["variableGroupProjectReferences"] != refs
            )
            or saved.get("description") != group.get("description")
        ):
            raise RuntimeError("The updated Azure DevOps settings did not persist")
