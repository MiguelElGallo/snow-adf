import http.client
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

from scripts import snowflake_deploy as deploy
from snowflake import handler

SUB = "7fe2690d-a4b3-4ff9-91ee-12bfb9cf71d4"
RUN = "63e949b3-c533-4948-af3f-5dbc9af49369"
TARGET = (None, SUB, "Dév(1)", "existing-factory")


class ProcedureTests(unittest.TestCase):
    def test_existing_pipeline_accepts_exact_nested_object(self):
        parameters = {
            "filenames": ["folder/a.csv", "folder/b.csv"],
            "options": {"mode": "delta"},
            "count": 2,
        }
        with (
            patch.object(
                handler, "arm_headers", return_value={"Authorization": "Bearer test"}
            ),
            patch.object(handler, "request_json", return_value={"runId": RUN}) as send,
        ):
            self.assertEqual(
                handler.trigger(*TARGET, "Load (daily)", parameters), {"runId": RUN}
            )
        operation, method, host, path, body, headers = send.call_args.args
        self.assertEqual(
            (operation, method, host), ("ADF_START", "POST", "management.azure.com")
        )
        self.assertEqual(
            path,
            f"/subscriptions/{SUB}/resourceGroups/D%C3%A9v%281%29/providers/"
            "Microsoft.DataFactory/factories/existing-factory/pipelines/Load%20%28daily%29/"
            "createRun?api-version=2018-06-01",
        )
        self.assertEqual(json.loads(body), parameters)
        self.assertEqual(headers["Content-Type"], "application/json")
        send.assert_called_once()

    def test_validation_happens_before_minting_any_token(self):
        with patch.object(handler, "arm_headers") as auth:
            for name in (
                "../outside",
                "bad?view=true",
                "https://other",
                "starts+here",
                "bad\\name",
            ):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    handler.trigger(*TARGET, name, {})
            with self.assertRaises(TypeError):
                handler.trigger(*TARGET, "ok", ["a.csv"])
            with self.assertRaises(ValueError):
                handler.get_run(*TARGET, "http://other")
            with self.assertRaises(ValueError):
                handler.get_run(None, SUB, "a/b", "existing-factory", RUN)
            auth.assert_not_called()

    def test_python_wif_binding_and_entra_exchange(self):
        secrets = Mock()
        secrets.get_wif_token.return_value = "assertion-for-test"
        with (
            patch.dict(
                "sys.modules", {"snowflake.snowpark": SimpleNamespace(secrets=secrets)}
            ),
            patch.object(
                handler,
                "request_json",
                return_value={"access_token": "access-for-test"},
            ) as exchange,
        ):
            self.assertEqual(
                handler.arm_headers(), {"Authorization": "Bearer access-for-test"}
            )
        secrets.get_wif_token.assert_called_once_with(
            "adf_identity", "api://AzureADTokenExchange"
        )
        operation, method, host, path, body, _ = exchange.call_args.args
        self.assertEqual(
            (operation, method, host),
            ("ENTRA_TOKEN", "POST", "login.microsoftonline.com"),
        )
        self.assertEqual(path, f"/{handler.TENANT_ID}/oauth2/v2.0/token")
        fields = parse_qs(body.decode())
        self.assertEqual(fields["scope"], ["https://management.azure.com/.default"])
        self.assertEqual(fields["client_assertion"], ["assertion-for-test"])
        self.assertEqual(fields["grant_type"], ["client_credentials"])

    def test_status_returns_only_public_run_fields(self):
        azure = {
            "runId": RUN,
            "pipelineName": "Any pipeline",
            "status": "Failed",
            "parameters": {"token": "private"},
            "message": "private",
        }
        with (
            patch.object(handler, "arm_headers", return_value={}),
            patch.object(handler, "request_json", return_value=azure) as get,
        ):
            status = handler.get_run(*TARGET, RUN)
        self.assertEqual(
            status,
            {
                "runId": RUN,
                "pipelineName": "Any pipeline",
                "status": "Failed",
                "runStart": None,
                "runEnd": None,
            },
        )
        operation, method, host, path = get.call_args.args
        self.assertEqual(
            (operation, method, host), ("ADF_STATUS", "GET", "management.azure.com")
        )
        self.assertTrue(path.endswith(f"/pipelineruns/{RUN}?api-version=2018-06-01"))

    def test_ambiguous_starts_are_never_replayed(self):
        connection = Mock()
        connection.getresponse.side_effect = http.client.RemoteDisconnected("dropped")
        with (
            patch.object(
                handler.http.client, "HTTPSConnection", return_value=connection
            ),
            self.assertRaisesRegex(RuntimeError, "Check Data Factory Monitor"),
        ):
            handler.request_json("ADF_START", "POST", "management.azure.com", "/")
        connection.request.assert_called_once()
        connection.close.assert_called_once()

    def test_redirect_is_not_followed_and_errors_do_not_echo_parameters(self):
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = 307
        response.getheader.return_value = None
        response.read.return_value = (
            b'{"error":{"code":"BadRequest","message":"secret filename"}}'
        )
        with (
            patch.object(
                handler.http.client, "HTTPSConnection", return_value=connection
            ),
            self.assertRaisesRegex(RuntimeError, "ADF_START HTTP 307") as error,
        ):
            handler.request_json("ADF_START", "POST", "management.azure.com", "/")
        self.assertNotIn("secret filename", str(error.exception))
        connection.request.assert_called_once()


