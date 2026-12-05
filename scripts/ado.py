"""Azure DevOps control-plane calls using the signed-in operator's Azure CLI."""

import json
import os
import subprocess
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

if __package__:
    from .operator_log import announce
else:
    from operator_log import announce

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


def az(*args: str, purpose: str, write: bool = False) -> Any:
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
    def __init__(self, organization: str, project: str):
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

    @classmethod
    def from_job(cls):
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
    ) -> Any:
        url = (self.org if org else self.base) + "/_apis/" + route
        url += ("&" if "?" in url else "?") + "api-version=" + version
        args = ["rest", "--method", method, "--resource", DEVOPS_RESOURCE, "--url", url]
        if data is not None:
            args.extend(
                [
                    "--headers",
                    "Content-Type=application/json",
                    "--body",
                    json.dumps(data),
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
        return az(*args, purpose=purpose, write=not read)

    def authorize(
        self,
        kind: str,
        resource_id: str | int,
        definitions: list[int],
        *,
        exclusive: bool = False,
    ) -> None:
        route = f"pipelines/pipelinepermissions/{kind}/{resource_id}"
        version = "7.1-preview.1"

        def read_permissions(purpose: str) -> set[int]:
            state = self.request(route, version=version, purpose=purpose)
            if state.get("allPipelines", {}).get("authorized"):
                raise ValueError(
                    f"{kind} {resource_id} is open to every pipeline. Restrict its pipeline permissions first."
                )
            granted = {
                item["id"]
                for item in state.get("pipelines", [])
                if item.get("authorized")
            }
            extra = granted.difference(definitions)
            if exclusive and extra:
                raise ValueError(
                    f"{kind} {resource_id} authorizes additional pipelines {sorted(extra)}. Review those permissions before continuing."
                )
            return granted

        authorized = read_permissions(
            f"Check which pipelines can use {kind} {resource_id}."
        )
        missing = [i for i in definitions if i not in authorized]
        print(
            f"Currently authorized on {kind} {resource_id}: {sorted(authorized)}. Requested pipeline IDs: {definitions}.",
            flush=True,
        )
        if missing:
            self.request(
                route,
                "PATCH",
                {"pipelines": [{"id": i, "authorized": True} for i in missing]},
                version=version,
                purpose=f"Authorize only the listed additional pipeline IDs {missing} on {kind} {resource_id}.",
            )
            granted = read_permissions(
                f"Read back the effective pipeline permissions on {kind} {resource_id}."
            )
            if not set(definitions).issubset(granted):
                raise RuntimeError(
                    f"Pipeline authorization did not persist for {kind} {resource_id}"
                )
            print(
                f"Verified pipeline access for {definitions} on {kind} {resource_id}.",
                flush=True,
            )

    def restrict_main(self, kind: str, resource_id: str | int, name: str) -> None:
        """Bind the protected resource to main on the server, outside the YAML."""
        api = "pipelines/checks/configurations"
        version = "7.1-preview.1"
        branch_task = "86b05a0c-73e6-4f7d-b3cf-e38f3b39a75b"
        route = f"{api}?resourceType={kind}&resourceId={resource_id}&$expand=settings"
        checks = self.request(route, version=version)["value"]
        for check in checks:
            settings = check.get("settings", {})
            if settings.get("definitionRef", {}).get("id") == branch_task:
                if (
                    settings.get("inputs", {}).get("allowedBranches")
                    != "refs/heads/main"
                ):
                    raise ValueError(
                        f"{name} already has a different branch control policy"
                    )
                print(
                    f"{name} already restricts deployment sources to refs/heads/main. Reusing the branch-control check.",
                    flush=True,
                )
                return
        self.request(
            api,
            "POST",
            {
                "type": {
                    "id": "fe1de3ee-a436-41b4-bb20-f6eb4cb879a7",
                    "name": "Task Check",
                },
                "resource": {"type": kind, "id": str(resource_id), "name": name},
                "timeout": 5,
                "settings": {
                    "displayName": "Require main for Snow ADF",
                    "definitionRef": {
                        "id": branch_task,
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
        groups = self.request(
            "distributedtask/variablegroups?groupName=" + GROUP, version="7.1-preview.2"
        )["value"]
        if len(groups) != 1:
            raise ValueError("Register the snow-adf variable group first")
        return groups[0]

    def save_group_values(
        self, group: dict, updates: dict[str, str], expected_names: set[str]
    ) -> None:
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
        self.request(
            f"distributedtask/variablegroups/{group['id']}",
            "PUT",
            {
                "name": GROUP,
                "type": "Vsts",
                "description": group.get("description"),
                "variables": {**values, **changed},
                "variableGroupProjectReferences": [
                    {
                        "name": GROUP,
                        "projectReference": {
                            "id": project["id"],
                            "name": project["name"],
                        },
                    }
                ],
            },
            org=True,
            version="7.1-preview.2",
            purpose=f"Record the missing non-secret settings {sorted(changed)} in {GROUP}.",
        )
        observed = self.group()["variables"]
        if any(observed[key]["value"] != value for key, value in updates.items()):
            raise RuntimeError("The updated Azure DevOps settings did not persist")
