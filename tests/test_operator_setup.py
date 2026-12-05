import contextlib
import io
import json
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import operator_log, setup


class OperatorSetupTests(unittest.TestCase):
    def test_exact_arguments_remain_copyable_and_graph_filter_is_readable(self):
        args = ["az", "ad", "sp", "list", "--filter", "displayName eq 'Data Ops'"]
        display = operator_log.format_command(args)
        self.assertIn("\"displayName eq 'Data Ops'\"", display)
        extras = [
            "dollar $name",
            "O'Brien",
            "single' $value",
            "blank space",
            "tick `x`",
            "both \" and '",
        ]
        self.assertEqual(
            shlex.split(operator_log.format_command(args + extras)), args + extras
        )
        capture = io.StringIO()
        with contextlib.redirect_stderr(capture):
            operator_log.announce(args, "Read display names.")
            operator_log.announce(["az", "example"], "Apply named change.", write=True)
        self.assertIn("[READ ONLY] Read display names.", capture.getvalue())
        self.assertIn("[CHANGE] Apply named change.", capture.getvalue())
        self.assertIn("$ " + display, capture.getvalue())

    def test_bearer_header_is_refused_before_any_output(self):
        output = io.StringIO()
        with (
            contextlib.redirect_stderr(output),
            self.assertRaisesRegex(ValueError, "authorization header"),
        ):
            operator_log.announce(
                ["az", "rest", "--headers", "Authorization: Bearer private-test"],
                "Example",
            )
        self.assertEqual(output.getvalue(), "")

    def test_cross_tenant_fails_before_any_directory_queries(self):
        subscription = "b561ecad-59e6-433c-a2b0-540d8073d07a"
        with (
            patch.object(
                setup,
                "az",
                side_effect=[
                    {"id": subscription, "tenant": "expected", "state": "Enabled"},
                    "other",
                ],
            ) as az,
            self.assertRaisesRegex(ValueError, "target subscription"),
        ):
            setup.preview_directory({"ADF_SUBSCRIPTION_ID": subscription})
        self.assertEqual(az.call_count, 2)

    def test_declining_save_leaves_the_settings_and_remote_platforms_untouched(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "nested" / "settings.json"
            args = [
                "setup.py",
                "--organization",
                "https://dev.azure.com/example",
                "--project",
                "test",
                "--settings",
                str(path),
            ]
            settings = dict.fromkeys(setup.FIELDS, "example")
            with (
                patch.object(setup.sys, "argv", args),
                patch.object(setup, "collect_settings", return_value=settings),
                patch.object(setup, "preview_directory"),
                patch.object(setup.subprocess, "run") as process,
                patch.object(setup, "confirm", return_value=False),
                patch.object(setup, "enroll_and_queue") as remote,
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                setup.main()
            remote.assert_not_called()
            self.assertEqual(process.call_args.args[0][-1], "preview")
            self.assertFalse(path.parent.exists())

    def test_settings_are_saved_privately_and_foreign_files_are_preserved(self):
        with (
            tempfile.TemporaryDirectory() as work,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            target = Path(work) / "settings.json"
            values = dict.fromkeys(setup.FIELDS, "example")
            setup.save_settings(target, values)
            self.assertEqual(setup.load_settings(target), values)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            target.write_text(json.dumps({"other-project": True}))
            with self.assertRaisesRegex(ValueError, "separate --settings"):
                setup.load_settings(target)
            self.assertEqual(json.loads(target.read_text()), {"other-project": True})

    def test_queue_binds_preview_to_one_commit_and_reads_final_result(self):
        client = Mock()
        client.base = "https://dev.azure.com/org/proj"
        sha = "0" * 40
        client.request.side_effect = [
            {"id": 41},
            {
                "state": "completed",
                "result": "succeeded",
                "resources": {"repositories": {"self": {"version": sha}}},
            },
        ]
        with contextlib.redirect_stdout(io.StringIO()):
            setup.queue_and_wait(client, 2, sha, "preview")
        queue = client.request.call_args_list[0].args
        self.assertEqual(queue[1], "POST")
        self.assertEqual(queue[2]["templateParameters"], {"phase": "preview"})
        self.assertEqual(
            queue[2]["resources"]["repositories"]["self"],
            {"refName": "refs/heads/main", "version": sha},
        )
        self.assertEqual(
            client.request.call_args_list[-1].args[0], "pipelines/2/runs/41"
        )

    def test_failed_or_unpinned_preview_prevents_mutating_phase(self):
        client = Mock()
        source = (12, "0" * 40)
        with (
            patch.object(setup, "confirm", side_effect=[False, True]),
            patch.object(setup, "bound_source", return_value=source),
            patch.object(setup, "wait_for_agent", return_value=True),
            patch.object(
                setup, "queue_and_wait", side_effect=RuntimeError("failed preview")
            ) as queue,
            self.assertRaisesRegex(RuntimeError, "failed preview"),
        ):
            setup.enroll_and_queue(client, "repo", {}, Path("example.json"))
        queue.assert_called_once_with(client, *source, "preview")
