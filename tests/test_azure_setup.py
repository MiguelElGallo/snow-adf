"""The local Azure packs use tenant-bound handoffs, scoped grants and exact FICs."""

import contextlib
import io
import json
import unittest
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from scripts import azure_admin, azure_setup

TENANT = "00000000-0000-0000-0000-000000000001"
SUB = "00000000-0000-0000-0000-000000000002"
SETTINGS = {
    "ADF_SUBSCRIPTION_ID": SUB,
    "ADF_RESOURCE_GROUP": "sample",
    "ADF_FACTORY_NAME": "sample",
    "SNOWFLAKE_ACCOUNT": "org-account",
    "SNOWFLAKE_DATABASE": "SNOW_ADF",
}
GROUP, FACTORY, NAMES = azure_admin.target(SETTINGS, SUB)


class ExampleAzure:
    def __init__(self):
        self.provider = "NotRegistered"
        self.role: dict | None = None
        self.identities = {}
        self.assignments = {}
        self.credentials = {}
        self.writes = []
        self.reads = []

    def execute(self, cmd):
        command = tuple(cmd[1:])
        if command[:2] == ("account", "show"):
            self.reads.append(command)
            return {"id": SUB, "name": "sample", "tenantId": TENANT, "state": "Enabled"}
        if command[:2] == ("resource", "show"):
            self.reads.append(command)
            return {
                "id": FACTORY,
                "location": "northeurope",
                "type": "Microsoft.DataFactory/factories",
            }
        if command[:2] == ("provider", "show"):
            self.reads.append(command)
            return self.provider
        if command[:2] == ("provider", "register"):
            self.writes.append(command)
            self.provider = "Registered"
            return None
        if command[:3] == ("role", "definition", "list"):
            self.reads.append(command)
            return [self.role] if self.role else []
        if command[0] == "rest" and command[2] == "put":
            self.writes.append(command)
            desired = json.loads(command[command.index("--body") + 1])["properties"]
            self.role = desired | {"name": azure_setup.resource_role_id(FACTORY)}
            return None
        if command[:2] == ("identity", "show"):
            self.reads.append(command)
            item = self.identities.get(command[command.index("-n") + 1])
            if item is None:
                raise azure_setup.AzureCLIError(
                    "ERROR: (ResourceNotFound) There is no identity at this path."
                )
            return dict(item)
        if command[:2] == ("identity", "create"):
            self.writes.append(command)
            name = command[command.index("-n") + 1]
            purpose = next(p for p, n in NAMES.items() if n == name)
            self.identities[name] = {
                "name": name,
                "id": f"{GROUP}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{name}",
                "clientId": str(uuid5(NAMESPACE_URL, name + "-client")),
                "principalId": str(uuid5(NAMESPACE_URL, name + "-principal")),
                "tenantId": TENANT,
                "tags": {
                    "snow-adf-installation": azure_setup.installation(FACTORY),
                    "snow-adf-identity": purpose,
                },
            }
            return self.identities[name]
        if command[:3] == ("role", "assignment", "list"):
            self.reads.append(command)
            return self.assignments.get(
                command[command.index("--assignee-object-id") + 1], []
            )
        if command[:3] == ("role", "assignment", "create"):
            self.writes.append(command)
            principal = command[command.index("--assignee-object-id") + 1]
            scope = command[command.index("--scope") + 1]
            identifier = command[command.index("--name") + 1]
            self.assignments[principal] = [
                {
                    "id": f"{scope}/providers/Microsoft.Authorization/roleAssignments/{identifier}",
                    "principalId": principal,
                    "scope": scope,
                    "roleDefinitionId": GROUP
                    + "/roles/"
                    + command[command.index("--role") + 1],
                }
            ]
            return None
        if command[:2] == ("identity", "federated-credential"):
            name = command[command.index("--identity-name") + 1]
            if command[2] == "list":
                self.reads.append(command)
                return self.credentials.get(name, [])
            if command[2] == "create":
                self.writes.append(command)
                self.credentials[name] = [
                    {
                        "issuer": command[command.index("--issuer") + 1],
                        "subject": command[command.index("--subject") + 1],
                        "audiences": [command[command.index("--audiences") + 1]],
                        "name": command[command.index("--name") + 1],
                    }
                ]
                return None
        raise AssertionError(f"Unexpected operation {command}")


