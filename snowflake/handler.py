"""Snowflake-hosted Azure Data Factory procedure handlers."""

import http.client
import json
import re
import ssl
from contextlib import closing
from functools import cache
from urllib.parse import quote, urlencode
from uuid import UUID, uuid4

TENANT_ID = "{{ tenant_id }}"
RUNTIME_CLIENT_ID = "{{ runtime_client_id }}"
API_VERSION = "api-version=2018-06-01"
ARM_HOST = "management.azure.com"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


def canonical_uuid(value, name):
    """Normalize a string UUID for an ARM path or run receipt."""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a UUID")
    try:
        return str(UUID(value))
    except ValueError:
        raise ValueError(f"{name} must be a UUID") from None


def resource_path(subscription_id, resource_group, data_factory_name):
    """Validate the factory coordinates and return its subscription-scoped ARM path."""
    subscription = canonical_uuid(subscription_id, "subscription_id")
    if (
        not isinstance(resource_group, str)
        or not 1 <= len(resource_group) <= 90
        or resource_group.endswith(".")
        or not re.fullmatch(r"[\w.()\-]+", resource_group)
    ):
        raise ValueError("Invalid resource_group for Azure Resource Manager")
    if (
        not isinstance(data_factory_name, str)
        or not 3 <= len(data_factory_name) <= 63
        or not re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", data_factory_name)
    ):
        raise ValueError("Invalid data_factory_name")
    return (
        f"/subscriptions/{subscription}/resourceGroups/{quote(resource_group, safe='')}"
        f"/providers/Microsoft.DataFactory/factories/{data_factory_name}"
    )


@cache
def tls_context():
    """Cache the TLS context that verifies Azure hosts with the bundled certifi roots."""
    import certifi

    return ssl.create_default_context(cafile=certifi.where())


def transport_diagnostic(error):
    """Extract exception types and numeric error codes safe to include in a run log."""
    # Whitelist diagnostics, as exception text can include sensitive request data.
    pending = [error]
    seen = set()
    details = []
    while pending and len(seen) < 8:
        item = pending.pop()
        if not isinstance(item, BaseException) or id(item) in seen:
            continue
        seen.add(id(item))
        category = type(item).__name__
        for field in ("errno", "verify_code"):
            value = getattr(item, field, None)
            if type(value) is int:
                category += f" {field}={value}"
        if isinstance(item, ssl.SSLCertVerificationError):
            if getattr(item, "verify_code", None) == 20:
                category += " (unable to get local issuer certificate)"
            else:
                category += " (certificate verification failed)"
        if category not in details:
            details.append(category)
        pending.extend(
            [
                item.__context__,
                item.__cause__,
                getattr(item, "reason", None),
                *item.args,
            ]
        )
    return " / ".join(details)


def read_json(response):
    """Decode a bounded response body, returning None for oversized or invalid JSON."""
    data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        return None
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None


