import argparse
import unittest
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
