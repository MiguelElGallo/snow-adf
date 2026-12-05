"""Azure DevOps control-plane calls using the signed-in operator's Azure CLI."""

import json
import os
import subprocess
from typing import Any
from urllib.parse import quote, urlsplit

DEVOPS_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"
GROUP = "snow-adf"
ENDPOINT = "sc-snow-adf-deploy"
BOOTSTRAP_POOL = "snow-adf-bootstrap"


def az(*args: str) -> Any:
    result = subprocess.run(
        ["az", *args, "--only-show-errors", "-o", "json"],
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
        return az(*args)

    def authorize(
        self, kind: str, resource_id: str | int, definitions: list[int]
    ) -> None:
        route = f"pipelines/pipelinepermissions/{kind}/{resource_id}"
        version = "7.1-preview.1"
        state = self.request(route, version=version)
        if state.get("allPipelines", {}).get("authorized"):
            raise ValueError(
                f"{kind} {resource_id} is open to every pipeline. Restrict its pipeline permissions first."
            )
        authorized = {
            item["id"] for item in state.get("pipelines", []) if item.get("authorized")
        }
        missing = [i for i in definitions if i not in authorized]
        if missing:
            state = self.request(
                route,
                "PATCH",
                {"pipelines": [{"id": i, "authorized": True} for i in missing]},
                version=version,
            )
            granted = {
                item["id"]
                for item in state.get("pipelines", [])
                if item.get("authorized")
            }
            if not set(definitions).issubset(granted):
                raise RuntimeError(
                    f"Pipeline authorization did not persist for {kind} {resource_id}"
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
        )

    def definition(self, name: str) -> dict:
        matches = self.request("build/definitions?name=" + quote(name, safe=""))[
            "value"
        ]
        if len(matches) != 1 or matches[0]["name"] != name:
            raise ValueError(f"Expected exactly one registered pipeline named {name}")
        return self.request(f"build/definitions/{matches[0]['id']}")

    def group(self) -> dict:
        groups = self.request(
            "distributedtask/variablegroups?groupName=" + GROUP, version="7.1-preview.2"
        )["value"]
        if len(groups) != 1:
            raise ValueError("Register the snow-adf variable group first")
        return groups[0]
