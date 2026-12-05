import contextlib
import io
import shlex
import unittest

from scripts import operator_log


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
