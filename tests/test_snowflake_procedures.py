import io
import json
import ssl
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

from scripts import snowflake_deploy as deploy
from snowflake import api, handler

SUB = "7fe2690d-a4b3-4ff9-91ee-12bfb9cf71d4"
RUN = "63e949b3-c533-4948-af3f-5dbc9af49369"
TARGET = (SUB, "Dév(1)", "existing-factory")
ASSERTION = "assertion-for-test"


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
                handler.adf_request(
                    None, ASSERTION, "START", *TARGET, "Load (daily)", parameters
                ),
                {"runId": RUN},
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

    def test_validation_happens_before_any_entra_exchange_or_arm_request(self):
        with patch.object(handler, "arm_headers") as auth:
            for name in (
                "../outside",
                "bad?view=true",
                "https://other",
                "starts+here",
                "bad\\name",
            ):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    handler.adf_request(None, ASSERTION, "START", *TARGET, name, {})
            with self.assertRaises(TypeError):
                handler.adf_request(None, ASSERTION, "START", *TARGET, "ok", ["a.csv"])
            with self.assertRaises(ValueError):
                handler.adf_request(
                    None, ASSERTION, "STATUS", *TARGET, "http://other", {}
                )
            with self.assertRaises(ValueError):
                handler.adf_request(
                    None, ASSERTION, "STATUS", SUB, "a/b", "existing-factory", RUN, {}
                )
            with self.assertRaises(ValueError):
                handler.adf_request(None, ASSERTION, "OTHER", *TARGET, RUN, {})
            auth.assert_not_called()

    def test_worker_exchanges_its_inline_assertion_with_entra(self):
        with patch.object(
            handler,
            "request_json",
            return_value={"access_token": "access-for-test"},
        ) as exchange:
            self.assertEqual(
                handler.arm_headers(ASSERTION),
                {"Authorization": "Bearer access-for-test"},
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
            status = handler.adf_request(None, ASSERTION, "STATUS", *TARGET, RUN, {})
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

    def test_public_python_api_binds_inputs_and_collects_only_worker_metadata(self):
        session = Mock()
        payload = {
            "filenames": ["folder/a.csv", "contains'quote.csv"],
            "nested": {"enabled": True},
        }
        data = {"runId": RUN}
        session.sql.return_value.collect.return_value = [(json.dumps(data),)]
        self.assertEqual(api.trigger(session, *TARGET, "Load (daily)", payload), data)
        (statement,) = session.sql.call_args.args
        self.assertIn(
            "CALL {{ db }}.API.ADF_REQUEST(\n    SYSTEM$ISSUE_WORKLOAD_IDENTITY_FEDERATION_TOKEN(",
            statement,
        )
        self.assertIn('{"aud":"api://AzureADTokenExchange"}', statement)
        self.assertNotIn("Load (daily)", statement)
        self.assertNotIn("SELECT ", statement.upper())
        values = session.sql.call_args.kwargs["params"]
        self.assertEqual(values[:-1], ["START", *TARGET, "Load (daily)"])
        self.assertEqual(json.loads(values[-1]), payload)
        session.sql.return_value.collect.assert_called_once_with()
        session.sql.reset_mock()
        session.sql.return_value.collect.return_value = [(data,)]
        self.assertEqual(api.get_run(session, *TARGET, RUN), data)
        self.assertEqual(
            session.sql.call_args.kwargs["params"], ["STATUS", *TARGET, RUN, "{}"]
        )

    def test_ambiguous_starts_are_never_replayed(self):
        client = Mock()
        certificate = ssl.SSLCertVerificationError(
            1, "private endpoint with private assertion"
        )
        certificate.verify_code = 20
        client.request.side_effect = ConnectionError(certificate)
        with (
            patch.object(handler, "tls_context"),
            patch.object(handler.http.client, "HTTPSConnection", return_value=client),
            self.assertRaisesRegex(
                RuntimeError, "Check Data Factory Monitor"
            ) as caught,
        ):
            handler.request_json("ADF_START", "POST", "management.azure.com", "/")
        client.request.assert_called_once()
        client.close.assert_called_once()
        self.assertIn("SSLCertVerificationError", str(caught.exception))
        self.assertIn("verify_code=20", str(caught.exception))
        self.assertIn("unable to get local issuer certificate", str(caught.exception))
        self.assertNotIn("private", str(caught.exception))

    def test_redirect_is_not_followed_and_errors_do_not_echo_parameters(self):
        client = Mock()
        response = client.getresponse.return_value
        response.status = 307
        response.getheader.return_value = None
        response.read.return_value = (
            b'{"error":{"code":"BadRequest","message":"secret filename"}}'
        )
        with (
            patch.object(handler, "tls_context") as context,
            patch.object(
                handler.http.client, "HTTPSConnection", return_value=client
            ) as connection,
            self.assertRaisesRegex(RuntimeError, "ADF_START HTTP 307") as error,
        ):
            handler.request_json(
                "ADF_START", "POST", "management.azure.com", "/", b"secret filename"
            )
        self.assertNotIn("secret filename", str(error.exception))
        client.close.assert_called_once()
        client.request.assert_called_once()
        connection.assert_called_once_with(
            "management.azure.com", timeout=20, context=context.return_value
        )

    def test_entra_error_reports_public_provider_code_without_body(self):
        client = Mock()
        response = client.getresponse.return_value
        response.status = 401
        response.getheader.return_value = None
        response.read.return_value = b'{"error":"invalid_client","error_codes":[70021],"error_description":"SECRET"}'
        with (
            patch.object(handler, "tls_context") as context,
            patch.object(
                handler.http.client, "HTTPSConnection", return_value=client
            ) as connection,
            self.assertRaises(RuntimeError) as error,
        ):
            handler.request_json(
                "ENTRA_TOKEN", "POST", "login.microsoftonline.com", "/token"
            )
        self.assertIn("AADSTS70021", str(error.exception))
        self.assertNotIn("SECRET", str(error.exception))
        connection.assert_called_once_with(
            "login.microsoftonline.com", timeout=20, context=context.return_value
        )

    def test_oversized_response_is_read_once_with_a_byte_limit(self):
        response = Mock()
        response.read.return_value = b"123456789"
        with patch.object(handler, "MAX_RESPONSE_BYTES", 8):
            self.assertIsNone(handler.read_json(response))
        response.read.assert_called_once_with(9)

    def test_tls_context_uses_certifi_even_when_the_environment_points_elsewhere(self):
        certifi = Mock()
        certifi.where.return_value = "/installed/certifi/cacert.pem"
        handler.tls_context.cache_clear()
        self.addCleanup(handler.tls_context.cache_clear)
        with (
            patch.dict("sys.modules", {"certifi": certifi}),
            patch.dict(
                "os.environ",
                {"SSL_CERT_FILE": "/wrong.pem", "REQUESTS_CA_BUNDLE": "/wrong.pem"},
            ),
            patch.object(handler.ssl, "create_default_context") as create,
        ):
            self.assertIs(handler.tls_context(), create.return_value)
            self.assertIs(handler.tls_context(), create.return_value)
        create.assert_called_once_with(cafile=certifi.where.return_value)
        certifi.where.assert_called_once_with()


class DcmTests(unittest.TestCase):
    config: ClassVar = {
        "account": "MYORG-MYACCOUNT",
        "db": "SNOW_ADF",
        "owner": "SNOW_ADF_OWNER",
        "caller": "SNOW_ADF_CALLER",
    }

    def test_build_keeps_the_public_python_apis_and_separates_the_private_worker(self):
        with tempfile.TemporaryDirectory() as work:
            project = Path(work)
            config = {
                **self.config,
                "db": "ALTERNATE_DB",
                "owner": "ALTERNATE_DB_OWNER",
            }
            deploy.prepare_project(project, config)
            manifest = (project / "manifest.yml").read_text()
            self.assertIn("default_target: RELEASE\ntargets:\n  RELEASE:", manifest)
            self.assertIn('account_identifier: "MYORG-MYACCOUNT"', manifest)
            self.assertIn('project_name: "ALTERNATE_DB.API.ADF_PROJECT"', manifest)
            self.assertIn('project_owner: "ALTERNATE_DB_OWNER"', manifest)
            macro = (project / "sources/macros/adf_runtime.sql").read_text()
            self.assertIn((deploy.SOURCE / "handler.py").read_text(), macro)
            api_macro = (project / "sources/macros/adf_api.sql").read_text()
            self.assertIn((deploy.SOURCE / "api.py").read_text(), api_macro)
            definitions = (project / "sources/definitions/procedures.sql").read_text()
            self.assertIn("TRIGGER_PIPELINE", definitions)
            self.assertIn("GET_PIPELINE_RUN", definitions)
            self.assertIn(
                "DEFINE SECURE PROCEDURE {{ db }}.API.ADF_REQUEST", definitions
            )
            self.assertNotIn(
                "GRANT USAGE ON PROCEDURE {{ db }}.API.ADF_REQUEST", definitions
            )
            self.assertNotIn("SECRETS =", definitions)
            self.assertNotIn("LANGUAGE SQL", definitions)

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
        changes[0]["changes"][0]["item_id"]["securable_object_name"] = (
            "SNOW_ADF.API." + deploy.PRIVATE_SIGNATURE
        )
        with self.assertRaises(ValueError):
            deploy.check_role_changes(changes, "SNOW_ADF_CALLER", self.config)
        changes[0]["changes"][0]["changes"][0]["changes"][0]["item_id"]["privilege"] = (
            "OWNERSHIP"
        )
        deploy.check_role_changes(changes, "SNOW_ADF_OWNER", self.config)

    def test_private_worker_readback_rejects_a_caller_usage_grant(self):
        rows = [
            {
                "PRIVILEGE": "OWNERSHIP",
                "GRANTEE_TYPE": "ROLE",
                "GRANTEE": "SNOW_ADF_OWNER",
            }
        ]
        with (
            patch.object(deploy, "query", return_value=rows),
            redirect_stdout(io.StringIO()),
        ):
            deploy.verify_worker_grants(self.config)
            rows.append(
                {
                    "PRIVILEGE": "USAGE",
                    "GRANTEE_TYPE": "ROLE",
                    "GRANTEE": "SNOW_ADF_CALLER",
                }
            )
            with self.assertRaises(ValueError):
                deploy.verify_worker_grants(self.config)


class BootstrapAuditTests(unittest.TestCase):
    def test_only_the_procedure_owner_can_issue_and_the_worker_has_no_secret_binding(
        self,
    ):
        config = {
            "db": "ALTERNATE_DB",
            "owner": "ALTERNATE_DB_OWNER",
            "marker": "snow-adf/ALTERNATE_DB",
        }
        sql = deploy.bootstrap_sql("egress", config)
        grants = [
            line.strip()
            for line in sql.splitlines()
            if line.strip().startswith("GRANT") and "ON SECRET" in line
        ]
        self.assertEqual(
            grants,
            [
                "GRANT USAGE ON SECRET ALTERNATE_DB.API.ADF_IDENTITY TO ROLE ALTERNATE_DB_OWNER;"
            ],
        )
        self.assertIn("SHOW GRANTS ON SECRET ALTERNATE_DB.API.ADF_IDENTITY", sql)
        self.assertIn(
            "REVOKE READ ON SECRET ALTERNATE_DB.API.ADF_IDENTITY FROM ROLE ALTERNATE_DB_OWNER",
            sql,
        )
        self.assertIn("ALLOWED_AUTHENTICATION_SECRETS = NONE", sql)

    def test_inline_egress_plan_uses_native_changeset_and_query_id(self):
        report = {
            "version": 2,
            "metadata": {"query_id": "example-query", "command": "PLAN"},
            "changeset": [],
        }
        with redirect_stdout(io.StringIO()) as log:
            deploy.check_egress_plan([{"result": json.dumps(report)}])
        self.assertIn("example-query", log.getvalue())
        with redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
            deploy.check_egress_plan(
                [{"result": json.dumps({**report, "status": "FAILED"})}]
            )

    def test_preview_reads_only_metadata_and_labels_unresolved_identity(self):
        env = {
            "SNOWFLAKE_ACCOUNT": "MYORG-MYACCOUNT",
            "SNOWFLAKE_WAREHOUSE": "EXISTING_WH",
            "SNOWFLAKE_DATABASE": "APP",
            "SNOWFLAKE_TOKEN": "private-token-sentinel",
        }
        account = [
            {
                "ACCOUNT_NAME": "MYORG-MYACCOUNT",
                "ROLE_NAME": "ACCOUNTADMIN",
                "USER_NAME": "ADMIN",
                "SESSION_WAREHOUSE": "EXISTING_WH",
            }
        ]
        inventory = [[], [{"NAME": "EXISTING_WH"}], [], [], [], []]
        with (
            patch.dict("os.environ", env, clear=True),
            patch.object(
                deploy,
                "execute",
                side_effect=[json.dumps(account), json.dumps(inventory)],
            ) as cli,
            redirect_stdout(io.StringIO()) as log,
        ):
            deploy.preview(deploy.configuration())
        submitted = "\n".join(call.kwargs["sql"] for call in cli.call_args_list)
        self.assertIn("SELECT CURRENT_ORGANIZATION_NAME()", submitted)
        self.assertIn("SHOW GRANTS ON ACCOUNT", submitted)
        self.assertNotIn("EXECUTE IMMEDIATE", submitted)
        self.assertNotIn("GRANT ROLE", submitted)
        self.assertNotIn("CREATE USER IF NOT EXISTS", submitted)
        output = log.getvalue()
        self.assertIn("[PROPOSED CHANGE]", output)
        self.assertIn("GRANT ROLE APP_OWNER TO USER APP_CI", output)
        self.assertIn("<unresolved CI_PRINCIPAL_ID>", output)
        self.assertIn("[READ ONLY]", output)
        self.assertNotIn("private-token-sentinel", output)

    def test_cli_diagnostic_preserves_error_and_redacts_authentication_material(self):
        token = "eyJheader.eyJpayload.signature"
        result = SimpleNamespace(
            returncode=1,
            stdout="",
            stderr=f"Login failed AADSTS70021 {token} Bearer opaque-token",
        )
        with (
            patch.object(deploy.subprocess, "run", return_value=result),
            self.assertRaises(RuntimeError) as error,
        ):
            deploy.execute(["snow", "sql"])
        message = str(error.exception)
        self.assertIn("AADSTS70021", message)
        self.assertNotIn(token, message)
        self.assertNotIn("opaque-token", message)


if __name__ == "__main__":
    unittest.main()
