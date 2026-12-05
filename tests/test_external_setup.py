import contextlib
import io
import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from scripts import azure_admin, handoffs, installation, setup


class ExternalSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "installation.yml"
        self.directory = self.root / "snow-adf-handoffs"
        self.values = {
            **setup.IDENTITY_NAMES,
            "SNOWFLAKE_ACCOUNT": "ORG-ACCOUNT",
            "SNOWFLAKE_DATABASE": "TEST",
            "SNOWFLAKE_WAREHOUSE": "WH",
            "ADF_SUBSCRIPTION_ID": "00000000-0000-0000-0000-000000000001",
            "ADF_FACTORY_NAME": "adf-example",
            "ADF_RESOURCE_GROUP": "rg-example",
        }
        self.coords = {
            "tenant": "00000000-0000-0000-0000-000000000002",
            "organization": "https://dev.azure.com/example",
            "project": "Example",
            "repository": "snow-adf",
            "folder": r"\Example Team\Snow ADF",
            "commit": "a" * 40,
        }
        self.target = {"variables": self.values, "bootstrap": self.coords}
        self.entra = {
            "tenantId": self.coords["tenant"],
            "principalId": "id",
            "appId": "app",
            "enabled": True,
        }

    def call(self, *args):
        with (
            patch.object(
                sys, "argv", ["setup.py", *args, "--settings", str(self.path)]
            ),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            setup.main()
        return out.getvalue()

    def test_overview_needs_no_credentials_and_creates_nothing(self):
        self.assertIn("Start and monitor Azure Data Factory", self.call())
        self.assertFalse(self.path.exists())

    def test_configuration_is_offline_and_declining_creates_nothing(self):
        answers = [self.values[k] for k in setup.FIELDS] + [
            self.coords[k] for k in setup.COORDINATES
        ]
        with (
            patch.object(setup, "ask", side_effect=answers),
            patch.object(setup, "confirm", return_value=False),
        ):
            self.call("configure")
        self.assertFalse(self.path.exists())
        with (
            patch.object(setup, "ask", side_effect=answers),
            patch.object(setup, "confirm", return_value=True),
        ):
            self.call("configure")
        self.assertEqual(installation.read_document(self.path), self.target)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_private_main_commit_and_organization_must_be_explicit(self):
        for changed in (
            {"commit": "main"},
            {"folder": "/../foreign"},
            {"organization": "https://example.com/other"},
            {"project": "<project>"},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                setup.validate_coordinates(self.coords | changed)

    def test_plan_never_publishes_metadata_and_missing_verify_fails(self):
        installation.save_settings(self.path, self.values, self.coords)
        with patch.object(azure_admin, "run", return_value=self.entra) as worker:
            self.call("entra")
            self.assertEqual(worker.call_args.kwargs["mode"], "plan")
        self.assertFalse(self.directory.exists())
        with (
            patch.object(azure_admin, "run", return_value=None),
            self.assertRaisesRegex(ValueError, "incomplete"),
        ):
            self.call("entra", "--mode", "verify")

    def test_receiving_stage_requires_the_matching_source_revision_and_kind(self):
        handoffs.save(
            self.directory, "entra", self.target, self.entra | {"unneeded": "private"}
        )
        p = self.directory / "entra.json"
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("unneeded", p.read_text())
        self.assertEqual(
            handoffs.read(self.directory, "entra", self.target), self.entra
        )
        other = self.target | {"bootstrap": self.coords | {"commit": "b" * 40}}
        with self.assertRaisesRegex(ValueError, "revision"):
            handoffs.read(self.directory, "entra", other)
        data = json.loads(p.read_text())
        data["stage"] = "resources"
        p.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "operation"):
            handoffs.read(self.directory, "entra", self.target)

    def test_receipt_must_be_regular_and_complete(self):
        self.directory.mkdir()
        (self.directory / "entra.json").symlink_to(self.path)
        with self.assertRaisesRegex(ValueError, "regular"):
            handoffs.save(self.directory, "entra", self.target, self.entra)
        self.assertFalse(self.path.exists())
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            handoffs.payload("entra", {"tenantId": "elsewhere"})

    def test_sibling_settings_and_source_revisions_have_independent_directories(self):
        other = self.target | {"bootstrap": self.coords | {"commit": "b" * 40}}
        second_factory = self.target | {
            "variables": self.values | {"ADF_FACTORY_NAME": "another-adf"}
        }
        paths = {
            handoffs.directory_for(self.root, target)
            for target in (self.target, other, second_factory)
        }
        self.assertEqual(len(paths), 3)
        handoffs.save(self.directory, "entra", self.target, self.entra)
        original = (self.directory / "entra.json").read_bytes()
        installation.save_settings(self.path, self.values, other["bootstrap"])
        with (
            patch.object(azure_admin, "run") as worker,
            self.assertRaisesRegex(ValueError, "separate --handoffs"),
        ):
            self.call("entra", "--mode", "apply", "--handoffs", str(self.directory))
        worker.assert_not_called()
        self.assertEqual((self.directory / "entra.json").read_bytes(), original)

    def test_concurrent_first_writers_preserve_one_installation(self):
        other = self.target | {"bootstrap": self.coords | {"commit": "b" * 40}}

        def claim(target):
            try:
                handoffs.save(self.directory, "entra", target, self.entra)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, [self.target, other]))
        self.assertEqual(sorted(results), [False, True])
        winner = self.target if results[0] else other
        self.assertEqual(handoffs.read(self.directory, "entra", winner), self.entra)

    def test_foreign_claim_between_inspection_and_publication_blocks_cloud_apply(self):
        other = self.target | {"bootstrap": self.coords | {"commit": "b" * 40}}
        installation.save_settings(self.path, self.values, self.coords)
        self.directory.mkdir()
        marker = self.directory / ".installation"
        original = handoffs.record_path

        def claim_during_scan(directory, stage):
            if not marker.exists():
                marker.write_text(handoffs.target_digest(other) + "\n")
            return original(directory, stage)

        with (
            patch.object(handoffs, "record_path", side_effect=claim_during_scan),
            patch.object(azure_admin, "run") as worker,
            self.assertRaisesRegex(ValueError, "Another installation claimed"),
        ):
            self.call("resources", "--mode", "apply", "--handoffs", str(self.directory))
        worker.assert_not_called()
        self.assertEqual(marker.read_text().strip(), handoffs.target_digest(other))

    def test_federation_cannot_start_from_an_empty_directory(self):
        installation.save_settings(self.path, self.values, self.coords)
        with (
            patch.object(azure_admin, "run") as worker,
            self.assertRaisesRegex(ValueError, "Missing"),
        ):
            self.call("bind-runtime", "--mode", "apply")
        worker.assert_not_called()
