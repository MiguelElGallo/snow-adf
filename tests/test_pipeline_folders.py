import contextlib
import io
import unittest
from urllib.parse import parse_qs, urlsplit

from scripts import pipeline_folders as folders
from scripts.ado import DevOps

FOLDER = r"\Team\Snow ADF"
REPO = {
    "id": "8241ba68-cf48-4c62-9df5-019c709b27ea",
    "name": "snow-adf",
    "defaultBranch": "refs/heads/main",
}


def definition(name, number, path=FOLDER):
    return {
        "id": number,
        "name": name,
        "path": path,
        "revision": 1,
        "repository": {**REPO, "type": "TfsGit"},
        "process": {
            "type": 2,
            "yamlFilename": folders.PRODUCT_PIPELINES.get(name, "/foreign.yml"),
        },
    }


class FolderApi(DevOps):
    org = "https://dev.azure.com/example"
    project = "private"

    def __init__(self):
        self.folders = {"\\"}
        self.records = {}
        self.builds = {}
        self.writes = []
        self.after_create = None

    def list_items(self, route, **kwargs):
        if route == "build/folders":
            return [{"path": p} for p in self.folders]
        self.assert_route(route)
        path = parse_qs(urlsplit(route).query)["path"][0]
        return [
            r for r in self.records.values() if r["path"].casefold() == path.casefold()
        ]

    @staticmethod
    def assert_route(route):
        if (
            not route.startswith("build/definitions?")
            or "includeAllProperties=true" not in route
        ):
            raise AssertionError(route)

    def request(self, route, method="GET", data=None, **kwargs):
        if route == "git/repositories/snow-adf":
            return REPO
        if route.startswith("build/definitions/") and method == "GET":
            return self.records[int(route.rsplit("/", 1)[-1])]
        if route.startswith("build/builds?definitions="):
            number = int(parse_qs(urlsplit(route).query)["definitions"][0])
            return {"value": self.builds.get(number, [])}
        assert isinstance(data, dict)
        self.writes.append((method, route, data))
        if route.startswith("build/folders?") and method == "PUT":
            self.folders.add(data["path"])
            return data
        if route == "pipelines" and method == "POST":
            number = max(self.records, default=0) + 1
            row = definition(data["name"], number, data["folder"])
            row["process"]["yamlFilename"] = data["configuration"]["path"]
            self.records[number] = row
            if self.after_create:
                self.after_create(self)
            return {"id": number}
        raise AssertionError((method, route))


