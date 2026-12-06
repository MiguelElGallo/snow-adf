"""Plan, apply and verify the Snowflake administrator's part of an installation."""

import json
import os
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

if __package__:
    from . import snowflake_deploy as snow
else:
    import snowflake_deploy as snow


HOSTS = {"login.microsoftonline.com:443", "management.azure.com:443"}
PHASES = ("foundation", "identity", "egress")
OBJECT_COLUMNS = '"name" AS NAME, "owner" AS OWNER, "comment" AS MARKER'
GRANT_COLUMNS = (
    '"privilege" AS PRIVILEGE, "granted_to" AS GRANTEE_TYPE, '
    '"grantee_name" AS GRANTEE, "grant_option"::BOOLEAN AS CAN_GRANT'
)


@dataclass(frozen=True)
class Change:
    """A proposed SQL statement and the bootstrap phase that owns it."""

    phase: str
    sql: str
    before: str = "absent"


def grants_on(kind, name):
    """Build the SHOW query used to inspect an object's direct grants."""
    return f"SHOW GRANTS ON {kind} {name} ->> SELECT {GRANT_COLUMNS} FROM $1"


def inventory(c, phases=PHASES):
    """Only request public metadata. Resolve parent objects before inspecting children."""
    db, owner, caller, user = c["db"], c["owner"], c["caller"], c["ci_user"]
    schema, eai = f"{db}.API", f"{db}_ADF_EGRESS"
    scope = f"IN SCHEMA {schema}"
    initial = [
        (
            "warehouse",
            snow.named_object("WAREHOUSES", c["warehouse"], '"name" AS NAME'),
        ),
        ("database", snow.named_object("DATABASES", db, OBJECT_COLUMNS)),
        ("owner", snow.named_object("ROLES", owner, OBJECT_COLUMNS)),
        ("caller", snow.named_object("ROLES", caller, OBJECT_COLUMNS)),
        (
            "user",
            snow.named_object(
                "USERS",
                user,
                OBJECT_COLUMNS + ', "type" AS TYPE, '
                '"disabled"::BOOLEAN AS DISABLED, "default_role" AS DEFAULT_ROLE, '
                '"default_warehouse" AS DEFAULT_WAREHOUSE, "has_password"::BOOLEAN AS HAS_PASSWORD, '
                '"has_rsa_public_key"::BOOLEAN AS HAS_KEY, "has_pat"::BOOLEAN AS HAS_PAT',
            ),
        ),
        (
            "integration",
            snow.named_object(
                "INTEGRATIONS",
                eai,
                '"name" AS NAME, "type" AS TYPE, '
                '"category" AS CATEGORY, "comment" AS MARKER',
            ),
        ),
    ]
    state = snow.observations(
        c,
        [entry for entry in initial if entry[0] != "integration" or "egress" in phases],
    )
    if not state["warehouse"]:
        raise ValueError(
            f"The existing warehouse {c['warehouse']} is missing or inaccessible."
        )
    further = []
    if state["database"]:
        further.append(("database_grants", grants_on("DATABASE", db)))
        further.append(("database_future", future_product_grants("DATABASE", db, db)))
        further.append(
            (
                "schema",
                f"""SELECT SCHEMA_NAME AS NAME, SCHEMA_OWNER AS OWNER,
            COMMENT AS MARKER, IS_MANAGED_ACCESS AS MANAGED FROM {db}.INFORMATION_SCHEMA.SCHEMATA
            WHERE CATALOG_NAME = '{db}' AND SCHEMA_NAME = 'API'""",
            )
        )
    for key in ("owner", "caller"):
        if state[key]:
            role = c[key]
            further.extend(
                [
                    (key + "_grants", snow.role_grants(role)[1]),
                    (
                        key + "_recipients",
                        f"""SHOW GRANTS OF ROLE {role}
                    ->> SELECT "granted_to" AS KIND, "grantee_name" AS NAME FROM $1""",
                    ),
                    (
                        key + "_future",
                        f"SHOW FUTURE GRANTS TO ROLE {role} ->> SELECT COUNT(*) AS TOTAL FROM $1",
                    ),
                ]
            )
    if state["user"]:
        user_roles, user_wif = snow.user_checks(user)
        further.extend([("user_roles", user_roles[1]), ("user_wif", user_wif[1])])
    if state.get("integration"):
        further.extend(
            [
                ("integration_grants", grants_on("INTEGRATION", eai)),
                (
                    "integration_settings",
                    f"""DESC INTEGRATION {eai}
                ->> SELECT "property" AS PROPERTY, "property_value" AS VALUE FROM $1
                WHERE "property" IN ('ENABLED','ALLOWED_NETWORK_RULES','ALLOWED_AUTHENTICATION_SECRETS','ALLOWED_API_AUTHENTICATION_INTEGRATIONS')""",
                ),
            ]
        )
    state.update(snow.observations(c, further))
    if not state.get("schema"):
        return state
    children = [
        (
            "project",
            snow.named_object("DCM PROJECTS", "ADF_PROJECT", OBJECT_COLUMNS, scope),
        ),
        (
            "secret",
            snow.named_object(
                "SECRETS",
                "ADF_IDENTITY",
                OBJECT_COLUMNS + ', "secret_type" AS TYPE',
                scope,
            ),
        ),
        (
            "rule",
            snow.named_object(
                "NETWORK RULES",
                "ADF_HOSTS",
                OBJECT_COLUMNS + ', "mode" AS MODE, "type" AS TYPE',
                scope,
            ),
        ),
        (
            "procedures",
            f"""SHOW PROCEDURES IN SCHEMA {schema}
            ->> SELECT SPLIT_PART("arguments", ' RETURN ', 1) AS SIGNATURE FROM $1
            WHERE "name" IN ('ADF_REQUEST', 'TRIGGER_PIPELINE', 'GET_PIPELINE_RUN')""",
        ),
    ]
    required_phase = {"secret": "identity", "rule": "egress"}
    state.update(
        snow.observations(
            c,
            [
                entry
                for entry in children
                if required_phase.get(entry[0], "foundation") in phases
            ],
        )
    )
    details = []
    details.extend(
        [
            ("schema_grants", grants_on("SCHEMA", schema)),
            ("schema_future", future_product_grants("SCHEMA", schema, db)),
        ]
    )
    if state["project"]:
        details.append(
            ("project_grants", grants_on("DCM PROJECT", schema + ".ADF_PROJECT"))
        )
    if (
        state.get("secret")
        and state["secret"][0].get("TYPE") == "WORKLOAD_IDENTITY_FEDERATION"
    ):
        details.extend(
            [
                (
                    "trust",
                    f"""DESC SECRET {schema}.ADF_IDENTITY
                ->> SELECT "workload_identity_federation_issuer" AS ISSUER,
                "workload_identity_federation_subject" AS SUBJECT FROM $1""",
                ),
                ("secret_grants", grants_on("SECRET", schema + ".ADF_IDENTITY")),
            ]
        )
    if state.get("rule") and state["rule"][0].get("TYPE") == "HOST_PORT":
        details.extend(
            [
                (
                    "hosts",
                    f'DESC NETWORK RULE {schema}.ADF_HOSTS ->> SELECT "value_list" AS HOSTS FROM $1',
                ),
                (
                    "bindings",
                    f"""SELECT CONTAINER_NAME, CONTAINER_TYPE, ACTION_TYPE, NETWORK_RULE_NAME
                FROM TABLE({db}.INFORMATION_SCHEMA.NETWORK_RULE_REFERENCES(
                    NETWORK_RULE_NAME => '{schema}.ADF_HOSTS'))""",
                ),
                ("rule_grants", grants_on("NETWORK RULE", schema + ".ADF_HOSTS")),
            ]
        )
    for proc in state["procedures"]:
        signature = proc["SIGNATURE"].replace(" ", "")
        if signature not in {*snow.PUBLIC_SIGNATURES, snow.PRIVATE_SIGNATURE}:
            raise ValueError(f"Unexpected procedure overload in {schema}: {signature}")
        details.append((signature, grants_on("PROCEDURE", f"{schema}.{signature}")))
    state.update(snow.observations(c, details))
    return state


