"""Verify an ADF pipeline outcome through Snowflake using an existing run or one new start."""

import argparse
import json
import math
import os
import re
import sys
import time
from importlib import import_module
from pathlib import Path
from typing import Protocol
from uuid import UUID

try:
    connector = import_module("snowflake.connector")
    DatabaseError = connector.Error
except ModuleNotFoundError:
    connector = None
    # Keep argument validation and the driver tests available without the optional client.
    DatabaseError = RuntimeError

QUERY_TIMEOUT = 60
POLL_INTERVAL = 5
POLL_TIMEOUT = 600
TERMINAL = {"Succeeded", "Failed", "Cancelled"}
PENDING = {"Queued", "InProgress", "Canceling"}
STATUS_FIELDS = ("runId", "pipelineName", "status", "runStart", "runEnd")


class SmokeError(Exception):
    """Report a smoke-test failure with the available run or query context."""


class Cursor(Protocol):
    """Subset of the Snowflake cursor interface needed to start or monitor a run."""

    def execute(
        self, command: str, params: tuple[str, ...] | None = None, *, timeout: int
    ) -> object:
        """Execute a parameterized procedure call with a per-query timeout."""
        ...

    def fetchone(self) -> tuple | None:
        """Return the next result row or None when the cursor is exhausted."""
        ...


def read_payload(path: Path) -> str:
    """Validate JSON before opening a connection and preserve the original numeric text."""

    def unique_keys(pairs: list[tuple]) -> dict:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate key")
        return result

    def reject_constant(value: str) -> None:
        raise ValueError("non-JSON numeric constant")

    try:
        text = path.read_text(encoding="utf-8-sig")
        payload = json.loads(
            text, object_pairs_hook=unique_keys, parse_constant=reject_constant
        )
    except (OSError, ValueError, RecursionError):
        raise SmokeError(
            "The parameters file must contain valid UTF-8 JSON with unique keys."
        ) from None
    if not isinstance(payload, dict):
        raise SmokeError("The parameters file must contain a JSON object.")
    return text


def error_reference(error: Exception) -> str:
    """Expose the Snowflake error number and query ID without echoing bound inputs."""
    code = getattr(error, "errno", None)
    detail = f" Snowflake error {code}." if isinstance(code, int) else ""
    try:
        query_id = UUID(str(getattr(error, "sfqid", "")))
    except ValueError:
        return detail
    return f"{detail} Snowflake query {query_id}."


def retryable_read(error: Exception) -> bool:
    """Recognize transient status-query and token-exchange failures during polling."""
    if isinstance(error, (TimeoutError, ConnectionError)):
        return True
    if str(getattr(error, "sqlstate", "")).startswith("08"):
        return True
    return bool(
        re.search(
            r"\b(?:ADF_STATUS|ENTRA_TOKEN) (?:HTTP (?:404|408|429|5\d{2})\b|transport error\b)",
            str(error),
        )
    )


def call(cursor: Cursor, sql: str, parameters: tuple[str, ...], timeout: int) -> dict:
    """Execute a bound procedure call and decode its single run-metadata object."""
    cursor.execute(sql, parameters, timeout=timeout)
    row = cursor.fetchone()
    value = row[0] if row else None
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise SmokeError("The procedure returned an invalid response.")
    return value


def run_smoke(
    cursor: Cursor,
    scope: tuple[str, str, str],
    pipeline: str,
    payload: str,
    expected: str,
) -> dict:
    """Start the pipeline once and monitor the UUID returned in its receipt.

    An uncertain start raises SmokeError so the operator can reconcile it in ADF.
    """
    # ADF's createRun has no caller-supplied idempotency key. Only the status call is retried.
    try:
        receipt = call(
            cursor,
            "CALL TRIGGER_PIPELINE(?, ?, ?, ?, PARSE_JSON(?)::OBJECT)",
            (*scope, pipeline, payload),
            QUERY_TIMEOUT,
        )
        run_id = str(UUID(str(receipt.get("runId"))))
    except (DatabaseError, OSError, ValueError, SmokeError) as error:
        raise SmokeError(
            "The start returned no confirmed run ID. Check Data Factory Monitor before submitting "
            "another start." + error_reference(error)
        ) from None

    print(f"ADF accepted run {run_id}.", file=sys.stderr, flush=True)
    return monitor_run(cursor, scope, pipeline, run_id, expected)


