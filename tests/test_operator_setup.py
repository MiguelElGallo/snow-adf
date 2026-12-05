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
    def test_agent_help_lists_both_platforms_and_an_online_mac_is_ready(self):
        ado = Mock(base="https://dev.azure.com/example/project")
        pool = {"value": [{"id": 9, "name": setup.BOOTSTRAP_POOL}]}
        mac = {"name": "admin-mac", "enabled": True, "status": "online"}
        ado.request.side_effect = [pool, {"value": []}, pool, {"value": [mac]}]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(setup.readiness(ado))
            self.assertTrue(setup.readiness(ado))
        for expected in ("osx-agent", "linux-agent", "ACCOUNTADMIN", "admin-mac"):
            self.assertIn(expected, output.getvalue())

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
                "--folder",
                r"\Snow ADF",
                "--settings",
                str(path),
            ]
            settings = dict.fromkeys(setup.FIELDS, "example")
            with (
                patch.object(setup.sys, "argv", args),
                patch.object(
                    setup, "select_folder", return_value=(r"\Snow ADF", False)
                ),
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
        client = setup.DevOps("https://dev.azure.com/org", "project")
        source = (12, "0" * 40)
        with (
            patch.object(setup, "confirm", side_effect=[False, True]),
            patch.object(setup, "bound_source", return_value=source),
            patch.object(setup, "wait_for_agent", return_value=True),
            contextlib.redirect_stdout(io.StringIO()),
            patch.object(
                setup, "queue_and_wait", side_effect=RuntimeError("failed preview")
            ) as queue,
            self.assertRaisesRegex(RuntimeError, "failed preview"),
        ):
            setup.enroll_and_queue(
                client, "repo", r"\Snow ADF", False, {}, Path("example.json")
            )
        queue.assert_called_once_with(client, *source, "preview")

    def test_folder_prompt_displays_exact_gui_path_source_mapping_and_count(self):
        state = Mock(
            exists=True, children=[], definitions=[], managed=False, empty=True
        )
        client = Mock()
        with (
            patch.object(setup, "ask", return_value="Data Platform/Snow ADF") as ask,
            patch.object(setup, "inspect_folder", return_value=state) as inspect,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            folder, managed = setup.select_folder(client, "repo", None)
        self.assertEqual(folder, r"\Data Platform\Snow ADF")
        self.assertFalse(managed)
        ask.assert_called_once_with("Azure Pipelines GUI folder", r"\Snow ADF")
        inspect.assert_called_once_with(client, folder, "repo")
        transcript = output.getvalue()
        self.assertIn("exists and is empty", transcript)
        self.assertIn("would create 3 definitions", transcript)
        self.assertLess(
            transcript.index("exists and is empty"),
            transcript.index("/.ado/bootstrap.yml"),
        )

    def test_missing_folder_defers_definition_count_until_enrollment_checks_empty(self):
        state = Mock(
            exists=False, children=[], definitions=[], managed=False, empty=False
        )
        with (
            patch.object(setup, "inspect_folder", return_value=state),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            _, managed = setup.select_folder(Mock(), "repo", r"\Example")
        self.assertFalse(managed)
        self.assertIn("creates the folder and verifies it is empty", output.getvalue())
        self.assertNotIn("/.ado/bootstrap.yml", output.getvalue())
        self.assertNotIn("create 3", output.getvalue())

    def test_occupied_folder_stops_before_prompting_for_identity_or_registering(self):
        path = r"\Data Platform\Snow ADF"
        state = Mock(
            exists=True,
            children=[path + r"\Reports"],
            definitions=[{"name": "unrelated", "id": 9}],
            managed=False,
            empty=False,
        )
        with (
            patch.object(
                setup.sys,
                "argv",
                [
                    "setup.py",
                    "--organization",
                    "https://dev.azure.com/org",
                    "--project",
                    "test",
                    "--folder",
                    path,
                ],
            ),
            patch.object(setup, "inspect_folder", return_value=state),
            patch.object(setup, "collect_settings") as collect,
            patch.object(setup.subprocess, "run") as process,
            contextlib.redirect_stdout(io.StringIO()) as output,
            self.assertRaisesRegex(ValueError, "is occupied"),
        ):
            setup.main()
        collect.assert_not_called()
        process.assert_not_called()
        self.assertIn("Existing pipeline: unrelated", output.getvalue())
        self.assertIn("Existing subfolder", output.getvalue())
        self.assertNotIn("/.ado/bootstrap.yml", output.getvalue())

    def test_managed_definitions_only_requires_explicit_verify_mode_and_no_settings(
        self,
    ):
        path = r"\Data Platform\Snow ADF"
        state = Mock(
            exists=True,
            children=[],
            definitions=[{}, {}, {}],
            managed=True,
            empty=False,
        )
        with (
            patch.object(
                setup.sys,
                "argv",
                [
                    "setup.py",
                    "--organization",
                    "https://dev.azure.com/org",
                    "--project",
                    "test",
                    "--folder",
                    path,
                    "--definitions-only",
                ],
            ),
            patch.object(setup, "inspect_folder", return_value=state),
            patch.object(setup, "collect_settings") as collect,
            patch.object(setup.subprocess, "run") as process,
            patch.object(setup, "confirm", return_value=True),
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(io.StringIO()) as trace,
        ):
            setup.main()
        collect.assert_not_called()
        args = process.call_args.args[0]
        self.assertIn("--verify-existing", args)
        self.assertIn("--definitions-only", args)
        self.assertNotIn("--settings", args)
        self.assertEqual(args[args.index("--folder") + 1], path)
        self.assertIn("create zero", output.getvalue())
        self.assertIn("[READ ONLY]", trace.getvalue())

    def test_queue_rejects_an_identically_named_definition_from_another_folder(self):
        client = Mock()
        folder = r"\Data Platform\Snow ADF"
        client.definition.return_value = {
            "id": 3,
            "path": r"\Another",
            "repository": {"name": "repo", "id": "abc"},
            "process": {"yamlFilename": "/.ado/bootstrap.yml"},
        }
        with self.assertRaisesRegex(ValueError, "different source"):
            setup.bound_source(client, "repo", folder, {})
        client.definition.assert_called_once_with("snow-adf-bootstrap", folder=folder)
        client.group.assert_not_called()
