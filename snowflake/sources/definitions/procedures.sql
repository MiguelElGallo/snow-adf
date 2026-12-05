{% set db = _snow.env_var("SNOWFLAKE_DATABASE") %}
{% set tenant_id = _snow.env_var("AZURE_TENANT_ID") %}
{% set runtime_client_id = _snow.env_var("RUNTIME_CLIENT_ID") %}
{% set target = "subscription_id VARCHAR, resource_group VARCHAR, data_factory_name VARCHAR" %}

DEFINE SECURE PROCEDURE {{ db }}.API.ADF_REQUEST(
  assertion VARCHAR, action VARCHAR, {{ target }}, target_name VARCHAR, parameters OBJECT
)
  RETURNS VARIANT
  LANGUAGE PYTHON
  RUNTIME_VERSION = '3.12'
  ARTIFACT_REPOSITORY = SNOWFLAKE.SNOWPARK.PYPI_SHARED_REPOSITORY
  PACKAGES = ('snowflake-snowpark-python==1.52.0', 'requests==2.33.0', 'certifi==2026.11.20')
  HANDLER = 'adf_request'
  EXTERNAL_ACCESS_INTEGRATIONS = ({{ db }}_ADF_EGRESS)
  EXECUTE AS OWNER
  AS
$$
{{ adf_runtime(tenant_id, runtime_client_id) }}
$$;

{% for name, arguments, types, entrypoint in [
  ("TRIGGER_PIPELINE", "pipeline_name VARCHAR, parameters OBJECT", "VARCHAR, OBJECT", "trigger"),
  ("GET_PIPELINE_RUN", "run_id VARCHAR", "VARCHAR", "get_run")
] %}
DEFINE PROCEDURE {{ db }}.API.{{ name }}({{ target }}, {{ arguments }})
  RETURNS VARIANT
  LANGUAGE PYTHON
  RUNTIME_VERSION = '3.12'
  ARTIFACT_REPOSITORY = SNOWFLAKE.SNOWPARK.PYPI_SHARED_REPOSITORY
  PACKAGES = ('snowflake-snowpark-python==1.52.0')
  HANDLER = '{{ entrypoint }}'
  EXECUTE AS OWNER
  AS
$$
{{ adf_api(db) }}
$$;
GRANT USAGE ON PROCEDURE {{ db }}.API.{{ name }}(VARCHAR, VARCHAR, VARCHAR, {{ types }})
  TO ROLE {{ db }}_CALLER;
{% endfor %}
