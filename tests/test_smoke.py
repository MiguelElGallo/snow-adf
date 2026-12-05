import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import smoke

RUN_ID = "c5025264-658e-4e42-9ba9-ea0f366a4ed8"
SCOPE = ("fdcec9c6-1669-4278-9d6f-5218e3702bc1", "rg-example", "adf-example")
PIPELINE = "Incoming files"


def status(state: str) -> dict:
    return {
        "runId": RUN_ID,
        "pipelineName": PIPELINE,
        "status": state,
        "runStart": "2026-01-15T09:10:02Z",
        "runEnd": None,
    }


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.cursor = Mock()
        self.stderr = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(smoke.time, "sleep"))

    def test_binds_payload_once_and_polls_through_transient_status_errors(self):
        payload = (
            '{"files":["O\'Brien.csv","two files.json"],"options":{"overwrite":false}}'
        )
        failure = status("Failed") | {"parameters": {"private": "do not echo"}}
        self.cursor.execute.side_effect = [
            None,
            smoke.DatabaseError("ADF_STATUS HTTP 429"),
            None,
            None,
        ]
        self.cursor.fetchone.side_effect = [
            (json.dumps({"runId": RUN_ID}),),
            (status("Queued"),),
            (json.dumps(failure),),
        ]
        result = smoke.run_smoke(self.cursor, SCOPE, PIPELINE, payload, "Failed")
        statements = self.cursor.execute.call_args_list
        self.assertEqual(len(statements), 4)
        self.assertEqual(statements[0].args[1], (*SCOPE, PIPELINE, payload))
        self.assertNotIn(payload, statements[0].args[0])
        for statement in statements[1:]:
            self.assertIn("GET_PIPELINE_RUN", statement.args[0])
            self.assertEqual(statement.args[1], (*SCOPE, RUN_ID))
        self.assertEqual(result, status("Failed"))
        self.assertNotIn("O'Brien", self.stderr.getvalue())

    def test_ambiguous_start_never_resubmits_or_leaks_inputs(self):
        self.cursor.execute.side_effect = TimeoutError("sensitive-example.csv")
        with self.assertRaisesRegex(
            smoke.SmokeError, "Check Data Factory Monitor"
        ) as caught:
            smoke.run_smoke(self.cursor, SCOPE, PIPELINE, "{}", "Succeeded")
        self.assertEqual(self.cursor.execute.call_count, 1)
        self.assertNotIn("sensitive-example", str(caught.exception))

    def test_mismatched_target_fails_before_reporting_an_outcome(self):
        self.cursor.fetchone.side_effect = [
            ({"runId": RUN_ID},),
            (status("Succeeded") | {"pipelineName": "Another pipeline"},),
        ]
        with self.assertRaisesRegex(smoke.SmokeError, "requested pipeline"):
            smoke.run_smoke(self.cursor, SCOPE, PIPELINE, "{}", "Succeeded")
        self.assertEqual(self.cursor.execute.call_count, 2)

    def test_cancelled_is_terminal_and_cannot_pass_as_succeeded(self):
        self.cursor.fetchone.side_effect = [
            ({"runId": RUN_ID},),
            (status("Cancelled"),),
        ]
        with self.assertRaisesRegex(
            smoke.SmokeError, "ended Cancelled. Expected Succeeded"
        ):
            smoke.run_smoke(self.cursor, SCOPE, PIPELINE, "{}", "Succeeded")

    def test_deadline_stops_polling_and_retains_the_accepted_run_id(self):
        self.cursor.fetchone.side_effect = [
            ({"runId": RUN_ID},),
            (status("InProgress"),),
        ]
        with (
            patch.object(smoke.time, "monotonic", side_effect=[0, 598, 599, 600]),
            self.assertRaisesRegex(smoke.SmokeError, f"{RUN_ID}.*InProgress"),
        ):
            smoke.run_smoke(self.cursor, SCOPE, PIPELINE, "{}", "Succeeded")
        self.assertEqual(self.cursor.execute.call_args.kwargs["timeout"], 2)
        self.assertEqual(self.cursor.execute.call_count, 2)

    def test_rejects_malformed_nonobject_and_duplicate_json_before_connecting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inputs.json"
            for value in ('["a"]', "null", '{"x":NaN}', '{"x":1,"x":2}', "{"):
                with self.subTest(value=value):
                    path.write_text(value)
                    with self.assertRaises(smoke.SmokeError):
                        smoke.read_payload(path)
            original = (
                '{"files": ["one.csv"], "values": {"rate": 1.234567890123456789}}'
            )
            path.write_text(original)
            self.assertEqual(smoke.read_payload(path), original)
