import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import installation, register, setup
from scripts.ado import GROUP, IDENTITY_NAMES, TARGET_SETTINGS


class InstallationVariableTests(unittest.TestCase):
    def test_pipelines_share_only_the_runtime_group_and_model_lists_every_input(self):
        project = installation.PROJECT
        model = installation.load_settings(project / installation.MODEL)
        self.assertEqual(set(model), TARGET_SETTINGS | IDENTITY_NAMES.keys())
        self.assertEqual(model.keys(), setup.FIELDS.keys())
        self.assertEqual({name: model[name] for name in IDENTITY_NAMES}, IDENTITY_NAMES)
        self.assertTrue(installation.is_placeholder(model["SNOWFLAKE_ACCOUNT"]))
        self.assertTrue(installation.is_placeholder(model["ADF_SUBSCRIPTION_ID"]))
        yaml = installation.yaml_parser()
        binding = project / ".ado" / "variables" / "runtime.yml"
        self.assertEqual(
            yaml.safe_load(binding.read_text()), {"variables": [{"group": GROUP}]}
        )
        self.assertEqual(
            set(installation.read_document(project / installation.MODEL)["bootstrap"]),
            set(setup.COORDINATES),
        )
        for name in ("deploy", "smoke"):
            document = yaml.safe_load((project / ".ado" / f"{name}.yml").read_text())
            self.assertEqual(
                document["variables"], [{"template": "variables/runtime.yml"}]
            )

    def test_wizard_reads_private_yaml_and_register_uses_the_same_values(self):
        settings = dict.fromkeys(setup.FIELDS, "example")
        settings["SNOWFLAKE_WAREHOUSE"] = "ON"
        with (
            tempfile.TemporaryDirectory() as work,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            target = Path(work) / "installation.yml"
            setup.save_settings(target, settings)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(
                installation.yaml_parser().safe_load(target.read_text()),
                {"variables": settings},
            )
            self.assertEqual(setup.load_settings(target), settings)
            args = [
                "register.py",
                "--organization",
                "https://dev.azure.com/example",
                "--project",
                "test",
                "--folder",
                "Demo",
                "--settings",
                str(target),
            ]
            with patch("sys.argv", args), patch.object(register, "register") as enroll:
                register.main()
            self.assertEqual(enroll.call_args.args[2], settings)

    def test_wizard_asks_for_placeholders_and_registration_rejects_them_before_access(
        self,
    ):
        model = installation.load_settings(installation.PROJECT / installation.MODEL)
        source = dict.fromkeys(setup.FIELDS, "demo")
        source["SNOWFLAKE_ACCOUNT"] = "ORG-ACCOUNT"
        source["ADF_SUBSCRIPTION_ID"] = "00000000-0000-0000-0000-000000000001"
        by_label = {label: key for key, label in setup.FIELDS.items()}

        def answer(label, default):
            key = by_label[label]
            self.assertEqual(
                default, "" if installation.is_placeholder(model[key]) else model[key]
            )
            return default or source[key]

        with patch.object(setup, "ask", side_effect=answer):
            chosen = setup.collect_settings(model)
        self.assertEqual(chosen["SNOWFLAKE_DATABASE"], model["SNOWFLAKE_DATABASE"])
        self.assertEqual(
            chosen["ADF_CI_IDENTITY_NAME"], IDENTITY_NAMES["ADF_CI_IDENTITY_NAME"]
        )
        self.assertFalse(
            any(installation.is_placeholder(item) for item in chosen.values())
        )
        ado = Mock()
        with self.assertRaisesRegex(ValueError, "placeholders"):
            register.register(ado, "repo", model, "Demo")
        ado.request.assert_not_called()

    def test_default_is_private_and_an_existing_flat_json_file_needs_no_yaml(self):
        with (
            tempfile.TemporaryDirectory() as work,
            patch.object(Path, "home", return_value=Path(work)),
        ):
            preferred = Path(work) / ".config" / "snow-adf" / "installation.yml"
            self.assertEqual(installation.default_path(), preferred)
            preferred.parent.mkdir(parents=True)
            legacy = preferred.with_name("settings.json")
            data = dict.fromkeys(TARGET_SETTINGS, "old")
            legacy.write_text(json.dumps(data))
            self.assertEqual(installation.default_path(), legacy)
            args = [
                "register.py",
                "--organization",
                "https://dev.azure.com/example",
                "--project",
                "test",
                "--folder",
                "Demo",
                "--settings",
                str(legacy),
            ]
            with (
                patch("sys.argv", args),
                patch.object(installation, "yaml_parser", side_effect=AssertionError),
                patch.object(register, "register") as enroll,
            ):
                register.main()
            self.assertEqual(enroll.call_args.args[2], data)
            preferred.touch()
            self.assertEqual(installation.default_path(), preferred)

    def test_git_ignores_nested_private_names_and_wizard_preserves_tracked_files(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve() / "repo"
            root.mkdir()
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            shutil.copyfile(installation.PROJECT / ".gitignore", root / ".gitignore")
            for name in (
                "settings.json",
                "cfg/legacy/settings.local.json",
                "nested/installation.yml",
                "nested/installation.local.yaml",
                ".ado/variables/installation.local.yml",
                ".ado/variables/team.yml",
            ):
                result = subprocess.run(
                    ["git", "-C", str(root), "check-ignore", "--quiet", "--", name],
                    check=False,
                )
                self.assertEqual(result.returncode, 0, name)
            example = root / installation.MODEL
            example.parent.mkdir(parents=True)
            example.write_text("model")
            tracked = root / "settings.json"
            tracked.write_text("existing versioned file")
            subprocess.run(
                ["git", "-C", str(root), "add", "--", str(installation.MODEL)],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(root), "add", "--force", "--", "settings.json"],
                check=True,
            )
            alias = Path(work) / "outside.yml"
            alias.symlink_to(example)
            with patch.object(installation, "PROJECT", root):
                for path in (example, tracked, alias, root / "other.yml"):
                    with (
                        self.subTest(path=path),
                        self.assertRaisesRegex(ValueError, "Git-ignored"),
                    ):
                        setup.save_settings(
                            path, {"SNOWFLAKE_ACCOUNT": "private-value"}
                        )
                installation.require_private_path(root / installation.LOCAL_COPY)
            self.assertEqual(example.read_text(), "model")
            self.assertEqual(tracked.read_text(), "existing versioned file")
            self.assertTrue(alias.is_symlink())

    def test_yaml_rejects_non_string_values_and_unrelated_sections(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "defaults.yaml"
            for content in (
                "variables:\n  SNOWFLAKE_ACCOUNT: false\n",
                "variables: {}\nsteps: []\n",
                "variables:\n  RUNTIME_CLIENT_ID: derived\n",
                "variables: [",
            ):
                path.write_text(content)
                with self.subTest(content=content), self.assertRaises(ValueError):
                    installation.load_settings(path)
