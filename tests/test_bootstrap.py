"""Sensitive identity steps must be transparent and safe to replay."""

import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from scripts import bootstrap
from scripts.ado import DevOps


class BootstrapTests(unittest.TestCase):
    def test_absent_published_application_preview_only_reads(self):
        with (
            patch.object(bootstrap, "az", return_value=[]) as az,
            redirect_stdout(io.StringIO()) as log,
        ):
            bootstrap.audience_application("test-tenant", preview=True)
        self.assertEqual(az.call_count, 1)
        self.assertEqual(az.call_args.args[:3], ("ad", "sp", "list"))
        self.assertIn("does not exist", log.getvalue())
        self.assertIn("[PROPOSED CHANGE]", log.getvalue())
        self.assertIn(f"az ad sp create --id {bootstrap.AUDIENCE_APP}", log.getvalue())

    def test_apply_registers_only_snowflake_publisher_and_checks_result(self):
        row = {
            "id": "local-object",
            "name": "Snowflake",
            "appId": bootstrap.AUDIENCE_APP,
            "enabled": True,
        }
        with (
            patch.object(bootstrap, "az", side_effect=[[], {}, [row]]) as az,
            redirect_stdout(io.StringIO()),
        ):
            bootstrap.audience_application("tenant", preview=False)
        creation = az.call_args_list[1]
        self.assertEqual(
            creation.args[:5], ("ad", "sp", "create", "--id", bootstrap.AUDIENCE_APP)
        )
        self.assertIs(creation.kwargs["write"], True)
        self.assertTrue(
            all(
                "--subscription" not in invocation.args
                for invocation in az.call_args_list
            )
        )

    def test_existing_application_is_reused_and_disabled_application_stops(self):
        row = {
            "id": "local-object",
            "name": "Snowflake",
            "appId": bootstrap.AUDIENCE_APP,
            "enabled": True,
        }
        with (
            patch.object(bootstrap, "az", return_value=[row]) as az,
            redirect_stdout(io.StringIO()),
        ):
            bootstrap.audience_application("tenant", preview=False)
        self.assertEqual(az.call_count, 1)
        with (
            patch.object(bootstrap, "az", return_value=[dict(row, enabled=False)]),
            self.assertRaises(ValueError),
        ):
            bootstrap.audience_application("tenant", preview=False)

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
