import tempfile
import unittest
from pathlib import Path

from scripts.publish_docs import PUBLISHED_SAMPLES, verify_build


class DocumentationBuildTests(unittest.TestCase):
    def test_empty_successful_build_is_rejected_before_publication(self):
        with tempfile.TemporaryDirectory() as work:
            staging = Path(work)
            (staging / "docs").mkdir()
            (staging / "docs/index.md").write_text("# Home")
            (staging / "site").mkdir()
            with self.assertRaisesRegex(SystemExit, "omitted index.md"):
                verify_build(staging)

    def test_every_source_page_must_be_rendered_even_when_samples_exist(self):
        with tempfile.TemporaryDirectory() as work:
            staging = Path(work)
            (staging / "docs/reference").mkdir(parents=True)
            (staging / "docs/reference/values.md").write_text("# Values")
            for name in PUBLISHED_SAMPLES:
                page = staging / "site" / name
                page.parent.mkdir(parents=True, exist_ok=True)
                page.write_bytes(b"sample")
            with self.assertRaisesRegex(SystemExit, "omitted reference/values.md"):
                verify_build(staging)
            rendered = staging / "site/reference/values/index.html"
            rendered.parent.mkdir(parents=True)
            rendered.write_text("<h1>Values</h1>")
            self.assertEqual(verify_build(staging), staging / "site")