def exactly(rows, expected, label):
    """Require exactly one inventory row matching every expected field."""
    if len(rows) != 1 or any(rows[0].get(k) != v for k, v in expected.items()):
        raise ValueError(
            f"Unexpected {label}. Review its identity, ownership and configuration before continuing."
        )


def future_product_grants(kind, name, db):
    """Build the query for future grants that could affect objects in the product schema."""
    return f"""SHOW FUTURE GRANTS IN {kind} {name}
        ->> SELECT "privilege" AS PRIVILEGE, "grant_on" AS KIND, "grantee_name" AS GRANTEE FROM $1
        WHERE REPLACE("grant_on", '_', ' ') IN ('PROCEDURE', 'SECRET', 'NETWORK RULE', 'DCM PROJECT')
        AND (SPLIT_PART("name", '.<', 1) IN ('{db}', '{db}.API'))"""


def grant_scope(rows, required_owner, allowed, label):
    """Check object ownership and reject direct privileges outside the allowed grants."""
    owners = {
        (row["GRANTEE_TYPE"], row["GRANTEE"])
        for row in rows
        if row["PRIVILEGE"] == "OWNERSHIP"
    }
    if owners != {("ROLE", required_owner)}:
        raise ValueError(f"Unexpected ownership of {label}.")
    for row in rows:
        if row["PRIVILEGE"] == "OWNERSHIP":
            continue
        if (
            row["GRANTEE_TYPE"] != "ROLE"
            or (row["PRIVILEGE"], row["GRANTEE"]) not in allowed
            or row["CAN_GRANT"]
        ):
            raise ValueError(f"Unexpected direct grant on {label}: {row}")