def request_json(operation, method, host, path, body=None, headers=None):
    """Make one HTTPS request. Never follow a redirect or replay a createRun."""
    request_id = str(uuid4())
    request_headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "x-ms-client-request-id": request_id,
    }
    request_headers.update(headers or {})
    uncertain = (
        " Azure may have accepted the start. Check Data Factory Monitor before resubmitting."
        if operation == "ADF_START"
        else ""
    )

    try:
        # HTTPSConnection uses this Azure hostname for both SNI and verification.
        with closing(
            http.client.HTTPSConnection(host, timeout=20, context=tls_context())
        ) as client:
            client.request(method, path, body=body, headers=request_headers)
            response = client.getresponse()
            status = response.status
            retry_after = response.getheader("Retry-After")
            payload = read_json(response)
    except (OSError, http.client.HTTPException) as error:
        raise RuntimeError(
            f"{operation} transport error ({transport_diagnostic(error)}); request {request_id}.{uncertain}"
        ) from None
    if status != 200:
        detail = ""
        if isinstance(payload, dict):
            error = payload.get("error")
            code = error.get("code") if isinstance(error, dict) else error
            if isinstance(code, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", code):
                detail = f" ({code})"
            codes = payload.get("error_codes")
            if operation == "ENTRA_TOKEN" and isinstance(codes, list):
                detail += "".join(
                    f" AADSTS{item}"
                    for item in codes[:5]
                    if type(item) is int and 0 < item < 10**10
                )
        retry = (
            f" Retry-After={retry_after}s."
            if retry_after and retry_after.isdecimal()
            else ""
        )
        hint = uncertain if status >= 500 else ""
        raise RuntimeError(
            f"{operation} HTTP {status}{detail}; request {request_id}.{retry}{hint}"
        )
    if not isinstance(payload, dict):
        raise TypeError(
            f"{operation} invalid response; request {request_id}.{uncertain}"
        )
    return payload


def arm_headers(assertion):
    """Exchange the Snowflake assertion for the runtime identity's ARM bearer header."""
    form = urlencode(
        {
            "client_id": RUNTIME_CLIENT_ID,
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "client_assertion": assertion,
            "grant_type": "client_credentials",
            "scope": "https://management.azure.com/.default",
        }
    )
    token = request_json(
        "ENTRA_TOKEN",
        "POST",
        "login.microsoftonline.com",
        f"/{TENANT_ID}/oauth2/v2.0/token",
        form.encode("ascii"),
        {"Content-Type": "application/x-www-form-urlencoded"},
    ).get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("ENTRA_TOKEN response missing access token")
    return {"Authorization": f"Bearer {token}"}


def trigger(factory, pipeline_name, parameters, assertion):
    """Submit createRun once and return an object containing the Azure runId.

    The request body contains the pipeline parameters directly. If Azure returns
    an unusable receipt, the caller must reconcile the start in ADF Monitor.
    """
    if (
        not isinstance(pipeline_name, str)
        or not 1 <= len(pipeline_name) <= 260
        or not re.fullmatch(
            r"[A-Za-z0-9_][^<>*#.%&:\\+?/\x00-\x1f\x7f]*", pipeline_name
        )
    ):
        raise ValueError("Invalid pipeline_name")
    if not isinstance(parameters, dict):
        raise TypeError(
            "parameters must be a JSON object; pass an empty object for no parameters"
        )
    body = json.dumps(parameters, ensure_ascii=False, allow_nan=False).encode("utf-8")
    path = (
        f"{factory}/pipelines/{quote(pipeline_name, safe='')}/createRun?{API_VERSION}"
    )
    headers = arm_headers(assertion)
    headers["Content-Type"] = "application/json"
    response = request_json("ADF_START", "POST", ARM_HOST, path, body, headers)
    try:
        run_id = canonical_uuid(response.get("runId"), "runId")
    except (ValueError, TypeError):
        raise RuntimeError(
            "ADF_START response missing a valid run ID. Check Data Factory Monitor before resubmitting."
        ) from None
    return {"runId": run_id}


def get_run(factory, run_id, assertion):
    """Read one run, check its identity, and return its name, status and timestamps."""
    run_id = canonical_uuid(run_id, "run_id")
    path = f"{factory}/pipelineruns/{run_id}?{API_VERSION}"
    result = request_json(
        "ADF_STATUS", "GET", ARM_HOST, path, headers=arm_headers(assertion)
    )
    if (
        str(result.get("runId", "")).lower() != run_id
        or not isinstance(result.get("status"), str)
        or not result["status"]
        or not isinstance(result.get("pipelineName"), str)
        or not result["pipelineName"]
    ):
        raise RuntimeError("ADF_STATUS response missing or mismatched run details")
    return {
        name: result.get(name)
        for name in ("runId", "pipelineName", "status", "runStart", "runEnd")
    }


def adf_request(
    session,
    assertion,
    action,
    subscription_id,
    resource_group,
    data_factory_name,
    target_name,
    parameters,
):
    """Dispatch the private worker call for a pipeline name (START) or run UUID (STATUS)."""
    factory = resource_path(subscription_id, resource_group, data_factory_name)
    if action == "START":
        return trigger(factory, target_name, parameters, assertion)
    if action == "STATUS":
        return get_run(factory, target_name, assertion)
    raise ValueError("Unknown Data Factory operation")
