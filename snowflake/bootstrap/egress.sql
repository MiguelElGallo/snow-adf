EXECUTE IMMEDIATE $$
DECLARE
  invalid EXCEPTION (-20304, 'The Snow ADF egress rule or integration name is already in use for another purpose.');
  verified INTEGER;
  shown VARCHAR;
BEGIN
  CREATE NETWORK RULE IF NOT EXISTS {{ db }}.API.ADF_HOSTS
    MODE = EGRESS TYPE = HOST_PORT
    VALUE_LIST = ('login.microsoftonline.com:443', 'management.azure.com:443')
    COMMENT = '{{ marker }} hosts';
  SHOW NETWORK RULES LIKE 'ADF_HOSTS' IN SCHEMA {{ db }}.API;
  shown := SQLID;
  SELECT COUNT(*) INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "name" = 'ADF_HOSTS' AND "type" = 'HOST_PORT' AND "mode" = 'EGRESS'
     AND "owner" = 'ACCOUNTADMIN' AND "comment" = '{{ marker }} hosts';
  IF (verified != 1) THEN RAISE invalid; END IF;
  ALTER NETWORK RULE {{ db }}.API.ADF_HOSTS SET
    VALUE_LIST = ('login.microsoftonline.com:443', 'management.azure.com:443');

  CREATE EXTERNAL ACCESS INTEGRATION IF NOT EXISTS {{ db }}_ADF_EGRESS
    ALLOWED_NETWORK_RULES = ({{ db }}.API.ADF_HOSTS)
    ALLOWED_AUTHENTICATION_SECRETS = ({{ db }}.API.ADF_IDENTITY)
    ENABLED = TRUE COMMENT = '{{ marker }} egress';
  SHOW INTEGRATIONS LIKE '{{ db }}_ADF_EGRESS';
  shown := SQLID;
  SELECT COUNT(*) INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "name" = '{{ db }}_ADF_EGRESS' AND "comment" = '{{ marker }} egress';
  IF (verified != 1) THEN RAISE invalid; END IF;
  ALTER EXTERNAL ACCESS INTEGRATION {{ db }}_ADF_EGRESS SET
    ALLOWED_NETWORK_RULES = ({{ db }}.API.ADF_HOSTS)
    ALLOWED_AUTHENTICATION_SECRETS = ({{ db }}.API.ADF_IDENTITY)
    ALLOWED_API_AUTHENTICATION_INTEGRATIONS = NONE
    ENABLED = TRUE;
  GRANT USAGE ON INTEGRATION {{ db }}_ADF_EGRESS TO ROLE {{ owner }};
  GRANT READ ON SECRET {{ db }}.API.ADF_IDENTITY TO ROLE {{ owner }};
  RETURN 'Verified egress, secret binding and deployment role grants';
END;
$$;
