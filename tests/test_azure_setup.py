import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import azure_setup

GROUP = "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/sample"
FACTORY = GROUP + "/providers/Microsoft.DataFactory/factories/sample"


class AzureSetupTests(unittest.TestCase):
    def test_role_drift_cannot_add_factory_authoring_permissions(self):
        with patch.object(azure_setup, "az", return_value=[]):
            role_id, definition = azure_setup.existing_role(GROUP, FACTORY)
        properties = definition["properties"]
        properties["permissions"][0]["actions"].append(
            "Microsoft.DataFactory/factories/write"
        )
        role = properties | {"name": role_id}
        with (
            patch.object(azure_setup, "az", return_value=[role]),
            self.assertRaisesRegex(ValueError, "differs from"),
        ):
            azure_setup.existing_role(GROUP, FACTORY)

    def test_inherited_role_broader_than_configured_scope_stops_bootstrap(self):
        higher = {
            "scope": GROUP,
            "roleDefinitionId": GROUP + "/roles/" + azure_setup.READER_ROLE,
        }
        with (
            patch.object(azure_setup, "az", return_value=[higher]),
            self.assertRaisesRegex(ValueError, "unexpected role"),
        ):
            azure_setup.has_expected_assignment(
                {"principalId": "ci-principal", "name": "ci"},
                FACTORY,
                azure_setup.READER_ROLE,
            )

    def test_existing_federation_subject_is_case_sensitive_and_never_overwritten(self):
        name = "id-snow-adf-runtime"
        identity = {
            "name": name,
            "id": GROUP
            + "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/"
            + name,
            "clientId": "client",
            "principalId": "principal",
            "tags": {
                "snow-adf-installation": azure_setup.installation(FACTORY),
                "snow-adf-identity": "runtime",
            },
        }
        args = argparse.Namespace(
            identity=name,
            credential="snowflake",
            subject="MiXeD",
            issuer="https://issuer.example.com",
        )
        existing = {
            "issuer": args.issuer,
            "subject": "mixed",
            "audiences": [azure_setup.AUDIENCE],
        }
        with (
            patch.object(
                azure_setup,
                "az",
                side_effect=[identity, [{"name": "snowflake"}], existing],
            ) as cli,
            self.assertRaisesRegex(ValueError, "exact trust"),
        ):
            azure_setup.federate("sample", FACTORY, {"runtime": name}, args)
        self.assertTrue(
            all("create" not in request.args for request in cli.call_args_list)
        )

    def test_unowned_identity_is_preserved(self):
        identity = {"name": "id-snow-adf-runtime", "tags": {}}
        with self.assertRaisesRegex(ValueError, "another installation"):
            azure_setup.require_ownership(identity, FACTORY, "runtime")

    def test_preview_missing_factory_identities_and_provider_only_reads(self):
        subscription = GROUP.split("/")[2]
        account = {
            "id": subscription,
            "name": "example",
            "tenantId": "tenant",
            "state": "Enabled",
        }
        reads = [account, True, [], "NotRegistered", [], []]
        output = io.StringIO()
        env = {
            "ADF_SUBSCRIPTION_ID": subscription,
            "ADF_RESOURCE_GROUP": "sample",
            "ADF_FACTORY_NAME": "sample",
        }
        with (
            patch.dict(os.environ, env),
            patch.object(sys, "argv", ["azure_setup.py", "preview"]),
            patch.object(azure_setup, "az", side_effect=reads) as cli,
            contextlib.redirect_stdout(output),
        ):
            azure_setup.main()
        self.assertEqual(cli.call_count, len(reads))
        self.assertTrue(
            all(
                call.kwargs["purpose"] and not call.kwargs.get("write")
                for call in cli.call_args_list
            )
        )
        for expected in (
            "Factory sample is missing",
            "NotRegistered",
            "id-snow-adf-ci is missing",
            "id-snow-adf-runtime is missing",
            "Read-only Azure preview complete",
        ):
            self.assertIn(expected, output.getvalue())

    def test_every_real_azure_command_announces_its_exact_arguments_before_execution(
        self,
    ):
        events = []
        with (
            patch.dict(os.environ, {"ADF_SUBSCRIPTION_ID": GROUP.split("/")[2]}),
            patch.object(
                azure_setup,
                "announce",
                side_effect=lambda *a, **kw: events.append(("announce", a, kw)),
            ),
            patch.object(
                azure_setup.subprocess,
                "run",
                side_effect=lambda command, **kw: (
                    events.append(("execute", command))
                    or argparse.Namespace(returncode=0, stdout="{}")
                ),
            ),
        ):
            azure_setup.az(
                "identity",
                "show",
                "-n",
                "name",
                purpose="Look up the existing identity.",
            )
        self.assertEqual(events[0][0], "announce")
        self.assertEqual(events[1][0], "execute")
        self.assertEqual(events[0][1][0], events[1][1])
        self.assertFalse(events[0][2]["write"])

    def test_preview_outputs_an_empty_object_for_a_missing_resource_group(self):
        subscription = GROUP.split("/")[2]
        account = {
            "id": subscription,
            "name": "example",
            "tenantId": "tenant",
            "state": "Enabled",
        }
        env = {
            "ADF_SUBSCRIPTION_ID": subscription,
            "ADF_RESOURCE_GROUP": "sample",
            "ADF_FACTORY_NAME": "sample",
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "observed.json"
            with (
                patch.dict(os.environ, env),
                patch.object(
                    sys, "argv", ["azure_setup.py", "preview", "--output", str(path)]
                ),
                patch.object(azure_setup, "az", side_effect=[account, False]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                azure_setup.main()
            self.assertEqual(json.loads(path.read_text()), {})