def values(raw):
    """Snowflake DESC returns either JSON lists or comma-separated property values."""
    if isinstance(raw, list):
        return set(raw)
    if not isinstance(raw, str):
        raise TypeError("Snowflake returned an unreadable property value.")
    if raw.startswith("["):
        items = json.loads(raw)
        if not isinstance(items, list) or not all(
            isinstance(item, str) for item in items
        ):
            raise ValueError("Snowflake returned an unreadable property list.")
        return set(items)
    return {item.strip() for item in raw.split(",") if item.strip()}


def product_grants(c, key):
    """Return the base grants expected for the caller or deployment role."""
    db, schema = c["db"], c["db"] + ".API"
    common = {
        ("USAGE", "WAREHOUSE", c["warehouse"]),
        ("USAGE", "DATABASE", db),
        ("USAGE", "SCHEMA", schema),
    }
    if key == "caller":
        return common
    return common | {
        ("CREATE DCM PROJECT", "SCHEMA", schema),
        ("CREATE PROCEDURE", "SCHEMA", schema),
        ("CREATE STAGE", "SCHEMA", schema),
        ("USAGE", "DATABASE_ROLE", "SNOWFLAKE.PYPI_REPOSITORY_USER"),
    }


def plan_object(changes, state, key, phase, expected, sql):
    """Validate an existing object's metadata or append its creation to the phase plan."""
    if state.get(key):
        exactly(state[key], expected, key)
    else:
        changes.append(Change(phase, sql))