class FolderTests(unittest.TestCase):
    def setUp(self):
        self.ado = FolderApi()
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def enroll(self, **args):
        return folders.enroll_definitions(self.ado, FOLDER, REPO["name"], **args)

    def test_normalization_accepts_readable_paths_and_rejects_ambiguous_names(self):
        self.assertEqual(folders.normalize_folder("Team/Snow ADF"), FOLDER)
        self.assertEqual(
            folders.normalize_folder("/Team/O'Brien (2)"), r"\Team\O'Brien (2)"
        )
        for invalid in [
            "",
            "/",
            "\\",
            "a//b",
            "//a",
            "foo/",
            "../folder",
            "folder/.",
            "a\nb",
            "x/$y",
            "$(anything)",
            "folder*",
            "folder?",
            "path;test",
            "f#1",
            "f:1",
            "f.",
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                folders.normalize_folder(invalid)

    def test_missing_nested_folder_creates_parents_then_exact_two_definitions(self):
        ids = self.enroll()
        self.assertEqual(list(ids), list(folders.PRODUCT_PIPELINES))
        self.assertEqual(
            [m for m, _, _ in self.ado.writes], ["PUT", "PUT", "POST", "POST"]
        )
        self.assertIn(
            "I will now create 2 Azure DevOps pipelines", self.output.getvalue()
        )
        self.assertEqual(self.output.getvalue().count("--skip-first-run true"), 2)
        writes_before = len(self.ado.writes)
        self.assertEqual(self.enroll(verify_existing=True), ids)
        self.assertEqual(len(self.ado.writes), writes_before)
        with self.assertRaisesRegex(ValueError, "empty folder"):
            self.enroll()
        self.assertEqual(len(self.ado.writes), writes_before)

    def test_existing_empty_folder_preserves_same_names_in_other_folders(self):
        self.ado.folders.update({r"\Team", FOLDER.lower()})
        outside = definition("snow-adf-deploy", 20, r"\Elsewhere")
        self.ado.records[20] = outside
        self.assertEqual(len(self.enroll()), 2)
        self.assertIs(self.ado.records[20], outside)
        self.assertEqual([m for m, _, _ in self.ado.writes], ["POST", "POST"])

    def test_nonempty_nested_folders_report_ids_and_refuse_all_changes(self):
        inner = FOLDER + r"\Child"
        self.ado.folders.update({FOLDER, inner})
        self.ado.records[45] = definition("unrelated", 45, inner)
        for verify in (True, False):
            with (
                self.subTest(verify=verify),
                self.assertRaisesRegex(ValueError, "ID 45"),
            ):
                self.enroll(verify_existing=verify)
        self.ado.records.clear()
        with self.assertRaisesRegex(ValueError, "Child"):
            self.enroll()
        self.assertEqual(self.ado.writes, [])

    def test_verify_existing_fails_on_partial_and_wrong_repository_or_yaml(self):
        self.ado.folders.add(FOLDER)
        self.ado.records[91] = definition("snow-adf-deploy", 91)
        with self.assertRaisesRegex(ValueError, "ID 91"):
            self.enroll(verify_existing=True)
        self.ado.records[93] = definition("snow-adf-smoke", 93)
        self.ado.records[91]["repository"]["id"] = "wrong-id"
        with self.assertRaisesRegex(ValueError, "ID 91"):
            self.enroll(verify_existing=True)
        self.ado.records[91] = definition("snow-adf-deploy", 91)
        self.ado.records[93]["process"]["yamlFilename"] = "/.ado/another.yml"
        with self.assertRaisesRegex(ValueError, "ID 93"):
            self.enroll(verify_existing=True)
        self.assertEqual(self.ado.writes, [])

    def test_resume_uses_only_the_identified_unmodified_definition_without_runs(self):
        self.ado.folders.add(FOLDER)
        name = "snow-adf-deploy"
        self.ado.records[7] = definition(name, 7)
        self.ado.records[7]["revision"] = 2
        with self.assertRaisesRegex(ValueError, "changed"):
            self.enroll(resume_ids={name: 7})
        self.ado.records[7]["revision"] = 1
        self.ado.builds[7] = [{"id": 88}]
        with self.assertRaisesRegex(ValueError, "build history"):
            self.enroll(resume_ids={name: 7})
        self.assertEqual(self.ado.writes, [])
        self.ado.builds.clear()
        self.assertEqual(
            self.enroll(resume_ids={name: 7}), {name: 7, "snow-adf-smoke": 8}
        )
        self.assertEqual([row[0] for row in self.ado.writes], ["POST"])

    def test_unknown_create_result_and_concurrent_pipeline_are_never_replayed(self):
        self.ado.folders.add(FOLDER)

        def disconnected(_api):
            raise TimeoutError("response lost")

        self.ado.after_create = disconnected
        with self.assertRaisesRegex(RuntimeError, r"snow-adf-deploy \(ID 1"):
            self.enroll()
        self.assertEqual(len(self.ado.writes), 1)
        with self.assertRaisesRegex(ValueError, "ID 1"):
            self.enroll()
        self.assertEqual(len(self.ado.writes), 1)

        fresh = FolderApi()
        fresh.folders.add(FOLDER)
        fresh.after_create = lambda api: api.records.update(
            {55: definition("external", 55)}
        )
        with self.assertRaisesRegex(ValueError, "ID 55"):
            folders.enroll_definitions(fresh, FOLDER, REPO["name"])
        self.assertEqual(len(fresh.writes), 1)