class DcmTests(unittest.TestCase):
    config: ClassVar = {
        "db": "SNOW_ADF",
        "owner": "SNOW_ADF_OWNER",
        "caller": "SNOW_ADF_CALLER",
    }

    def test_build_uses_canonical_handler_for_both_procedures(self):
        with tempfile.TemporaryDirectory() as work:
            project = Path(work)
            deploy.prepare_project(project)
            self.assertTrue((project / "manifest.yml").is_file())
            macro = (project / "sources/macros/adf_runtime.sql").read_text()
            self.assertIn((deploy.SOURCE / "handler.py").read_text(), macro)
            definitions = (project / "sources/definitions/procedures.sql").read_text()
            self.assertIn("TRIGGER_PIPELINE", definitions)
            self.assertIn("GET_PIPELINE_RUN", definitions)
            self.assertIn("'adf_identity' = {{ db }}.API.ADF_IDENTITY", definitions)

    def test_plan_rejects_drop_and_unrelated_objects(self):
        with self.assertRaises(ValueError):
            deploy.check_plan({"status": "PLAN_FAILED"}, self.config)
        for action, kind, name in (
            ("DROP", "PROCEDURE", "SNOW_ADF.API.TRIGGER_PIPELINE(VARCHAR)"),
            ("CREATE", "PROCEDURE", "SNOW_ADF.API.TRIGGER_PIPELINE(VARCHAR)"),
            ("ALTER", "ROLE", "ACCOUNTADMIN"),
            ("CREATE", "TABLE", "SNOW_ADF.API.EXTRA"),
        ):
            with self.subTest(action=action, kind=kind), self.assertRaises(ValueError):
                deploy.check_plan(
                    {
                        "changeset": [
                            {"type": action, "object_id": {"domain": kind, "fqn": name}}
                        ]
                    },
                    self.config,
                )

    def test_plan_rejects_role_grants_outside_the_two_procedures(self):
        changes = [
            {
                "collection_name": "grants",
                "changes": [
                    {
                        "kind": "added",
                        "item_id": {
                            "securable_object_domain": "PROCEDURE",
                            "securable_object_name": "SNOW_ADF.API.GET_PIPELINE_RUN(VARCHAR, VARCHAR, VARCHAR, VARCHAR)",
                        },
                        "changes": [
                            {
                                "collection_name": "privileges",
                                "changes": [
                                    {"kind": "added", "item_id": {"privilege": "USAGE"}}
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
        deploy.check_role_changes(changes, "SNOW_ADF_CALLER", self.config)
        with self.assertRaises(ValueError):
            deploy.check_role_changes(changes, "SNOW_ADF_OWNER", self.config)


if __name__ == "__main__":
    unittest.main()