def plan_foundation(c, state, tenant, principal):
    """Plan missing database, roles, service user and deployment project from the inventory."""
    db, owner, caller, user, marker = (
        c["db"],
        c["owner"],
        c["caller"],
        c["ci_user"],
        c["marker"],
    )
    schema, project, secret = (
        f"{db}.API",
        f"{db}.API.ADF_PROJECT",
        f"{db}.API.ADF_IDENTITY",
    )
    eai = f"{db}_ADF_EGRESS"
    issuer = f"https://login.microsoftonline.com/{tenant}/v2.0"
    changes = []
    for key in ("owner", "caller"):
        plan_object(
            changes,
            state,
            key,
            "foundation",
            {"NAME": c[key], "OWNER": "ACCOUNTADMIN", "MARKER": f"{marker} {key}"},
            f"CREATE ROLE {c[key]} COMMENT = '{marker} {key}'",
        )
    plan_object(
        changes,
        state,
        "database",
        "foundation",
        {"NAME": db, "OWNER": "ACCOUNTADMIN", "MARKER": f"{marker} database"},
        f"CREATE DATABASE {db} COMMENT = '{marker} database'",
    )
    plan_object(
        changes,
        state,
        "schema",
        "foundation",
        {
            "NAME": "API",
            "OWNER": "ACCOUNTADMIN",
            "MARKER": f"{marker} schema",
            "MANAGED": "NO",
        },
        f"CREATE SCHEMA {schema} COMMENT = '{marker} schema'",
    )
    plan_object(
        changes,
        state,
        "user",
        "foundation",
        {
            "NAME": user,
            "OWNER": "ACCOUNTADMIN",
            "TYPE": "SERVICE",
            "MARKER": f"{marker} release",
            "DISABLED": False,
            "DEFAULT_ROLE": owner,
            "DEFAULT_WAREHOUSE": c["warehouse"],
            "HAS_PASSWORD": False,
            "HAS_KEY": False,
            "HAS_PAT": False,
        },
        f"CREATE USER {user} TYPE=SERVICE DEFAULT_ROLE={owner} DEFAULT_WAREHOUSE={c['warehouse']} "
        f"COMMENT='{marker} release' WORKLOAD_IDENTITY=(TYPE=AZURE ISSUER='{issuer}' SUBJECT='{principal}')",
    )
    for key, name, kind in (("database", db, "DATABASE"), ("schema", schema, "SCHEMA")):
        if state.get(key):
            expected = {
                (priv, c[role])
                for role in ("owner", "caller")
                for priv, object_kind, object_name in product_grants(c, role)
                if kind == object_kind and name == object_name
            }
            grant_scope(state[key + "_grants"], "ACCOUNTADMIN", expected, name)
            if state[key + "_future"]:
                raise ValueError(
                    f"Unexpected future privileges on product objects in {name}: {state[key + '_future']}"
                )
    if state.get("user"):
        exactly(
            state["user_wif"],
            {
                "METHOD": "DEFAULT",
                "TYPE": "AZURE",
                "STATUS": "ACTIVE",
                "ISSUER": issuer,
                "SUBJECT": principal,
            },
            "CI workload identity",
        )
        if {row["ROLE_NAME"] for row in state["user_roles"]} - {
            owner,
            caller,
            "PUBLIC",
        }:
            raise ValueError(
                f"Unexpected role or direct privilege assigned to service user {user}."
            )

    for key in ("owner", "caller"):
        role = c[key]
        required = product_grants(c, key)
        optional = {
            ("USAGE", "PROCEDURE", f"{schema}.{s}") for s in snow.PUBLIC_SIGNATURES
        }
        if key == "owner":
            optional = {
                ("OWNERSHIP", "DCM PROJECT", project),
                ("USAGE", "SECRET", secret),
                ("USAGE", "INTEGRATION", eai),
                *(
                    ("OWNERSHIP", "PROCEDURE", f"{schema}.{s}")
                    for s in {*snow.PUBLIC_SIGNATURES, snow.PRIVATE_SIGNATURE}
                ),
            }
        existing = set()
        for row in state.get(key + "_grants", []):
            item = (
                row["PRIVILEGE"],
                row["OBJECT_TYPE"],
                row["OBJECT_NAME"].replace(" ", "")
                if row["OBJECT_TYPE"] == "PROCEDURE"
                else row["OBJECT_NAME"],
            )
            if item not in required | optional or (
                str(row["CAN_GRANT"]).lower() != "false" and item[0] != "OWNERSHIP"
            ):
                raise ValueError(f"Unexpected direct grant to {role}: {row}")
            existing.add(item)
        if state.get(key):
            exactly(state[key + "_future"], {"TOTAL": 0}, f"future grants to {role}")
        members = {(r["KIND"], r["NAME"]) for r in state.get(key + "_recipients", [])}
        # Application roles can inherit the caller role through the customer's access process.
        if ("ROLE", "PUBLIC") in members or any(
            kind not in {"ROLE", "USER"} for kind, _ in members
        ):
            raise ValueError(
                f"Unexpected public or non-role/user recipient of {role}: {members}"
            )
        if key == "owner" and members - {("ROLE", "SYSADMIN"), ("USER", user)}:
            raise ValueError(
                f"Unexpected recipient of the deployment role {role}: {members}"
            )
        for kind, name in (("ROLE", "SYSADMIN"), ("USER", user)):
            if kind == "USER" and state.get("user"):
                assigned = {row["ROLE_NAME"] for row in state["user_roles"]}
                if ((kind, name) in members) != (role in assigned):
                    raise ValueError(
                        f"User and role membership inventories disagree on {role} and {name}."
                    )
            if (kind, name) not in members:
                changes.append(
                    Change("foundation", f"GRANT ROLE {role} TO {kind} {name}")
                )
        for privilege, kind, name in sorted(required - existing):
            sql = (
                f"GRANT DATABASE ROLE {name} TO ROLE {role}"
                if kind == "DATABASE_ROLE"
                else f"GRANT {privilege} ON {kind} {name} TO ROLE {role}"
            )
            changes.append(Change("foundation", sql))

    plan_object(
        changes,
        state,
        "project",
        "foundation",
        {"NAME": "ADF_PROJECT", "OWNER": owner, "MARKER": f"{marker} project"},
        f"USE ROLE {owner};\nCREATE DCM PROJECT {project} COMMENT='{marker} project';\nUSE ROLE ACCOUNTADMIN",
    )
    if state.get("project"):
        grant_scope(state["project_grants"], owner, set(), project)
    for proc in state.get("procedures", []):
        signature = proc["SIGNATURE"].replace(" ", "")
        allowed = {("USAGE", caller)} if signature in snow.PUBLIC_SIGNATURES else set()
        grant_scope(state[signature], owner, allowed, f"{schema}.{signature}")
    return changes


