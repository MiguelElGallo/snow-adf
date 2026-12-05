"""Establish the Azure DevOps and Snowflake trusts on the administrative agent."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import UUID

from ado import ENDPOINT, GROUP, DevOps, az

AUDIENCE_APP = "fd3f753b-eed3-462c-b6a7-a4b5bb650aad"
SCRIPTS = Path(__file__).resolve().parent


def step(script: str, *arguments: str) -> None:
    subprocess.run([sys.executable, str(SCRIPTS / script), *arguments], check=True)


def service_connection(ado: DevOps, account: dict, client_id: str) -> dict:
    project = ado.request("projects/" + ado.project, org=True)
    desired = {
        "name": ENDPOINT,
        "type": "azurerm",
        "url": "https://management.azure.com/",
        "authorization": {
            "scheme": "WorkloadIdentityFederation",
            "parameters": {
                "tenantid": account["tenantId"],
                "serviceprincipalid": client_id,
            },
        },
        "data": {
            "subscriptionId": account["id"],
            "subscriptionName": account["name"],
            "environment": "AzureCloud",
            "scopeLevel": "Subscription",
            "creationMode": "Manual",
        },
        "isShared": False,
        "isReady": True,
        "serviceEndpointProjectReferences": [
            {
                "name": ENDPOINT,
                "projectReference": {"id": project["id"], "name": project["name"]},
            }
        ],
    }
    version = "7.1"
    endpoints = ado.request(
        "serviceendpoint/endpoints?endpointNames=" + ENDPOINT, version=version
    )["value"]
    if len(endpoints) > 1:
        raise ValueError(f"Multiple service connections match {ENDPOINT}")
    endpoint = (
        endpoints[0]
        if endpoints
        else ado.request(
            "serviceendpoint/endpoints", "POST", desired, org=True, version=version
        )
    )
    for _ in range(8):
        endpoint = ado.request(
            "serviceendpoint/endpoints/" + endpoint["id"], version=version
        )
        parameters = endpoint["authorization"]["parameters"]
        if (
            endpoint["name"],
            endpoint["type"].lower(),
            endpoint["authorization"]["scheme"],
            parameters.get("serviceprincipalid"),
            parameters.get("tenantid"),
            endpoint["data"].get("subscriptionId"),
        ) != (
            ENDPOINT,
            "azurerm",
            "WorkloadIdentityFederation",
            client_id,
            account["tenantId"],
            account["id"],
        ):
            raise ValueError(
                f"Service connection {ENDPOINT} belongs to another identity or subscription"
            )
        if parameters.get("workloadIdentityFederationIssuer") and parameters.get(
            "workloadIdentityFederationSubject"
        ):
            return endpoint
        time.sleep(2)
    raise RuntimeError(
        "Azure DevOps has not returned the service connection issuer and subject"
    )


def publish_client_id(ado: DevOps, client_id: str) -> None:
    group = ado.group()
    values = group["variables"]
    if any(v.get("isSecret") for v in values.values()):
        raise ValueError(
            "The snow-adf settings group must contain only non-secret configuration"
        )
    existing = values.get("RUNTIME_CLIENT_ID", {}).get("value")
    if existing == client_id:
        return
    if existing:
        raise ValueError("The existing group specifies a different runtime identity")
    project = ado.request("projects/" + ado.project, org=True)
    values["RUNTIME_CLIENT_ID"] = {"value": client_id}
    ado.request(
        f"distributedtask/variablegroups/{group['id']}",
        "PUT",
        {
            "name": GROUP,
            "type": "Vsts",
            "description": group.get("description"),
            "variables": values,
            "variableGroupProjectReferences": [
                {
                    "name": GROUP,
                    "projectReference": {"id": project["id"], "name": project["name"]},
                }
            ],
        },
        org=True,
        version="7.1-preview.2",
    )
    if ado.group()["variables"]["RUNTIME_CLIENT_ID"]["value"] != client_id:
        raise RuntimeError("Azure DevOps did not persist the runtime identity")


def main() -> None:
    ado = DevOps.from_job()
    phase = os.getenv("BOOTSTRAP_PHASE", "complete")
    if phase not in {"foundation", "complete"}:
        raise ValueError("Unexpected bootstrap phase")
    subscription = str(UUID(os.environ["ADF_SUBSCRIPTION_ID"]))
    account = az("account", "show", "--subscription", subscription)
    if account["id"] != subscription or account["state"] != "Enabled":
        raise ValueError("The selected Azure subscription is unavailable")
    os.environ["AZURE_TENANT_ID"] = account["tenantId"]
    bootstrap = ado.definition("snow-adf-bootstrap")
    if str(bootstrap["id"]) != os.environ["SYSTEM_DEFINITIONID"]:
        raise ValueError("Use the registered snow-adf-bootstrap pipeline")
    release = [ado.definition(f"snow-adf-{name}") for name in ("deploy", "smoke")]
    if any(
        d["repository"]["id"] != bootstrap["repository"]["id"]
        or d["process"]["yamlFilename"].lstrip("/") != f".ado/{name}.yml"
        for d, name in zip(release, ("deploy", "smoke"), strict=True)
    ):
        raise ValueError("The release pipelines are bound to different source")

    with tempfile.TemporaryDirectory() as temporary:
        identity_file = Path(temporary) / "identities.json"
        step("azure_setup.py", "identities", "--output", str(identity_file))
        identities = json.loads(identity_file.read_text())
        os.environ["CI_PRINCIPAL_ID"] = str(UUID(identities["ciPrincipalId"]))
        runtime_client = str(UUID(identities["runtimeClientId"]))
        os.environ["RUNTIME_CLIENT_ID"] = runtime_client

        resource_apps = az(
            "ad",
            "sp",
            "list",
            "--filter",
            f"appId eq '{AUDIENCE_APP}'",
            "--query",
            "[].appId",
            "--subscription",
            subscription,
        )
        if not resource_apps:
            az(
                "ad",
                "sp",
                "create",
                "--id",
                AUDIENCE_APP,
                "--subscription",
                subscription,
            )
        endpoint = service_connection(ado, account, str(UUID(identities["ciClientId"])))
        trust = endpoint["authorization"]["parameters"]
        step(
            "azure_setup.py",
            "federate",
            "--identity",
            os.getenv("ADF_CI_IDENTITY_NAME", "id-snow-adf-ci"),
            "--credential",
            "azure-devops",
            "--issuer",
            trust["workloadIdentityFederationIssuer"],
            "--subject",
            trust["workloadIdentityFederationSubject"],
        )
        ado.restrict_main("endpoint", endpoint["id"], ENDPOINT)
        ado.authorize("endpoint", endpoint["id"], [item["id"] for item in release])
        step("snowflake_deploy.py", "foundation")
        metadata = Path(temporary) / "outbound.json"
        step("snowflake_deploy.py", "identity", "--output", str(metadata))
        outbound = json.loads(metadata.read_text())
        step(
            "azure_setup.py",
            "federate",
            "--identity",
            os.getenv("ADF_RUNTIME_IDENTITY_NAME", "id-snow-adf-runtime"),
            "--credential",
            "snowflake-runtime",
            "--issuer",
            outbound["issuer"],
            "--subject",
            outbound["subject"],
        )
        publish_client_id(ado, runtime_client)
        print(
            "Established both identity trusts and verified the Azure DevOps binding.",
            flush=True,
        )
        if phase == "complete":
            step("snowflake_deploy.py", "egress")


if __name__ == "__main__":
    main()
