"""Run a release command with the AzureCLI task's short-lived workload identity."""

import argparse
import http.client
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from uuid import UUID

SCRIPTS = Path(__file__).resolve().parent
REFRESH_SECONDS = 90


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep the Azure Pipelines job token on the original assertion endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl) -> None:
        """Return None so urllib rejects redirects during assertion refresh."""


def oidc_url(uri: str, connection_id: str) -> str:
    """Validate the job's HTTPS OIDC endpoint and bind it to the service connection ID."""
    parts = urllib.parse.urlsplit(uri)
    host = parts.hostname or ""
    trusted_host = host in {"dev.azure.com", "vstoken.dev.azure.com"} or (
        host.endswith(".visualstudio.com") and host.count(".") == 2
    )
    if (
        parts.scheme != "https"
        or not trusted_host
        or parts.port not in (443, None)
        or parts.username is not None
        or parts.password is not None
        or parts.fragment
        or not parts.path.rstrip("/").lower().endswith("/oidctoken")
    ):
        raise ValueError(
            "Expected the HTTPS token endpoint from System.OidcRequestUri."
        )
    query = dict(urllib.parse.parse_qsl(parts.query))
    query.update(
        {"serviceConnectionId": str(UUID(connection_id)), "api-version": "7.1"}
    )
    return parts._replace(query=urllib.parse.urlencode(query)).geturl()


def fresh_assertion(url: str, job_token: str) -> str:
    """Request a short-lived service connection assertion using the job access token."""
    request = urllib.request.Request(
        url,
        data=b"",
        headers={
            "Authorization": "Bearer " + job_token,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-TFS-FedAuthRedirect": "Suppress",
        },
        method="POST",
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(
            request, timeout=15
        ) as response:
            data = json.loads(response.read(65537))
    except urllib.error.HTTPError as error:
        raise ValueError(
            f"Azure DevOps assertion refresh returned HTTP {error.code}."
        ) from None
    except (OSError, http.client.HTTPException, ValueError):
        raise ValueError(
            "Azure DevOps assertion refresh did not return valid JSON."
        ) from None
    token = data.get("oidcToken") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        raise ValueError(
            "Azure DevOps returned no assertion for the service connection."
        )
    return token


def write_assertion(path: Path, token: str) -> None:
    """Validate the JWT format and atomically replace the driver's assertion file."""
    if len(token) > 65536 or not re.fullmatch(
        r"[\w-]+\.[\w-]+\.[\w-]+", token, re.ASCII
    ):
        raise ValueError("Azure DevOps returned an invalid OIDC assertion.")
    with tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, delete=False
    ) as pending:
        pending.write(token)
    os.replace(pending.name, path)


def command(action: str, directory: Path, environment: dict[str, str]) -> list[str]:
    """Build release arguments, moving smoke-test JSON into a private file when needed."""
    if action != "smoke":
        mode = "verify-ci" if action == "verify" else action
        return [sys.executable, str(SCRIPTS / "snowflake_deploy.py"), mode]
    pipeline = json.loads(environment.pop("SMOKE_PIPELINE_JSON"))
    expected = environment.pop("SMOKE_EXPECTED_STATUS")
    contents = environment.pop("SMOKE_PARAMETERS_JSON", "")
    run_id = environment.pop("SMOKE_RUN_ID", "").strip()
    if (
        not isinstance(pipeline, str)
        or not pipeline.strip()
        or expected not in {"Succeeded", "Failed"}
    ):
        raise ValueError("Choose a pipeline and its expected terminal status.")
    has_run = run_id not in {"", "none"}
    has_parameters = contents.strip() not in {"", "none"}
    if has_run == has_parameters:
        raise ValueError(
            "Supply exactly one of runId (monitor) or parametersJson (start)."
        )
    arguments = [
        sys.executable,
        str(SCRIPTS / "smoke.py"),
        "--pipeline",
        pipeline,
        "--expected-status",
        expected,
    ]
    if has_run:
        try:
            existing = str(UUID(run_id))
        except ValueError:
            raise ValueError("Supply a valid existing ADF run UUID.") from None
        return [*arguments, "--run-id", existing]
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, delete=False
    ) as payload:
        payload.write(contents)
    return [*arguments, "--parameters-file", payload.name]


def run(action: str) -> int:
    """Run the release child with a private assertion file and return its exit status.

    Refresh the assertion while the child runs and clean up its temporary files
    when the job exits.
    """
    temp_root = Path(os.environ["AGENT_TEMPDIRECTORY"]).resolve(strict=True)
    if temp_root.is_relative_to(SCRIPTS.parent):
        raise ValueError("The agent temporary directory must be outside the checkout.")
    environment = os.environ.copy()
    initial_token = environment.pop("idToken")
    job_token = environment.pop("SYSTEM_ACCESSTOKEN")
    refresh_url = oidc_url(
        environment.pop("SYSTEM_OIDCREQUESTURI"),
        environment["AZURESUBSCRIPTION_SERVICE_CONNECTION_ID"],
    )
    environment.update(
        AZURE_CLIENT_ID=str(UUID(environment.pop("servicePrincipalId"))),
        AZURE_TENANT_ID=str(UUID(environment.pop("tenantId"))),
        SNOWFLAKE_AUTHENTICATOR="WORKLOAD_IDENTITY",
        SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER="AZURE",
    )
    for key in (
        "SYSTEM_ACCESS_TOKEN",
        "servicePrincipalKey",
        "AZURE_CLIENT_SECRET",
        "SNOWFLAKE_TOKEN",
    ):
        environment.pop(key, None)
    with tempfile.TemporaryDirectory(
        prefix="snow-adf-wif-", dir=temp_root
    ) as temporary:
        directory = Path(temporary)
        arguments = command(action, directory, environment)
        token_file = directory / "assertion.jwt"
        write_assertion(token_file, initial_token)
        environment["AZURE_FEDERATED_TOKEN_FILE"] = str(token_file)
        with subprocess.Popen(arguments, env=environment) as child:
            try:
                while True:
                    try:
                        return child.wait(timeout=REFRESH_SECONDS)
                    except subprocess.TimeoutExpired:
                        # The current session can finish while a later token refresh is retried.
                        try:
                            write_assertion(
                                token_file, fresh_assertion(refresh_url, job_token)
                            )
                        except (OSError, ValueError) as error:
                            print(
                                f"Assertion refresh failed: {error}",
                                file=sys.stderr,
                                flush=True,
                            )
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()


def interrupted(signum, frame):
    """Turn SIGTERM into an interrupt so the release child and its files are cleaned up."""
    raise KeyboardInterrupt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["verify", "plan", "deploy", "smoke"])
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, interrupted)
    try:
        sys.exit(run(args.action))
    except KeyError as error:
        sys.exit(f"The Azure Pipelines task is missing {error.args[0]}.")
    except (OSError, ValueError) as error:
        sys.exit(f"Release setup failed: {error}")
    except KeyboardInterrupt:
        sys.exit(130)
