{# DCM renders the installation database and the tenant and client IDs of the
   runtime managed identity. The SQL caller supplies the factory coordinates.
   Azure role assignments on that identity determine which factories it can access. -#}
{% set db = _snow.env_var("SNOWFLAKE_DATABASE") %}
{% set tenant_id = _snow.env_var("AZURE_TENANT_ID") %}
{% set runtime_client_id = _snow.env_var("RUNTIME_CLIENT_ID") %}
{% set target = "subscription_id VARCHAR, resource_group VARCHAR, data_factory_name VARCHAR" %}

{# adf_runtime inlines snowflake/handler.py into this private worker. It exchanges
   the Snowflake assertion (audience api://AzureADTokenExchange) with Entra for an
   access token, requesting https://management.azure.com/.default to call Azure
   Resource Manager. The egress integration prepared by bootstrap permits HTTPS
   to login.microsoftonline.com and management.azure.com. The worker loads
   certifi's CA bundle to verify TLS certificates for both hosts. -#}
DEFINE SECURE PROCEDURE {{ db }}.API.ADF_REQUEST(
  assertion VARCHAR, action VARCHAR, {{ target }}, target_name VARCHAR, parameters OBJECT
)
  RETURNS VARIANT
  LANGUAGE PYTHON
  RUNTIME_VERSION = '3.12'
  ARTIFACT_REPOSITORY = SNOWFLAKE.SNOWPARK.PYPI_SHARED_REPOSITORY
  PACKAGES = ('snowflake-snowpark-python==1.52.0', 'certifi==2026.11.20')
  HANDLER = 'adf_request'
  EXTERNAL_ACCESS_INTEGRATIONS = ({{ db }}_ADF_EGRESS)
  EXECUTE AS OWNER
  AS
$$
{{ adf_runtime(tenant_id, runtime_client_id) }}
$$;

{# TRIGGER_PIPELINE sends the parameter object as the ADF createRun body and
   returns the new run ID. GET_PIPELINE_RUN reads the status and timestamps
   for an existing run ID. In each row, arguments declares the extra named
   parameters, types identifies that overload for GRANT, and entrypoint selects
   the Python function in snowflake/api.py. -#}
{% for name, arguments, types, entrypoint in [
  ("TRIGGER_PIPELINE", "pipeline_name VARCHAR, parameters OBJECT", "VARCHAR, OBJECT", "trigger"),
  ("GET_PIPELINE_RUN", "run_id VARCHAR", "VARCHAR", "get_run")
] %}
{# adf_api inlines snowflake/api.py. Under the owner's rights, its Python handler
   binds caller values to a fixed SQL CALL. Snowflake evaluates
   SYSTEM$ISSUE_WORKLOAD_IDENTITY_FEDERATION_TOKEN using the ADF_IDENTITY secret
   inside that CALL and passes the resulting assertion directly to the worker. -#}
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
{# SECURE limits who can see ADF_REQUEST's definition. The caller role receives
   USAGE only on the two public signatures, so it reaches the worker through
   the public procedures' owner rights. -#}
GRANT USAGE ON PROCEDURE {{ db }}.API.{{ name }}(VARCHAR, VARCHAR, VARCHAR, {{ types }})
  TO ROLE {{ db }}_CALLER;
{% endfor %}
