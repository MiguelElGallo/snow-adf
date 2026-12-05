"""Establish the Azure DevOps and Snowflake trusts on the administrative agent."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

if __package__:
    from .ado import ENDPOINT, GROUP_SETTINGS, DevOps, az
else:
    from ado import ENDPOINT, GROUP_SETTINGS, DevOps, az

AUDIENCE_APP = "fd3f753b-eed3-462c-b6a7-a4b5bb650aad"
SCRIPTS = Path(__file__).resolve().parent


def step(script: str, *arguments: str) -> None:
    subprocess.run([sys.executable, str(SCRIPTS / script), *arguments], check=True)


def service_connection(ado: DevOps, account: dict, client_id: str) -> dict:
    project = ado.request("projects/" + quote(ado.project, safe=""), org=True)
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
    if endpoints:
        endpoint = endpoints[0]
        print(
            f"Found service connection {ENDPOINT} ({endpoint['id']}). I will verify its tenant, client ID and subscription before reusing it.",
            flush=True,
        )
    else:
        print(
            f"Service connection {ENDPOINT} does not exist in {ado.project}.",
            flush=True,
        )
        endpoint = ado.request(
            "serviceendpoint/endpoints",
            "POST",
            desired,
            org=True,
            version=version,
            purpose=f"Create the federated ARM connection {ENDPOINT} for CI client {client_id} in tenant {account['tenantId']}. No credential or role assignment is included.",
        )
    for _ in range(8):
        endpoint = ado.request(
            "serviceendpoint/endpoints/" + endpoint["id"], version=version
        )
        parameters = endpoint["authorization"]["parameters"]
        if (
            endpoint.get("isShared")
            or endpoint.get("url", "").rstrip("/") != "https://management.azure.com"
        ):
            raise ValueError(
                f"Service connection {ENDPOINT} must be a private Azure public cloud endpoint for this project"
            )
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
            print(
                f"Verified {ENDPOINT}. Azure DevOps returned issuer {parameters['workloadIdentityFederationIssuer']} and subject {parameters['workloadIdentityFederationSubject']}.",
                flush=True,
            )
            return endpoint
        time.sleep(2)
    raise RuntimeError(
        "Azure DevOps has not returned the service connection issuer and subject"
    )


def audience_application(tenant_id: str, *, preview: bool) -> None:
    scope = [
        "--filter",
        f"appId eq '{AUDIENCE_APP}'",
        "--query",
        "[].{id:id,name:displayName,appId:appId,enabled:accountEnabled}",
    ]

    def lookup():
        return az(
            "ad",
            "sp",
            "list",
            *scope,
            purpose=f"Check tenant {tenant_id} for the Snowflake-published enterprise application with immutable application ID {AUDIENCE_APP}.",
        )

    rows = lookup()
    if not rows:
        print(
            f"The Snowflake enterprise application with ID {AUDIENCE_APP} does not exist in this tenant.",
            flush=True,
        )
        action = [
            "ad",
            "sp",
            "create",
            "--id",
            AUDIENCE_APP,
            "--query",
            "{id:id,name:displayName,appId:appId}",
        ]
        purpose = f"Add the local service principal for Snowflake’s existing published application in tenant {tenant_id}. This enables the Snowflake token audience; the command assigns no Azure role."
        if preview:
            print(
                f"[PROPOSED CHANGE] {purpose}\n  $ {shlex.join(['az', *action, '--only-show-errors', '-o', 'json'])}",
                flush=True,
            )
            return
        az(*action, purpose=purpose, write=True)
        for _ in range(8):
            rows = lookup()
            if rows:
                break
            time.sleep(2)
    if (
        len(rows) != 1
        or rows[0]["appId"] != AUDIENCE_APP
        or rows[0]["enabled"] is not True
    ):
        raise ValueError(
            "The published Snowflake application must resolve to one enabled tenant service principal"
        )
    print(
        f"Verified enterprise app {rows[0]['name']} (application {AUDIENCE_APP}, tenant object {rows[0]['id']}). The existing registration will be reused.",
        flush=True,
    )


def main() -> None:
    ado = DevOps.from_job()
    phase = os.getenv("BOOTSTRAP_PHASE", "preview")
    if phase not in {"preview", "foundation", "complete"}:
        raise ValueError("Unexpected bootstrap phase")
    subscription = str(UUID(os.environ["ADF_SUBSCRIPTION_ID"]))
    account = az(
        "account",
        "show",
        "--subscription",
        subscription,
        purpose=f"Verify the target subscription {subscription} and its tenant.",
    )
    if account["id"] != subscription or account["state"] != "Enabled":
        raise ValueError("The selected Azure subscription is unavailable")
    selected = az(
        "account",
        "show",
        "--query",
        "tenantId",
        purpose="Verify which Entra tenant will receive directory-scoped Azure CLI commands.",
    )
    if selected != account["tenantId"]:
        raise ValueError(
            f"Sign the administrative CLI into tenant {account['tenantId']} before configuring the enterprise application"
        )
    os.environ["AZURE_TENANT_ID"] = account["tenantId"]
    bootstrap_id = int(os.environ["SYSTEM_DEFINITIONID"])
    bootstrap = ado.request(
        f"build/definitions/{bootstrap_id}",
        purpose="Find the current bootstrap definition, its repository and its GUI folder.",
    )
    if (
        bootstrap.get("name") != "snow-adf-bootstrap"
        or bootstrap["process"]["yamlFilename"].lstrip("/") != ".ado/bootstrap.yml"
    ):
        raise ValueError("Use the registered snow-adf-bootstrap pipeline")
    release = [
        ado.definition(f"snow-adf-{name}", folder=bootstrap["path"])
        for name in ("deploy", "smoke")
    ]
    if any(
        d["repository"]["id"] != bootstrap["repository"]["id"]
        or d["process"]["yamlFilename"].lstrip("/") != f".ado/{name}.yml"
        for d, name in zip(release, ("deploy", "smoke"), strict=True)
    ):
        raise ValueError("The release pipelines are bound to different source")

    if phase == "preview":
        with tempfile.TemporaryDirectory() as temporary:
            observed = Path(temporary) / "existing-identities.json"
            step("azure_setup.py", "preview", "--output", str(observed))
            principal = json.loads(observed.read_text()).get("ciPrincipalId")
            if principal:
                os.environ["CI_PRINCIPAL_ID"] = str(UUID(principal))
        audience_application(account["tenantId"], preview=True)
        matches = ado.request(
            "serviceendpoint/endpoints?endpointNames=" + ENDPOINT,
            purpose=f"Look for the release service connection {ENDPOINT} in {ado.project}.",
        )["value"]
        if matches:
            print(
                f"Found {ENDPOINT} with ID {matches[0]['id']}. Apply will validate its exact trust and restrict authorization to release definitions {[r['id'] for r in release]}.",
                flush=True,
            )
        else:
            print(
                f"{ENDPOINT} is absent. Apply will create a federated connection, bind the returned issuer and subject to the selected CI identity, and authorize only release definitions {[r['id'] for r in release]}.",
                flush=True,
            )
        step("snowflake_deploy.py", "preview")
        print(
            "Read-only bootstrap preview complete. Review the proposed identities, grants, and scopes before choosing foundation or complete.",
            flush=True,
        )
        return

    with tempfile.TemporaryDirectory() as temporary:
        identity_file = Path(temporary) / "identities.json"
        step("azure_setup.py", "identities", "--output", str(identity_file))
        identities = json.loads(identity_file.read_text())
        os.environ["CI_PRINCIPAL_ID"] = str(UUID(identities["ciPrincipalId"]))
        runtime_client = str(UUID(identities["runtimeClientId"]))
        os.environ["RUNTIME_CLIENT_ID"] = runtime_client

        audience_application(account["tenantId"], preview=False)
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
        ado.authorize(
            "endpoint", endpoint["id"], [item["id"] for item in release], exclusive=True
        )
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
        ado.save_group_values(
            ado.group(), {"RUNTIME_CLIENT_ID": runtime_client}, GROUP_SETTINGS
        )
        print(
            "Established both identity trusts and verified the Azure DevOps binding.",
            flush=True,
        )
        if phase == "complete":
            step("snowflake_deploy.py", "egress")


if __name__ == "__main__":
    main()