class AzureSetupTests(unittest.TestCase):
    def setUp(self):
        self.azure = ExampleAzure()
        self.enterContext(
            patch.object(
                azure_setup.AzureCLI, "execute", side_effect=self.azure.execute
            )
        )
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.transcript = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def resources(self, mode="apply", confirm=lambda _: True):
        return azure_admin.run(
            SETTINGS, "resources", mode=mode, tenant_id=TENANT, confirm=confirm
        )

    def test_greenfield_plan_is_read_only_and_shows_future_commands(self):
        self.assertIsNone(self.resources("plan", confirm=lambda text: self.fail(text)))
        self.assertEqual(self.azure.writes, [])
        for command in (
            "az identity create",
            "az role assignment create",
            "az provider register",
            "az rest --method put",
        ):
            self.assertIn(command, self.transcript.getvalue())

    def test_six_scoped_writes_read_back_and_repeat_without_writes(self):
        prompts = []
        verified = self.resources(confirm=lambda text: prompts.append(text) is None)
        self.assertEqual(len(prompts), 6)
        self.assertEqual(len(self.azure.writes), 6)
        self.assertEqual(verified["tenantId"], TENANT)
        self.assertEqual(verified["factoryId"], FACTORY)
        self.assertEqual(
            verified["runtimeRoleId"], azure_setup.resource_role_id(FACTORY)
        )
        for purpose in NAMES:
            row = self.azure.assignments[verified[purpose + "PrincipalId"]][0]
            self.assertEqual(verified[purpose + "AssignmentId"], row["id"])
            self.assertEqual(
                row["scope"], verified["ciResourceId"] if purpose == "ci" else FACTORY
            )
        self.azure.writes.clear()
        for mode in ("plan", "apply"):
            self.assertEqual(
                self.resources(mode, confirm=lambda p: self.fail(p)), verified
            )
        self.assertEqual(self.azure.writes, [])

    def test_confirmed_partial_changes_resume_and_use_actual_existing_assignment_id(
        self,
    ):
        confirmations = iter((True, True, False))
        with self.assertRaisesRegex(ValueError, "declined"):
            self.resources(confirm=lambda _: next(confirmations))
        self.assertEqual(len(self.azure.writes), 2)
        verified = self.resources()
        self.assertEqual(len(self.azure.writes), 6)
        row = self.azure.assignments[verified["ciPrincipalId"]][0]
        row["id"] = row["id"].rsplit("/", 1)[0] + "/" + TENANT
        self.assertEqual(self.resources("plan")["ciAssignmentId"], row["id"])

    def test_preexisting_broad_role_assignment_foreign_tags_and_role_drift_stop_before_writes(
        self,
    ):
        verified = self.resources()
        row = self.azure.assignments[verified["runtimePrincipalId"]][0]
        row["scope"] = GROUP
        self.azure.writes.clear()
        with self.assertRaisesRegex(ValueError, "unexpected role"):
            self.resources()
        row["scope"] = FACTORY
        assert self.azure.role is not None
        self.azure.role["permissions"][0]["actions"].append(
            "Microsoft.DataFactory/factories/write"
        )
        with self.assertRaisesRegex(ValueError, "differs"):
            self.resources()
        self.azure.role["permissions"][0]["actions"].pop()
        self.azure.identities[NAMES["ci"]]["tags"].clear()
        with self.assertRaisesRegex(ValueError, "another installation"):
            self.resources()
        self.assertEqual(self.azure.writes, [])

    def test_bind_uses_delegated_identity_scope_and_rejects_disabled_or_extra_trust(
        self,
    ):
        azure = self.resources()
        source = {
            "tenantId": TENANT,
            "subscriptionId": SUB,
            "ciClientId": azure["ciClientId"],
            "endpointId": SUB,
            "issuer": "https://issuer.example.com/Org/",
            "subject": "sc://Example/Org/CONNECTION",
            "trustBindingReady": True,
        }

        def bind(mode, supplied=source):
            return azure_admin.run(
                SETTINGS,
                "bind-ci",
                mode=mode,
                tenant_id=TENANT,
                azure=azure,
                source=supplied,
                confirm=lambda _: True,
            )

        self.azure.writes.clear()
        self.azure.reads.clear()
        with self.assertRaisesRegex(ValueError, "verified controls"):
            bind("apply", source | {"trustBindingReady": False})
        self.assertIsNone(bind("plan"))
        result = bind("apply")
        self.assertEqual(result["subject"], source["subject"])
        self.assertEqual(result["identityResourceId"], azure["ciResourceId"])
        self.assertEqual(result, bind("apply"))
        self.assertEqual(len(self.azure.writes), 1)
        self.assertFalse(
            any(
                c[0] in {"ad", "role", "provider", "resource", "group"}
                for c in self.azure.reads
            )
        )
        row = self.azure.credentials[NAMES["ci"]][0]
        row["subject"] = row["subject"].lower()
        with self.assertRaisesRegex(ValueError, "exact subject"):
            bind("apply")
        row["subject"] = source["subject"]
        self.azure.credentials[NAMES["ci"]].append(row | {"name": "other"})
        with self.assertRaisesRegex(ValueError, "additional federated"):
            bind("apply")
        self.assertEqual(len(self.azure.writes), 1)

    def test_runtime_requires_matching_verified_secret_and_exact_identity(self):
        azure = self.resources()
        source = {
            "tenantId": TENANT,
            "ciPrincipalId": azure["ciPrincipalId"],
            "account": "ORG-ACCOUNT",
            "identityReady": True,
            "foundationReady": True,
            "database": "SNOW_ADF",
            "schema": "API",
            "secretName": "SNOW_ADF.API.ADF_IDENTITY",
            "issuer": "https://issuer.example.com",
            "subject": "Snowflake:Workload:AbC",
        }

        def bind(supplied, inventory=azure):
            return azure_admin.run(
                SETTINGS,
                "bind-runtime",
                mode="apply",
                tenant_id=TENANT,
                azure=inventory,
                source=supplied,
                confirm=lambda _: True,
            )

        self.azure.writes.clear()
        for wrong in (
            {"secretName": "OTHER.API.ADF_IDENTITY"},
            {"account": "other"},
            {"identityReady": False},
        ):
            with self.assertRaises(ValueError):
                bind(source | wrong)
        with self.assertRaisesRegex(ValueError, "live managed identity"):
            bind(source, azure | {"runtimeClientId": SUB})
        self.assertEqual(self.azure.writes, [])
        self.assertEqual(bind(source)["audience"], azure_setup.AUDIENCE)
        self.assertEqual(len(self.azure.writes), 1)

    def test_denied_identity_lookup_cannot_be_treated_as_an_absent_name(self):
        def denied(cmd):
            if cmd[1:3] == ["identity", "show"]:
                raise azure_setup.AzureCLIError(
                    "ERROR: (AuthorizationFailed) Reading the identity was denied."
                )
            return self.azure.execute(cmd)

        with (
            patch.object(azure_setup.AzureCLI, "execute", side_effect=denied),
            self.assertRaisesRegex(azure_setup.AzureCLIError, "AuthorizationFailed"),
        ):
            self.resources()
        self.assertEqual(self.azure.writes, [])

    def test_existing_fic_must_be_verified_before_restoring_its_principals_rights(self):
        azure = self.resources()
        principal = azure["runtimePrincipalId"]
        row = {
            "name": "snowflake-runtime",
            "issuer": "https://issuer.example.com",
            "subject": "OriginalCase",
            "audiences": [azure_setup.AUDIENCE],
        }
        self.azure.credentials[NAMES["runtime"]] = [row]
        self.azure.assignments[principal] = []
        self.azure.writes.clear()
        self.assertIsNone(self.resources("plan"))
        with self.assertRaisesRegex(ValueError, "existing federated workload"):
            self.resources()
        verified = {
            "identityResourceId": azure["runtimeResourceId"].lower(),
            "issuer": row["issuer"],
            "subject": row["subject"],
            "audience": azure_setup.AUDIENCE,
        }

        def repair(binding):
            return azure_admin.run(
                SETTINGS,
                "resources",
                mode="apply",
                tenant_id=TENANT,
                source={"bind-runtime": binding},
                confirm=lambda _: True,
            )

        with self.assertRaisesRegex(ValueError, "binding differs"):
            repair(verified | {"subject": "originalcase"})
        self.assertEqual(self.azure.writes, [])
        requested = []

        def proof_for(stage):
            requested.append(stage)
            return verified

        restored = azure_admin.run(
            SETTINGS,
            "resources",
            mode="apply",
            tenant_id=TENANT,
            source=proof_for,
            confirm=lambda _: True,
        )
        self.assertEqual(restored["runtimeAssignmentId"], azure["runtimeAssignmentId"])
        self.assertEqual(requested, ["bind-runtime"])
        self.assertEqual(len(self.azure.writes), 1)
        azure_admin.run(
            SETTINGS,
            "resources",
            mode="plan",
            tenant_id=TENANT,
            source=lambda s: self.fail(s),
        )

    def test_fic_appearing_while_principal_grant_awaits_approval_stops_the_write(self):
        azure = self.resources()
        self.azure.assignments[azure["runtimePrincipalId"]] = []
        self.azure.writes.clear()

        def concurrent_federation(_):
            self.azure.credentials[NAMES["runtime"]] = [
                {
                    "name": "snowflake-runtime",
                    "issuer": "https://issuer.example.com",
                    "subject": "new-during-prompt",
                    "audiences": [azure_setup.AUDIENCE],
                }
            ]
            return True

        with self.assertRaisesRegex(ValueError, "changed while reviewing"):
            self.resources(confirm=concurrent_federation)
        self.assertEqual(self.azure.writes, [])

    def test_transient_directory_propagation_retries_only_explicit_rejections(self):
        self.resources()
        self.azure.assignments.clear()
        self.azure.writes.clear()
        failure = ["PrincipalNotFound", "UnknownTransportError"]
        attempts = []

        def delayed(cmd):
            if cmd[1:4] == ["role", "assignment", "create"]:
                attempts.append(cmd)
                if failure:
                    raise azure_setup.AzureCLIError(
                        f"ERROR: ({failure.pop(0)}) The operation failed."
                    )
            return self.azure.execute(cmd)

        with (
            patch.object(azure_setup.AzureCLI, "execute", side_effect=delayed),
            patch.object(azure_setup.time, "sleep"),
            self.assertRaisesRegex(azure_setup.AzureCLIError, "UnknownTransportError"),
        ):
            self.resources()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(self.azure.writes, [])
