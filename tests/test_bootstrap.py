"""An Entra administrator needs only their tenant login to prepare the audience."""

import contextlib
import io
import unittest
from unittest.mock import Mock, patch

from scripts import azure_admin, azure_setup
from scripts.ado import DevOps

TENANT = "00000000-0000-0000-0000-000000000001"
PRINCIPAL = "00000000-0000-0000-0000-000000000002"


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.transcript = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.app = {
            "id": PRINCIPAL,
            "appId": azure_admin.SNOWFLAKE_APP,
            "enabled": True,
        }

    def run_entra(self, outcomes, *, mode, confirm=None):
        with patch.object(
            azure_setup.AzureCLI, "execute", side_effect=outcomes
        ) as execute:
            handoff = azure_admin.run(
                {}, "entra", mode=mode, tenant_id=TENANT, confirm=confirm
            )
        for call in execute.call_args_list:
            self.assertNotIn("--subscription", call.args[0])
        return handoff

    def test_absence_plans_exact_graph_command_without_subscriptions_or_writes(self):
        self.assertIsNone(self.run_entra([TENANT, []], mode="plan"))
        self.assertIn(
            f"az ad sp create --id {azure_admin.SNOWFLAKE_APP}",
            self.transcript.getvalue(),
        )

    def test_apply_requires_confirmation_and_post_read_of_enabled_app(self):
        with self.assertRaisesRegex(ValueError, "declined"):
            self.run_entra([TENANT, []], mode="apply", confirm=lambda _: False)
        result = self.run_entra(
            [TENANT, [], TENANT, [], {}, TENANT, [self.app]],
            mode="apply",
            confirm=lambda _: True,
        )
        self.assertEqual(
            result,
            {
                "tenantId": TENANT,
                "principalId": PRINCIPAL,
                "enabled": True,
                "appId": azure_admin.SNOWFLAKE_APP,
            },
        )

    def test_existing_directory_principal_needs_no_write_or_confirmation(self):
        result = self.run_entra(
            [TENANT, [self.app]], mode="apply", confirm=lambda p: self.fail(p)
        )
        self.assertEqual(result["principalId"], PRINCIPAL)
        for rows in (
            [self.app | {"enabled": False}],
            [self.app, self.app],
            [self.app | {"appId": PRINCIPAL}],
        ):
            with self.assertRaisesRegex(ValueError, "exactly one enabled"):
                self.run_entra([TENANT, rows], mode="apply")

    def test_different_tenant_at_entry_or_after_prompt_stops_before_graph_change(self):
        with self.assertRaisesRegex(ValueError, "Sign Azure CLI"):
            self.run_entra([PRINCIPAL], mode="apply")
        with self.assertRaisesRegex(ValueError, "Sign Azure CLI"):
            self.run_entra(
                [TENANT, [], PRINCIPAL], mode="apply", confirm=lambda _: True
            )

    def test_settings_update_refuses_unrelated_or_conflicting_values_before_any_write(
        self,
    ):
        ado = DevOps("https://dev.azure.com/example", "private")
        ado.request = Mock()
        with self.assertRaises(ValueError):
            ado.save_group_values(
                {"variables": {"PRIVATE": {"isSecret": True}}},
                {"CLIENT": "id"},
                {"CLIENT"},
            )
        with self.assertRaises(ValueError):
            ado.save_group_values(
                {"variables": {"CLIENT": {"value": "old"}}},
                {"CLIENT": "new"},
                {"CLIENT"},
            )
        ado.request.assert_not_called()
