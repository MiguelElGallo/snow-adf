"""Exercise the two-definition installer against a stateful private DevOps API stand-in."""

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from scripts import devops_admin as admin
from scripts.ado import BOOTSTRAP_POOL, BRANCH_TASK, ENDPOINT, DevOps
from tests.test_pipeline_folders import FOLDER, REPO, FolderApi, definition

SHA = "a" * 40
PROJECT = {"id": "project-id", "name": "private", "visibility": "private"}
EID = "00000000-0000-0000-0000-000000000022"
SETTINGS = {
    "ADF_SUBSCRIPTION_ID": "sub",
    "ADF_RESOURCE_GROUP": "rg",
    "ADF_FACTORY_NAME": "factory",
    "SNOWFLAKE_ACCOUNT": "org-account",
    "SNOWFLAKE_DATABASE": "DATABASE",
    "SNOWFLAKE_WAREHOUSE": "WAREHOUSE",
    "ADF_CI_IDENTITY_NAME": "ci",
    "ADF_RUNTIME_IDENTITY_NAME": "runtime",
}
AZURE = {
    "tenantId": "tenant",
    "subscriptionId": "sub",
    "subscriptionName": "Example",
    "factoryId": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.DataFactory/factories/factory",
    "ciResourceId": "/ci",
    "runtimeResourceId": "/runtime",
    "ciClientId": "ci-client",
    "ciPrincipalId": "ci-principal",
    "runtimeClientId": "runtime-client",
}
SNOW = {
    "account": "org-account",
    "database": "DATABASE",
    "tenantId": "tenant",
    "ciPrincipalId": "ci-principal",
    "issuer": "https://example.test/issuer",
    "subject": "snowflake-workload",
    "foundationReady": True,
    "identityReady": True,
    "egressReady": True,
}


class ProjectApi(FolderApi):
    def __init__(self):
        super().__init__()
        self.base = self.org + "/" + self.project
        self.endpoint: dict = {}
        self.group_data: dict = {}
        self.check: dict = {}
        self.permissions = {}
        self.main = SHA
        self.jobs = []
        self.agents = []
        self.publisher_run = None
        self.timeline = []
        self.during_consent: Callable[[str], None] = lambda _route: None

    def list_items(self, route, **kwargs):
        if route.startswith("build/builds?"):
            return copy.deepcopy(self.jobs)
        return super().list_items(route, **kwargs)

    def request(self, route, method="GET", data=None, **kwargs):
        if data is None:
            data = {}
        if method != "GET":
            self.during_consent(route)
            if kwargs.get("before_send"):
                kwargs["before_send"]()
        if method != "GET" and not (
            route.startswith("build/folders?") or route == "pipelines"
        ):
            self.writes.append((method, route, copy.deepcopy(data)))
        if route == "projects/private":
            return dict(PROJECT)
        if route == "git/repositories/snow-adf":
            return {**REPO, "project": PROJECT}
        if "/refs?" in route:
            return {"value": [{"name": "refs/heads/main", "objectId": self.main}]}
        if "/items?" in route:
            path = parse_qs(urlsplit(route).query)["path"][0]
            return {
                "gitObjectType": "blob",
                "path": path,
                "content": "jobs:\n  - pool: {name: docs-pool}\n    steps:\n      - bash: python3 scripts/publish_docs.py\n        displayName: Publish and verify the site\n",
            }
        if route.startswith("distributedtask/variablegroups?"):
            return {
                "value": [copy.deepcopy(self.group_data)] if self.group_data else []
            }
        if route.startswith("distributedtask/variablegroups") and method in {
            "POST",
            "PUT",
        }:
            self.group_data = {**copy.deepcopy(data), "id": 3}
            return copy.deepcopy(self.group_data)
        if route.startswith("serviceendpoint/endpoints?"):
            return {"value": [{"id": EID}] if self.endpoint else []}
        if route == "serviceendpoint/endpoints" and method == "POST":
            self.endpoint = copy.deepcopy(data)
            self.endpoint["id"] = EID
            self.endpoint["authorization"]["parameters"].update(
                workloadIdentityFederationIssuer="https://example.test/devops",
                workloadIdentityFederationSubject="ci-workload",
            )
            return {"id": EID}
        if route == "serviceendpoint/endpoints/" + EID:
            return copy.deepcopy(self.endpoint)
        if route.startswith("pipelines/pipelinepermissions/"):
            grants = self.permissions.setdefault(route, set())
            if method == "PATCH":
                for r in data["pipelines"]:
                    if r["authorized"]:
                        grants.add(r["id"])
                    else:
                        grants.discard(r["id"])
            return {
                "allPipelines": {"authorized": False},
                "pipelines": [{"id": i, "authorized": True} for i in sorted(grants)],
            }
        if route.startswith("pipelines/checks/configurations"):
            if method == "POST":
                self.check = {
                    **copy.deepcopy(data),
                    "id": 8,
                    "isDisabled": False,
                    "modifiedOn": "2020-01-01T10:00:00Z",
                }
                return self.check
            if "/8?" in route:
                return copy.deepcopy(self.check)
            return {"value": [copy.deepcopy(self.check)] if self.check else []}
        if route.startswith("distributedtask/queues?"):
            return {
                "value": [
                    {
                        "id": 7,
                        "name": BOOTSTRAP_POOL,
                        "pool": {"id": 77, "name": BOOTSTRAP_POOL, "isHosted": False},
                    }
                ]
            }
        if route.startswith("distributedtask/pools/77/agents?"):
            return {"value": self.agents}
        if route == "build/builds/200":
            return self.publisher_run
        if route == "build/builds/200/timeline":
            return {"records": self.timeline}
        if route.startswith("pipelines/") and "/runs/" in route:
            return {"templateParameters": {"phase": "publish-docs"}}
        if route.startswith("build/definitions/") and method == "PUT":
            number = int(route.split("/")[-1])
            self.records[number] = {
                **copy.deepcopy(data),
                "revision": data["revision"] + 1,
            }
            return copy.deepcopy(self.records[number])
        result = super().request(route, method, data, **kwargs)
        if route == "pipelines" and method == "POST":
            self.records[result["id"]].update(queueStatus="enabled", revision=1)
        return copy.deepcopy(result)