def plan_identity(c, state):
    """Plan the outbound WIF secret and access to it while preserving its existing subject."""
    owner, marker, secret = c["owner"], c["marker"], c["db"] + ".API.ADF_IDENTITY"
    changes = []
    plan_object(
        changes,
        state,
        "secret",
        "identity",
        {
            "NAME": "ADF_IDENTITY",
            "OWNER": "ACCOUNTADMIN",
            "MARKER": f"{marker} outbound identity",
            "TYPE": "WORKLOAD_IDENTITY_FEDERATION",
        },
        f"CREATE SECRET {secret} TYPE=WORKLOAD_IDENTITY_FEDERATION COMMENT='{marker} outbound identity'",
    )
    if state.get("secret"):
        grant_scope(state["secret_grants"], "ACCOUNTADMIN", {("USAGE", owner)}, secret)
        trust = state["trust"]
        if (
            len(trust) != 1
            or not isinstance(trust[0].get("SUBJECT"), str)
            or not trust[0]["SUBJECT"].strip()
        ):
            raise ValueError(f"Missing federation subject for {secret}.")
        url = urlsplit(trust[0].get("ISSUER") or "")
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError(f"Invalid public federation issuer for {secret}.")

    return changes


def plan_egress(c, state):
    """Plan the network rule, external access integration and grants for the Azure endpoints."""
    owner, marker, db = c["owner"], c["marker"], c["db"]
    rule, eai, secret = (
        f"{db}.API.ADF_HOSTS",
        f"{db}_ADF_EGRESS",
        f"{db}.API.ADF_IDENTITY",
    )
    changes = []
    host_list = ",".join(repr(host) for host in sorted(HOSTS))
    plan_object(
        changes,
        state,
        "rule",
        "egress",
        {
            "NAME": "ADF_HOSTS",
            "OWNER": "ACCOUNTADMIN",
            "MARKER": f"{marker} hosts",
            "TYPE": "HOST_PORT",
            "MODE": "EGRESS",
        },
        f"CREATE NETWORK RULE {rule} MODE=EGRESS TYPE=HOST_PORT VALUE_LIST=({host_list}) COMMENT='{marker} hosts'",
    )
    expected_binding = {
        "CONTAINER_NAME": eai,
        "CONTAINER_TYPE": "INTEGRATION",
        "ACTION_TYPE": "ALLOW",
        "NETWORK_RULE_NAME": rule,
    }
    if state.get("rule"):
        grant_scope(state["rule_grants"], "ACCOUNTADMIN", set(), rule)
        if any(row != expected_binding for row in state["bindings"]):
            raise ValueError(
                f"Network rule {rule} has a different or shared binding: {state['bindings']}"
            )
        if len(state["hosts"]) != 1:
            raise ValueError(f"Incomplete network rule description for {rule}.")
        hosts = values(state["hosts"][0]["HOSTS"])
        if hosts != HOSTS:
            changes.append(
                Change(
                    "egress",
                    f"ALTER NETWORK RULE {rule} SET VALUE_LIST=({host_list})",
                    repr(sorted(hosts)),
                )
            )
    plan_object(
        changes,
        state,
        "integration",
        "egress",
        {
            "NAME": eai,
            "TYPE": "EXTERNAL_ACCESS",
            "CATEGORY": "EXTERNAL_ACCESS",
            "MARKER": f"{marker} egress",
        },
        f"CREATE EXTERNAL ACCESS INTEGRATION {eai} ALLOWED_NETWORK_RULES=({rule}) ENABLED=TRUE COMMENT='{marker} egress'",
    )
    if state.get("integration"):
        grant_scope(
            state["integration_grants"], "ACCOUNTADMIN", {("USAGE", owner)}, eai
        )
        settings = {
            row["PROPERTY"]: row["VALUE"] for row in state["integration_settings"]
        }
        desired = {
            "ALLOWED_API_AUTHENTICATION_INTEGRATIONS": set(),
            "ALLOWED_AUTHENTICATION_SECRETS": set(),
            "ALLOWED_NETWORK_RULES": {rule},
            "ENABLED": {"true"},
        }
        if settings.keys() != desired.keys() or len(
            state["integration_settings"]
        ) != len(desired):
            raise ValueError(
                f"Incomplete external access integration description for {eai}."
            )
        for key, expected in desired.items():
            actual = values(settings[key])
            if key == "ENABLED":
                actual = {value.lower() for value in actual}
            if actual != expected:
                target = {"ENABLED": "TRUE", "ALLOWED_NETWORK_RULES": f"({rule})"}.get(
                    key, "NONE"
                )
                changes.append(
                    Change(
                        "egress",
                        f"ALTER EXTERNAL ACCESS INTEGRATION {eai} SET {key}={target}",
                        repr(sorted(actual)),
                    )
                )
        if (
            state.get("rule")
            and values(settings["ALLOWED_NETWORK_RULES"]) == {rule}
            and state["bindings"] != [expected_binding]
        ):
            raise ValueError(
                f"The integration and reverse network rule inventories disagree on {rule}."
            )
    for key, kind, name in (
        ("integration", "INTEGRATION", eai),
        ("secret", "SECRET", secret),
    ):
        if not any(
            row["PRIVILEGE"] == "USAGE" and row["GRANTEE"] == owner
            for row in state.get(key + "_grants", [])
        ):
            changes.append(
                Change("egress", f"GRANT USAGE ON {kind} {name} TO ROLE {owner}")
            )
    return changes