def monitor_run(
    cursor: Cursor,
    scope: tuple[str, str, str],
    pipeline: str,
    run_id: str,
    expected: str,
) -> dict:
    """Poll an existing run until its expected terminal status or the polling deadline.

    Retry transient reads and verify that the returned metadata still identifies
    the requested run and pipeline.
    """
    deadline = time.monotonic() + POLL_TIMEOUT
    last_status = "awaiting first status"
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            result = call(
                cursor,
                "CALL GET_PIPELINE_RUN(?, ?, ?, ?)",
                (*scope, run_id),
                min(QUERY_TIMEOUT, math.ceil(remaining)),
            )
        except (DatabaseError, OSError, ValueError, SmokeError) as error:
            if not retryable_read(error):
                raise SmokeError(
                    f"Could not read ADF run {run_id}." + error_reference(error)
                ) from None
        else:
            if (
                str(result.get("runId", "")).lower() != run_id
                or result.get("pipelineName") != pipeline
            ):
                raise SmokeError(
                    f"Status did not identify the requested pipeline and run {run_id}."
                )
            status = result.get("status")
            if not isinstance(status, str) or status not in TERMINAL | PENDING:
                raise SmokeError(
                    f"ADF returned an unrecognized status for run {run_id}."
                )
            if status in TERMINAL:
                if status != expected:
                    raise SmokeError(
                        f"ADF run {run_id} ended {status}. Expected {expected}."
                    )
                return {field: result.get(field) for field in STATUS_FIELDS} | {
                    "runId": run_id
                }
            last_status = status
        time.sleep(max(0, min(POLL_INTERVAL, deadline - time.monotonic())))
    raise SmokeError(
        f"Timed out polling ADF run {run_id}. Last observation was {last_status}."
    )


def main() -> int:
    """Connect with the Snowflake caller role and start or monitor the selected pipeline."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipeline", required=True, help="Name of the ADF pipeline")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--parameters-file", type=Path, help="Start once using this JSON object"
    )
    source.add_argument("--run-id", type=UUID, help="Monitor this existing ADF run")
    parser.add_argument(
        "--expected-status", required=True, choices=["Succeeded", "Failed"]
    )
    args = parser.parse_args()
    try:
        if not args.pipeline.strip():
            raise SmokeError("Supply the name of the pipeline to start.")
        payload = (
            read_payload(args.parameters_file)
            if args.parameters_file is not None
            else None
        )
        account = os.environ["SNOWFLAKE_ACCOUNT"]
        database = os.environ["SNOWFLAKE_DATABASE"].upper()
        warehouse = os.environ["SNOWFLAKE_WAREHOUSE"].upper()
        scope = (
            os.environ["ADF_SUBSCRIPTION_ID"],
            os.environ["ADF_RESOURCE_GROUP"],
            os.environ["ADF_FACTORY_NAME"],
        )
    except KeyError as error:
        parser.exit(2, f"Missing required setting {error.args[0]}.\n")
    except SmokeError as error:
        parser.exit(2, f"{error}\n")

    if connector is None:
        parser.exit(
            2,
            "Run this command with the Python environment that contains Snowflake CLI.\n",
        )
    for name in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_FEDERATED_TOKEN_FILE"):
        if not os.environ.get(name):
            parser.exit(2, f"The workload identity environment is missing {name}.\n")
    try:
        role = f"{database}_CALLER"
        with (
            connector.connect(
                account=account,
                user=f"{database}_CI",
                authenticator="WORKLOAD_IDENTITY",
                workload_identity_provider="AZURE",
                role=role,
                database=database,
                schema="API",
                warehouse=warehouse,
                paramstyle="qmark",
                login_timeout=QUERY_TIMEOUT,
                network_timeout=QUERY_TIMEOUT,
                socket_timeout=QUERY_TIMEOUT,
            ) as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute("USE SECONDARY ROLES NONE", timeout=QUERY_TIMEOUT)
            cursor.execute(
                "SELECT CURRENT_DATABASE(), CURRENT_SCHEMA(), CURRENT_ROLE(), CURRENT_WAREHOUSE()",
                timeout=QUERY_TIMEOUT,
            )
            if cursor.fetchone() != (database, "API", role, warehouse):
                raise SmokeError(
                    "The session did not select the configured database, API schema, caller role and warehouse."
                )
            if payload is None:
                result = monitor_run(
                    cursor, scope, args.pipeline, str(args.run_id), args.expected_status
                )
            else:
                result = run_smoke(
                    cursor, scope, args.pipeline, payload, args.expected_status
                )
    except SmokeError as error:
        parser.exit(1, f"{error}\n")
    except (DatabaseError, OSError) as error:
        parser.exit(
            1, "The Snowflake smoke session failed." + error_reference(error) + "\n"
        )
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