class DevOpsTests(unittest.TestCase):
    def setUp(self):
        self.api = ProjectApi()
        self.enterContext(patch.object(admin, "DevOps", return_value=self.api))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def use(self, action, mode="apply", **options):
        return admin.run(
            action,
            mode=mode,
            settings=SETTINGS,
            organization=self.api.org,
            project="private",
            repository="snow-adf",
            folder=FOLDER,
            commit=SHA,
            azure=AZURE,
            confirm=lambda _: True,
            **options,
        )

    def prepare(self):
        return self.use("prepare")

    def finalize(self, prepared=None, **overrides):
        prepared = prepared or self.prepare()
        ci = {
            "identityResourceId": "/ci",
            "issuer": prepared["issuer"],
            "subject": prepared["subject"],
            "audience": admin.AUDIENCE,
        }
        runtime = {
            "identityResourceId": "/runtime",
            "issuer": SNOW["issuer"],
            "subject": SNOW["subject"],
            "audience": admin.AUDIENCE,
        }
        return self.use(
            "finalize",
            **{
                "devops": prepared,
                "ci": ci,
                "runtime": runtime,
                "snowflake": SNOW,
                **overrides,
            },
        )

    def legacy(self):
        active = self.finalize()
        old = definition(admin.LEGACY, 70)
        old["process"]["yamlFilename"] = "/.ado/bootstrap.yml"
        old.update(queueStatus="enabled", revision=5)
        self.api.records[70] = old
        self.api.permissions["pipelines/pipelinepermissions/variablegroup/3"].add(70)
        self.api.permissions["pipelines/pipelinepermissions/queue/7"] = {70, 99}
        pub = definition("publish", 90, r"\Maintainers")
        pub.update(queueStatus="enabled", revision=1)
        pub["process"]["yamlFilename"] = "/.ado/publish-docs.yml"
        self.api.records[90] = pub
        self.api.publisher_run = {
            "id": 200,
            "definition": {"id": 90},
            "repository": {"id": REPO["id"]},
            "status": "completed",
            "result": "succeeded",
            "reason": "manual",
            "sourceBranch": "refs/heads/main",
            "sourceVersion": SHA,
        }
        self.api.timeline = [
            {
                "type": "Task",
                "name": "Publish and verify the site",
                "state": "completed",
                "result": "succeeded",
            }
        ]
        return active

    def migrate(self, **changes):
        return self.use(
            "migrate",
            **{
                "legacy_id": 70,
                "archive_folder": r"\Archive",
                "agent_fenced": True,
                "publisher_run_id": 200,
                "publisher_definition_id": 90,
                "publisher_pool": "docs-pool",
                **changes,
            },
        )

    def test_prepare_preview_writes_nothing_and_discloses_no_issuer(self):
        self.assertEqual(self.use("prepare", "preview"), {"trustBindingReady": False})
        self.assertEqual(self.api.writes, [])

    def test_new_prepare_leaves_endpoint_unbound_and_zero_administrative_resources(
        self,
    ):
        p = self.prepare()
        self.assertTrue(p["trustBindingReady"])
        self.assertEqual((p["deployId"], p["smokeId"]), (1, 2))
        self.assertEqual(self.api.permitted("endpoint", EID), set())
        self.assertFalse(self.api.group_data)
        self.assertFalse(self.api.check)
        self.assertFalse(
            any("distributedtask/" in route for _, route, _ in self.api.writes)
        )
        n = len(self.api.writes)
        self.assertEqual(self.prepare(), p)
        self.assertEqual(len(self.api.writes), n)

    def test_foreign_endpoint_or_premature_grant_cannot_issue_handoff(self):
        self.prepare()
        self.api.permissions["pipelines/pipelinepermissions/endpoint/" + EID] = {47}
        with self.assertRaisesRegex(ValueError, "outside"):
            self.prepare()
        self.api.permissions.clear()
        self.api.endpoint["serviceEndpointProjectReferences"][0]["projectReference"][
            "id"
        ] = "other"
        with self.assertRaisesRegex(ValueError, "another project"):
            self.prepare()

    def test_finalize_and_healthy_adoption_use_identical_reread_pair_without_writes(
        self,
    ):
        prepared = self.prepare()
        out = self.finalize(prepared)
        self.assertTrue(out["releaseReady"])
        self.assertEqual(self.api.permitted("endpoint", EID), {1, 2})
        self.assertEqual(self.api.permitted("variablegroup", 3), {1, 2})
        self.assertEqual(len(self.api.group_data["variables"]), 9)
        n = len(self.api.writes)
        self.assertEqual(self.prepare(), prepared)
        self.assertEqual(self.finalize(prepared), out)
        self.assertEqual(len(self.api.writes), n)

    def test_wrong_recipient_unready_egress_and_retargeted_commit_reject_before_writes(
        self,
    ):
        p = self.prepare()
        n = len(self.api.writes)
        for change in (
            {"ci": {"identityResourceId": "/runtime"}},
            {"runtime": {"identityResourceId": "/ci"}},
            {"snowflake": {**SNOW, "egressReady": False}},
            {"devops": {**p, "repositoryId": "other"}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.finalize(p, **change)
        self.api.main = "b" * 40
        with self.assertRaisesRegex(ValueError, "Private main"):
            self.finalize(p)
        self.assertEqual(len(self.api.writes), n)

    def test_disabled_branch_cannot_be_attested_and_omission_needs_matching_id(self):
        p = self.prepare()
        self.finalize(p)
        n = len(self.api.writes)
        self.api.check["isDisabled"] = True
        with self.assertRaisesRegex(ValueError, "disabled"):
            self.finalize(p, confirmed_check_id=8)
        del self.api.check["isDisabled"]
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.finalize(p, confirmed_check_id=9)
        self.assertTrue(self.finalize(p, confirmed_check_id=8)["releaseReady"])
        self.api.check["resource"]["id"] = "foreign-endpoint"
        with self.assertRaisesRegex(ValueError, "another endpoint"):
            self.finalize(p, confirmed_check_id=8)
        self.assertEqual(len(self.api.writes), n)

    def test_release_dependencies_changing_during_endpoint_consent_block_the_patch(
        self,
    ):
        endpoint = "pipelines/pipelinepermissions/endpoint/" + EID
        library = "pipelines/pipelinepermissions/variablegroup/3"

        def disable(api):
            api.check["isDisabled"] = True

        def edit_control(api):
            api.check.pop("isDisabled")
            api.check["modifiedOn"] = "2020-01-01T10:01:00Z"

        def change_definition(api):
            api.records[1]["process"]["yamlFilename"] = "/.ado/another.yml"

        def change_endpoint(api):
            api.endpoint["authorization"]["parameters"][
                "workloadIdentityFederationSubject"
            ] = "other-workload"

        def change_setting(api):
            api.group_data["variables"]["SNOWFLAKE_DATABASE"]["value"] = "OTHER"

        def revoke_library(api):
            api.permissions[library].discard(2)

        def change_endpoint_grants(api):
            api.permissions[endpoint].add(47)

        for drift in (
            disable,
            edit_control,
            change_definition,
            change_endpoint,
            change_setting,
            revoke_library,
            change_endpoint_grants,
        ):
            with self.subTest(drift=drift.__name__):
                self.api = ProjectApi()
                with patch.object(admin, "DevOps", return_value=self.api):
                    prepared = self.prepare()

                    def during_consent(route, change=drift):
                        if route == endpoint:
                            change(self.api)

                    self.api.during_consent = during_consent
                    with self.assertRaises((ValueError, RuntimeError)):
                        self.finalize(prepared, confirmed_check_id=8)
                    self.assertFalse(
                        any(
                            method == "PATCH" and route == endpoint
                            for method, route, _ in self.api.writes
                        )
                    )

    def test_legacy_migration_requires_working_publisher_and_fenced_agent(self):
        self.legacy()
        n = len(self.api.writes)
        self.api.timeline = []
        with self.assertRaisesRegex(ValueError, "did not execute"):
            self.migrate()
        self.api.jobs = [{"id": 77, "status": "completed"}]
        with self.assertRaisesRegex(ValueError, "publication"):
            self.migrate(publisher_unused=True)
        self.api.jobs = []
        self.api.agents = [{"status": "online", "enabled": True}]
        with self.assertRaisesRegex(ValueError, "active or available"):
            self.migrate(publisher_unused=True)
        self.assertEqual(len(self.api.writes), n)
        self.assertEqual(self.api.records[70]["queueStatus"], "enabled")

    def test_legacy_drains_after_disable_then_archives_only_named_definition(self):
        p = self.legacy()
        self.api.jobs = [{"id": 31, "status": "notStarted"}]
        with self.assertRaisesRegex(ValueError, "31"):
            self.migrate()
        self.assertEqual(self.api.records[70]["queueStatus"], "disabled")
        self.assertEqual(self.api.records[70]["path"], FOLDER)
        self.assertIn(70, self.api.permitted("queue", 7))
        self.api.jobs = [{"id": 31, "status": "completed"}]
        out = self.migrate()
        self.assertTrue(out["archived"])
        self.assertEqual(self.api.records[70]["path"], r"\Archive")
        self.assertEqual(out["deployId"], p["deployId"])
        self.assertEqual(self.api.permitted("queue", 7), {99})
        self.assertEqual(self.api.permitted("endpoint", EID), {1, 2})
        n = len(self.api.writes)
        self.assertTrue(self.migrate()["archived"])
        self.assertEqual(n, len(self.api.writes))

    def test_omitted_group_references_require_an_explicit_unshared_record(self):
        self.finalize()
        self.api.group_data.pop("variableGroupProjectReferences")
        with self.assertRaisesRegex(ValueError, "exclusive"):
            admin._group(self.api, PROJECT)
        self.api.group_data["isShared"] = False
        self.assertEqual(
            admin._group(self.api, PROJECT)["id"], self.api.group_data["id"]
        )
        self.api.group_data["isShared"] = True
        with self.assertRaisesRegex(ValueError, "exclusive"):
            admin._group(self.api, PROJECT)

    def test_stale_group_detected_before_whole_record_write(self):
        ad = DevOps("https://dev.azure.com/org", "private")
        prior = {
            "id": 3,
            "variables": {"a": {"value": "a"}},
            "variableGroupProjectReferences": [{"projectReference": {"id": "p"}}],
        }
        ad.group = Mock(return_value={**prior, "description": "concurrently changed"})
        ad.request = Mock(return_value={"id": "p"})
        with self.assertRaisesRegex(ValueError, "changed during review"):
            ad.save_group_values(prior, {"b": "b"}, {"a", "b"})
        self.assertEqual(ad.request.call_count, 1)

    def test_permission_requires_recognizable_response_and_branch_check_identity(self):
        ad = DevOps("https://dev.azure.com/org", "private")
        ad.request = Mock(return_value={})
        with self.assertRaisesRegex(ValueError, "recognizable"):
            ad.permitted("endpoint", EID)
        ad.request = Mock(
            return_value={
                "value": [
                    {
                        "settings": {
                            "definitionRef": {"id": BRANCH_TASK},
                            "inputs": {"allowedBranches": "refs/heads/main"},
                        }
                    }
                ]
                * 2
            }
        )
        with self.assertRaisesRegex(ValueError, "Multiple branch controls"):
            ad.restrict_main("endpoint", EID, ENDPOINT)

    def test_private_cli_body_is_closed_before_launch_and_removed_after_failure(self):
        ad = DevOps("https://dev.azure.com/org", "private")
        make_temp = tempfile.NamedTemporaryFile
        created = []

        def capture_file(*args, **kwargs):
            file = make_temp(*args, **kwargs)
            created.append(file)
            return file

        def send(_route, _method, body_arg, *_):
            path = Path(body_arg.removeprefix("@"))
            self.assertTrue(created[0].closed)
            self.assertEqual(
                json.loads(path.read_text()), {"variables": {"example": "value"}}
            )
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            raise RuntimeError("rejected change")

        with (
            patch("scripts.ado.tempfile.NamedTemporaryFile", side_effect=capture_file),
            patch.object(ad, "_request", side_effect=send),
            self.assertRaisesRegex(RuntimeError, "rejected change"),
        ):
            ad.request(
                "build/definitions/1",
                "PUT",
                {"variables": {"example": "value"}},
                private_body=True,
            )
        self.assertFalse(Path(created[0].name).exists())
