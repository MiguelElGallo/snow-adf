EXECUTE IMMEDIATE $$
DECLARE
  invalid EXCEPTION (-20303, 'The outbound identity name exists with unexpected ownership, type or purpose.');
  verified INTEGER;
  shown VARCHAR;
BEGIN
  CREATE SECRET IF NOT EXISTS {{ db }}.API.ADF_IDENTITY
    TYPE = WORKLOAD_IDENTITY_FEDERATION COMMENT = '{{ marker }} outbound identity';
  SHOW SECRETS LIKE 'ADF_IDENTITY' IN SCHEMA {{ db }}.API;
  shown := SQLID;
  SELECT COUNT(*) INTO :verified FROM TABLE(RESULT_SCAN(:shown))
   WHERE "name" = 'ADF_IDENTITY' AND "secret_type" = 'WORKLOAD_IDENTITY_FEDERATION'
     AND "owner" = 'ACCOUNTADMIN' AND "comment" = '{{ marker }} outbound identity';
  IF (verified != 1) THEN RAISE invalid; END IF;
  RETURN 'Verified outbound identity';
END;
$$;
