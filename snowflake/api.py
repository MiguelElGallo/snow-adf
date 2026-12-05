"""Public Python procedures. Snowflake issues the assertion inside the worker call."""

import json

WORKER_CALL = """
CALL {{ db }}.API.ADF_REQUEST(
    SYSTEM$ISSUE_WORKLOAD_IDENTITY_FEDERATION_TOKEN(
        '{{ db }}.API.ADF_IDENTITY', '{"aud":"api://AzureADTokenExchange"}'
    ),
    ?, ?, ?, ?, ?, PARSE_JSON(?)::OBJECT
)
"""


def call_worker(
    session, action, subscription_id, resource_group, factory, target, parameters
):
    if not isinstance(parameters, dict):
        raise TypeError("parameters must be a JSON object")
    values = [
        action,
        subscription_id,
        resource_group,
        factory,
        target,
        json.dumps(parameters, ensure_ascii=False, allow_nan=False),
    ]
    rows = session.sql(WORKER_CALL, params=values).collect()
    payload = rows[0][0] if len(rows) == 1 else None
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, dict):
        raise TypeError("The Data Factory worker returned invalid run metadata")
    return payload


def trigger(
    session,
    subscription_id,
    resource_group,
    data_factory_name,
    pipeline_name,
    parameters,
):
    return call_worker(
        session,
        "START",
        subscription_id,
        resource_group,
        data_factory_name,
        pipeline_name,
        parameters,
    )


def get_run(session, subscription_id, resource_group, data_factory_name, run_id):
    return call_worker(
        session,
        "STATUS",
        subscription_id,
        resource_group,
        data_factory_name,
        run_id,
        {},
    )
