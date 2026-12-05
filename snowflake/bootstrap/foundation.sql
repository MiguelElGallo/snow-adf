EXECUTE IMMEDIATE $$
DECLARE
  invalid EXCEPTION (-20301, 'Snow ADF setup found a name collision or unexpected object owner or identity. Check the existing object before rerunning.');
  missing_warehouse EXCEPTION (-20302, 'The configured Snowflake warehouse does not exist.');
  matched INTEGER;
  verified INTEGER;
  shown VARCHAR;
BEGIN
  SHOW WAREHOUSES LIKE '{{ warehouse }}';
  shown := SQLID;
  SELECT COUNT(*) INTO :matched FROM TABLE(RESULT_SCAN(:shown)) WHERE "name" = '{{ warehouse }}';
  IF (matched != 1) THEN RAISE missing_warehouse; END IF;

  CREATE ROLE IF NOT EXISTS {{ owner }} COMMENT = '{{ marker }} owner';
  CREATE ROLE IF NOT EXISTS {{ caller }} COMMENT = '{{ marker }} caller';
  SHOW ROLES LIKE '{{ db }}_%';
  shown := SQLID;
  SELECT COUNT(*) INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "owner" = 'ACCOUNTADMIN' AND (
     ("name" = '{{ owner }}' AND "comment" = '{{ marker }} owner') OR
     ("name" = '{{ caller }}' AND "comment" = '{{ marker }} caller'));
  IF (verified != 2) THEN RAISE invalid; END IF;

  CREATE DATABASE IF NOT EXISTS {{ db }} COMMENT = '{{ marker }} database';
  SHOW DATABASES LIKE '{{ db }}';
  shown := SQLID;
  SELECT COUNT(*) INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "name" = '{{ db }}' AND "owner" = 'ACCOUNTADMIN' AND "comment" = '{{ marker }} database';
  IF (verified != 1) THEN RAISE invalid; END IF;

  CREATE SCHEMA IF NOT EXISTS {{ db }}.API COMMENT = '{{ marker }} schema';
  SHOW SCHEMAS LIKE 'API' IN DATABASE {{ db }};
  shown := SQLID;
  SELECT COUNT(*) INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "name" = 'API' AND "owner" = 'ACCOUNTADMIN' AND "comment" = '{{ marker }} schema';
  IF (verified != 1) THEN RAISE invalid; END IF;

  CREATE USER IF NOT EXISTS {{ ci_user }}
    TYPE = SERVICE
    DEFAULT_ROLE = {{ owner }}
    DEFAULT_WAREHOUSE = {{ warehouse }}
    COMMENT = '{{ marker }} release'
    WORKLOAD_IDENTITY = (TYPE = AZURE ISSUER = '{{ issuer }}' SUBJECT = '{{ principal }}');
  SHOW USERS LIKE '{{ ci_user }}';
  shown := SQLID;
  SELECT COUNT(*) INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "name" = '{{ ci_user }}' AND "type" = 'SERVICE' AND "owner" = 'ACCOUNTADMIN'
     AND "comment" = '{{ marker }} release' AND "disabled"::BOOLEAN = FALSE
     AND "default_role" = '{{ owner }}' AND "default_warehouse" = '{{ warehouse }}'
     AND "has_password"::BOOLEAN = FALSE AND "has_rsa_public_key"::BOOLEAN = FALSE;
  IF (verified != 1) THEN RAISE invalid; END IF;
  SHOW USER WORKLOAD IDENTITY AUTHENTICATION METHODS FOR USER {{ ci_user }};
  shown := SQLID;
  SELECT COUNT(*), COUNT_IF("type" = 'AZURE' AND "status" = 'ACTIVE' AND "name" = 'DEFAULT'
           AND TRY_PARSE_JSON("additional_info"::VARCHAR):issuer::VARCHAR = '{{ issuer }}'
           AND TRY_PARSE_JSON("additional_info"::VARCHAR):subject::VARCHAR = '{{ principal }}')
    INTO :matched, :verified FROM TABLE(RESULT_SCAN(:shown));
  IF (matched != 1 OR COALESCE(verified, 0) != 1) THEN RAISE invalid; END IF;
  SHOW GRANTS TO USER {{ ci_user }};
  shown := SQLID;
  SELECT COUNT(*) INTO :matched FROM TABLE(RESULT_SCAN(:shown))
   WHERE "role" NOT IN ('{{ owner }}', '{{ caller }}', 'PUBLIC');
  IF (matched != 0) THEN RAISE invalid; END IF;

  GRANT ROLE {{ owner }} TO ROLE SYSADMIN;
  GRANT ROLE {{ caller }} TO ROLE SYSADMIN;
  GRANT USAGE ON DATABASE {{ db }} TO ROLE {{ owner }};
  GRANT USAGE ON DATABASE {{ db }} TO ROLE {{ caller }};
  GRANT USAGE ON SCHEMA {{ db }}.API TO ROLE {{ owner }};
  GRANT USAGE ON SCHEMA {{ db }}.API TO ROLE {{ caller }};
  GRANT CREATE DCM PROJECT, CREATE PROCEDURE, CREATE STAGE ON SCHEMA {{ db }}.API TO ROLE {{ owner }};
  GRANT USAGE ON WAREHOUSE {{ warehouse }} TO ROLE {{ owner }};
  GRANT USAGE ON WAREHOUSE {{ warehouse }} TO ROLE {{ caller }};
  GRANT DATABASE ROLE SNOWFLAKE.PYPI_REPOSITORY_USER TO ROLE {{ owner }};
  GRANT ROLE {{ owner }} TO USER {{ ci_user }};
  GRANT ROLE {{ caller }} TO USER {{ ci_user }};

  USE ROLE {{ owner }};
  CREATE DCM PROJECT IF NOT EXISTS {{ db }}.API.ADF_PROJECT COMMENT = '{{ marker }} project';
  SHOW DCM PROJECTS LIKE 'ADF_PROJECT' IN SCHEMA {{ db }}.API;
  shown := SQLID;
  SELECT COUNT(*) INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "name" = 'ADF_PROJECT' AND "owner" = '{{ owner }}' AND "comment" = '{{ marker }} project';
  IF (verified != 1) THEN RAISE invalid; END IF;
  RETURN '{{ db }}.API.ADF_PROJECT';
END;
$$;
