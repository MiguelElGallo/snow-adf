import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from scripts.ado import DevOps


def permissions(*ids: int, all_pipelines: bool = False) -> dict:
    return {
        "allPipelines": {"authorized": all_pipelines},
        "pipelines": [{"id": number, "authorized": True} for number in ids],
    }


class PipelinePermissionsTests(unittest.TestCase):
    def setUp(self):
        self.ado = DevOps("https://dev.azure.com/example", "private")
        self.route = "pipelines/pipelinepermissions/queue/9"

    def test_patch_only_missing_ids_then_read_live_permissions(self):
        responses = [permissions(2), {}, permissions(2, 3)]
        with (
            patch.object(self.ado, "request", side_effect=responses) as request,
            redirect_stdout(io.StringIO()),
        ):
            self.ado.authorize("queue", 9, [2, 3], exclusive=True)
        self.assertEqual(
            [call.args for call in request.call_args_list],
            [
                (self.route,),
                (self.route, "PATCH", {"pipelines": [{"id": 3, "authorized": True}]}),
                (self.route,),
            ],
        )

    def test_changes_during_grant_fail_on_live_readback(self):
        for observed, error, message in (
            (permissions(2, 3, 99), ValueError, "additional pipelines.*99"),
            (
                permissions(2, 3, all_pipelines=True),
                ValueError,
                "open to every pipeline",
            ),
            (permissions(3), RuntimeError, "did not persist"),
        ):
            with self.subTest(message=message):
                responses = [permissions(2), permissions(2, 3), observed]
                with (
                    patch.object(self.ado, "request", side_effect=responses) as request,
                    redirect_stdout(io.StringIO()) as output,
                    self.assertRaisesRegex(error, message),
                ):
                    self.ado.authorize("queue", 9, [2, 3], exclusive=True)
                self.assertEqual(request.call_count, 3)
                self.assertNotIn("Verified pipeline access", output.getvalue())

    def test_matching_exclusive_permissions_are_read_only(self):
        with (
            patch.object(
                self.ado, "request", return_value=permissions(3, 2)
            ) as request,
            redirect_stdout(io.StringIO()),
        ):
            self.ado.authorize("queue", 9, [2, 3], exclusive=True)
        self.assertEqual(
            [call.args for call in request.call_args_list], [(self.route,)]
        )

    def test_nonexclusive_grants_preserve_other_named_pipelines(self):
        responses = [permissions(99), {}, permissions(2, 99)]
        with (
            patch.object(self.ado, "request", side_effect=responses) as request,
            redirect_stdout(io.StringIO()),
        ):
            self.ado.authorize("queue", 9, [2])
        self.assertEqual(
            request.call_args_list[1].args[2],
            {"pipelines": [{"id": 2, "authorized": True}]},
        )
        self.assertEqual(request.call_args_list[-1].args, (self.route,))
