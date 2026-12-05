import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scripts import wif

CONNECTION = "a262c063-67b1-42ba-a42a-74200a6a112b"
URL = "https://vstoken.dev.azure.com/organization/_apis/distributedtask/jobs/job/oidctoken"


class ReleaseIdentityTests(unittest.TestCase):
    def test_existing_run_is_passed_without_creating_a_payload_file(self):
        with tempfile.TemporaryDirectory() as work:
            values = {
                "SMOKE_PIPELINE_JSON": json.dumps("pipeline"),
                "SMOKE_EXPECTED_STATUS": "Failed",
                "SMOKE_PARAMETERS_JSON": "none",
                "SMOKE_RUN_ID": CONNECTION,
            }
            result = wif.command("smoke", Path(work), values)
            self.assertEqual(result[-2:], ["--run-id", CONNECTION])
            self.assertNotIn("--parameters-file", result)
            self.assertEqual(list(Path(work).iterdir()), [])

    def test_ambiguous_missing_or_malformed_sources_fail_before_launch(self):
        for run, payload in [
            (CONNECTION, "{}"),
            ("none", "none"),
            ("", ""),
            ("bad-run", "none"),
        ]:
            with (
                self.subTest(run=run, payload=payload),
                tempfile.TemporaryDirectory() as work,
            ):
                values = {
                    "SMOKE_PIPELINE_JSON": json.dumps("pipeline"),
                    "SMOKE_EXPECTED_STATUS": "Succeeded",
                    "SMOKE_PARAMETERS_JSON": payload,
                    "SMOKE_RUN_ID": run,
                }
                with self.assertRaises(ValueError):
                    wif.command("smoke", Path(work), values)
                self.assertEqual(list(Path(work).iterdir()), [])

    def test_request_is_bound_to_the_actual_service_connection(self):
        bound = wif.oidc_url(URL + "?api-version=7.1-preview.1", CONNECTION)
        self.assertEqual(
            parse_qs(urlsplit(bound).query)["serviceConnectionId"], [CONNECTION]
        )
        for invalid in (
            "http://dev.azure.com/oidctoken",
            "https://example.com/oidctoken",
            URL + "/wrong",
        ):
            with self.subTest(url=invalid), self.assertRaises(ValueError):
                wif.oidc_url(invalid, CONNECTION)

    def test_opt_in_payload_stays_in_a_private_file(self):
        with tempfile.TemporaryDirectory() as work:
            data = '{"files":["O\'Brien.csv","$(FILE).csv"]}'
            environment = {
                "SMOKE_PIPELINE_JSON": json.dumps("Import files"),
                "SMOKE_EXPECTED_STATUS": "Failed",
                "SMOKE_PARAMETERS_JSON": data,
            }
            arguments = wif.command("smoke", Path(work), environment)
            path = Path(arguments[arguments.index("--parameters-file") + 1])
            self.assertEqual(path.read_text(), data)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(data, arguments)
            self.assertEqual(environment, {})

    def test_refresh_replaces_the_token_and_cleans_up_after_the_child(self):
        with tempfile.TemporaryDirectory() as work:
            environment = {
                "AGENT_TEMPDIRECTORY": work,
                "idToken": "first.fake.assertion",
                "SYSTEM_ACCESSTOKEN": "job-token",
                "SYSTEM_OIDCREQUESTURI": URL,
                "AZURESUBSCRIPTION_SERVICE_CONNECTION_ID": CONNECTION,
                "servicePrincipalId": CONNECTION,
                "tenantId": CONNECTION,
            }
            with (
                patch.dict(os.environ, environment, clear=True),
                patch.object(
                    wif, "fresh_assertion", return_value="second.fake.assertion"
                ),
                patch.object(wif.subprocess, "Popen") as start,
            ):
                child = start.return_value.__enter__.return_value
                observed = []

                def wait(timeout):
                    child_env = start.call_args.kwargs["env"]
                    self.assertNotIn("SYSTEM_ACCESSTOKEN", child_env)
                    self.assertNotIn("idToken", child_env)
                    token = Path(child_env["AZURE_FEDERATED_TOKEN_FILE"])
                    self.assertEqual(token.stat().st_mode & 0o777, 0o600)
                    observed.append(token.read_text())
                    if len(observed) == 1:
                        raise subprocess.TimeoutExpired("test child", timeout)
                    return 0

                child.wait.side_effect = wait
                self.assertEqual(wif.run("verify"), 0)
                self.assertEqual(
                    observed, ["first.fake.assertion", "second.fake.assertion"]
                )
                self.assertEqual(list(Path(work).iterdir()), [])
