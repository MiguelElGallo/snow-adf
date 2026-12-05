EXECUTE IMMEDIATE $$
DECLARE
  invalid EXCEPTION (-20304, 'The Snow ADF egress rule or integration name is already in use for another purpose.');
  verified INTEGER;
  shown VARCHAR;
BEGIN
  -- Change if missing. Allow outbound HTTPS to the Entra token endpoint and Azure Resource Manager.
  CREATE NETWORK RULE IF NOT EXISTS {{ db }}.API.ADF_HOSTS
    MODE = EGRESS TYPE = HOST_PORT
    VALUE_LIST = ('login.microsoftonline.com:443', 'management.azure.com:443')
    COMMENT = '{{ marker }} hosts';
  -- Read only. Verify the rule's owner, purpose and egress mode before reconciling its hosts.
  SHOW NETWORK RULES LIKE 'ADF_HOSTS' IN SCHEMA {{ db }}.API;
  shown := SQLID;
  SELECT COUNT(*) INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "name" = 'ADF_HOSTS' AND "type" = 'HOST_PORT' AND "mode" = 'EGRESS'
     AND "owner" = 'ACCOUNTADMIN' AND "comment" = '{{ marker }} hosts';
  IF (verified != 1) THEN RAISE invalid; END IF;
  -- Change. Replace the host allowlist with the two required Azure HTTPS destinations.
  ALTER NETWORK RULE {{ db }}.API.ADF_HOSTS SET
    VALUE_LIST = ('login.microsoftonline.com:443', 'management.azure.com:443');

  -- Change if missing. Connect the host allowlist and stable WIF secret to procedure external access.
  CREATE EXTERNAL ACCESS INTEGRATION IF NOT EXISTS {{ db }}_ADF_EGRESS
    ALLOWED_NETWORK_RULES = ({{ db }}.API.ADF_HOSTS)
    ALLOWED_AUTHENTICATION_SECRETS = ({{ db }}.API.ADF_IDENTITY)
    ENABLED = TRUE COMMENT = '{{ marker }} egress';
  -- Read only. Verify the integration name and purpose before reconciling its bindings.
  SHOW INTEGRATIONS LIKE '{{ db }}_ADF_EGRESS';
  shown := SQLID;
  SELECT COUNT(*) INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "name" = '{{ db }}_ADF_EGRESS' AND "comment" = '{{ marker }} egress';
  IF (verified != 1) THEN RAISE invalid; END IF;
  -- Change. Enable the integration with the single WIF secret and the verified network rule.
  ALTER EXTERNAL ACCESS INTEGRATION {{ db }}_ADF_EGRESS SET
    ALLOWED_NETWORK_RULES = ({{ db }}.API.ADF_HOSTS)
    ALLOWED_AUTHENTICATION_SECRETS = ({{ db }}.API.ADF_IDENTITY)
    ALLOWED_API_AUTHENTICATION_INTEGRATIONS = NONE
    ENABLED = TRUE;
  -- Grant. The procedure owner binds the WIF credential with READ and uses it to issue tokens with USAGE.
  GRANT USAGE ON INTEGRATION {{ db }}_ADF_EGRESS TO ROLE {{ owner }};
  GRANT READ, USAGE ON SECRET {{ db }}.API.ADF_IDENTITY TO ROLE {{ owner }};
  -- Read only. Verify each grant on the exact secret before the caller starts using the procedures.
  SHOW GRANTS ON SECRET {{ db }}.API.ADF_IDENTITY;
  shown := SQLID;
  SELECT COUNT(DISTINCT "privilege") INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "grantee_name" = '{{ owner }}' AND "privilege" IN ('READ', 'USAGE');
  IF (verified != 2) THEN RAISE invalid; END IF;
  RETURN 'Verified egress, secret binding and deployment role grants';
END;
$$;