def evaluate(c, state, tenant, principal, phases=PHASES):
    """Reject foreign state before building an ordered list of individually approvable SQL changes."""
    changes = plan_foundation(c, state, tenant, principal)
    if "identity" in phases:
        changes.extend(plan_identity(c, state))
    if "egress" in phases:
        changes.extend(plan_egress(c, state))
    return changes


def guarded_sql(c, change):
    """Wrap an approved change in a server-side check of the target account and active role."""
    account = c["account"].replace("'", "''")
    return f"""EXECUTE IMMEDIATE $$
DECLARE
  wrong_context EXCEPTION (-20305, 'Snow ADF requires the selected account and active ACCOUNTADMIN role.');
BEGIN
  IF (CURRENT_ROLE() <> 'ACCOUNTADMIN' OR
      CURRENT_ORGANIZATION_NAME() || '-' || CURRENT_ACCOUNT_NAME() <> '{account}') THEN
    RAISE wrong_context;
  END IF;
  {change.sql};
  RETURN 'Applied';
END;
$$;"""


def snapshot(state):
    """Make independently ordered SHOW result sets comparable across an approval."""
    return {
        key: sorted(json.dumps(row, sort_keys=True) for row in rows)
        for key, rows in state.items()
    }


def run(config, tenant_id, ci_principal_id, *, mode, phase="all", confirm=None):
    """Use only the named local Snowflake connection and public Azure identity handoff."""
    if mode not in {"plan", "apply", "verify"} or phase not in (*PHASES, "all"):
        raise ValueError("Choose plan, apply or verify and a valid Snowflake phase.")
    tenant, principal = str(UUID(tenant_id)), str(UUID(ci_principal_id))
    db = snow.identifier(config["db"], "SNOWFLAKE_DATABASE")
    wh = snow.identifier(config["warehouse"], "SNOWFLAKE_WAREHOUSE")
    if (
        config["db"],
        config["owner"],
        config["caller"],
        config["ci_user"],
        config["marker"],
    ) != (db, db + "_OWNER", db + "_CALLER", db + "_CI", "snow-adf/" + db):
        raise ValueError(
            "The administrative object names must match the selected installation database."
        )
    if not (
        config.get("connection")
        or os.environ.get("SNOW_ADF_ADMIN_CONNECTION")
        or os.environ.get("SNOW_ADF_ADMIN_CLI")
    ):
        raise ValueError("Select the Snowflake administrator's named --connection.")
    c = {**config, "admin_warehouse": wh}
    snow.verify(c, admin=True)
    phases = PHASES if phase == "all" else (phase,)

    inspected = PHASES if phase == "all" else PHASES[: PHASES.index(phase) + 1]

    def inspect():
        state = inventory(c, inspected)
        changes = evaluate(c, state, tenant, principal, inspected)
        return state, changes

    def check_capability():
        report = snow.query(
            c,
            snow.egress_plan(db),
            admin=True,
            purpose="Check external access support with an inline DCM plan.",
        )
        snow.check_egress_plan(report)

    state, changes = inspect()
    pending = [ch for ch in changes if ch.phase in phases]
    ready = {
        p: p in inspected and not any(ch.phase == p for ch in changes) for p in PHASES
    }
    missing = (phase in {"identity", "egress"} and not ready["foundation"]) or (
        phase == "egress" and not ready["identity"]
    )
    capability = False
    print(f"Snowflake {mode} on {c['account']}, {db}.API, using {wh}.")
    for ch in pending:
        snow.announce(
            "PROPOSED CHANGE", f"{ch.phase}; observed {ch.before}", ch.sql + ";"
        )
    if missing:
        message = "Complete and verify the Snowflake foundation before identity, and the identity before egress."
        if mode != "plan":
            raise ValueError(message)
        print(message)
    if mode == "verify" and pending:
        raise ValueError(
            f"{len(pending)} outstanding Snowflake changes for {phase}; run plan to review them."
        )
    if mode == "apply":
        while pending:
            change = pending[0]
            if change.phase == "egress" and not capability:
                check_capability()
                capability = True
            statement = guarded_sql(c, change)
            snow.announce(
                "APPROVAL",
                f"{c['account']} using ACCOUNTADMIN; observed {change.before}",
                statement,
            )
            prompt = f"Apply this {change.phase} change on {c['account']}/{db}.API?"
            agreed = (
                confirm(prompt)
                if confirm is not None
                else input(prompt + " [y/N] ").strip().lower() == "y"
            )
            if not agreed:
                raise ValueError(
                    "Snowflake change declined. Previously verified steps can be resumed with a new plan."
                )
            # A user may leave the approval prompt open while another operator acts.
            current, approved = inspect()
            if approved != changes or snapshot(current) != snapshot(state):
                raise ValueError(
                    "Snowflake state changed during approval. Review the current plan."
                )
            snow.query(c, statement, admin=True, action="CHANGE", purpose=change.phase)
            previous, old_trust = changes, state.get("trust")
            state, changes = inspect()
            after = [ch for ch in changes if ch.phase in phases]
            if (
                change in after
                or any(ch not in previous for ch in changes)
                or (old_trust and state.get("trust") != old_trust)
            ):
                raise ValueError(
                    "Snowflake post-change verification differed from the approved plan. Review the current state."
                )
            pending = after
    if "egress" in phases and state.get("schema") and not capability:
        check_capability()
        capability = True
    elif "egress" in phases and not state.get("schema"):
        print(
            "External access capability can be checked after the installation schema exists."
        )
    ready = {
        p: p in inspected and not any(ch.phase == p for ch in changes) for p in PHASES
    }
    trust = state.get("trust") or [{}]
    result = {
        "account": c["account"],
        "database": db,
        "schema": "API",
        "tenantId": tenant,
        "ciPrincipalId": principal,
        "projectName": f"{db}.API.ADF_PROJECT",
        "projectOwner": c["owner"],
        "secretName": f"{db}.API.ADF_IDENTITY",
        "issuer": trust[0].get("ISSUER"),
        "subject": trust[0].get("SUBJECT"),
        "foundationReady": ready["foundation"],
        "identityReady": ready["foundation"] and ready["identity"],
        "egressReady": all(ready.values()) and capability,
    }
    if not pending and not missing:
        print(
            f"Verified {phase} in {c['account']}/{db}.API. No outstanding changes in this phase."
        )
    return result
