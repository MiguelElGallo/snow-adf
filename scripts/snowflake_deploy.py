"""Bootstrap Snowflake on the administrative agent and release through Azure WIF."""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from string import Template
from textwrap import dedent
from uuid import UUID

SOURCE = Path(__file__).resolve().parents[1] / "snowflake"
PUBLIC_SIGNATURES = {
    "TRIGGER_PIPELINE(VARCHAR,VARCHAR,VARCHAR,VARCHAR,OBJECT)",
    "GET_PIPELINE_RUN(VARCHAR,VARCHAR,VARCHAR,VARCHAR)",
}
PRIVATE_SIGNATURE = (
    "ADF_REQUEST(VARCHAR,VARCHAR,VARCHAR,VARCHAR,VARCHAR,VARCHAR,OBJECT)"
)
PURPOSES = {
    "foundation": "Create or verify the release identity, role grants and DCM project.",
    "identity": "Create or verify the stable Snowflake identity used for the Entra exchange.",
    "egress": "Bind outbound access to the two Azure HTTPS hosts and grant access to the procedure owner.",
}


def setting(name):
    value = os.environ.get(name, "").strip()
    if not value or value.startswith("$("):
        raise ValueError(f"Configure {name}.")
    return value


def identifier(value, name):
    value = value.upper()
    if not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,239}", value):
        raise ValueError(f"{name} must be an unquoted Snowflake identifier.")
    return value


def configuration():
    db = identifier(
        os.environ.get("SNOWFLAKE_DATABASE", "SNOW_ADF"), "SNOWFLAKE_DATABASE"
    )
    return {
        "account": setting("SNOWFLAKE_ACCOUNT").upper(),
        "db": db,
        "owner": db + "_OWNER",
        "caller": db + "_CALLER",
        "ci_user": db + "_CI",
        "warehouse": identifier(setting("SNOWFLAKE_WAREHOUSE"), "SNOWFLAKE_WAREHOUSE"),
        "marker": "snow-adf/" + db,
    }


def execute(command, *, sql=None, cwd=None, env=None):
    result = subprocess.run(
        command,
        input=sql,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=env,
        check=False,
    )
    if result.returncode:
        # All SQL sent by this tool is credential-free. Azure assertions stay in
        # the driver's managed token file; never stringify the child environment.
        diagnostic = (result.stderr or result.stdout).strip()
        if "509009" in diagnostic:
            raise RuntimeError(
                "Snowflake 509009: external access is not supported on this trial account. "
                "The foundation and outbound identity can be retained. Use a paid account "
                "with external access and rerun egress before deploying the procedures."
            )
        # Identity providers may include an assertion in a diagnostic. The
        # administrative log only needs the error text and provider query ID.
        diagnostic = re.sub(
            r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b",
            "[redacted JWT]",
            diagnostic,
        )
        diagnostic = re.sub(
            r"(?i)\bBearer\s+[^\s,;\"]+", "Bearer [redacted]", diagnostic
        )
        raise RuntimeError(diagnostic or f"Snowflake CLI exited {result.returncode}.")
    return result.stdout


def cli(config, admin):
    if admin:
        command = [os.environ.get("SNOW_ADF_ADMIN_CLI", "snow")]
        name = os.environ.get("SNOW_ADF_ADMIN_CONNECTION")
        connection = ["--connection", name] if name else []
    else:
        command = ["snow"]
        connection = [
            "-x",
            "--account",
            config["account"],
            "--user",
            config["ci_user"],
            "--role",
            config["owner"],
            "--warehouse",
            config["warehouse"],
            "--database",
            config["db"],
            "--schema",
            "API",
            "--authenticator",
            "WORKLOAD_IDENTITY",
            "--workload-identity-provider",
            "AZURE",
        ]
    return command, connection


def announce(action, purpose, content):
    print(f"[{action}] {purpose}\n{dedent(content).strip()}", flush=True)


def query(config, sql, *, admin, purpose, action="READ ONLY"):
    announce(action, purpose, sql)
    command, connection = cli(config, admin)
    raw = execute(
        [
            *command,
            "sql",
            "--stdin",
            "--format",
            "JSON",
            "--enable-templating",
            "NONE",
            *connection,
        ],
        sql=sql,
    )
    return json.loads(raw)


def verify(config, *, admin):
    rows = query(
        config,
        """
        SELECT CURRENT_ORGANIZATION_NAME() || '-' || CURRENT_ACCOUNT_NAME() AS ACCOUNT_NAME,
               CURRENT_USER() AS USER_NAME, CURRENT_ROLE() AS ROLE_NAME,
               CURRENT_WAREHOUSE() AS SESSION_WAREHOUSE
    """,
        admin=admin,
        purpose="Check the active Snowflake account, user, role and session warehouse.",
    )
    actual = rows[0]
    wanted_role = "ACCOUNTADMIN" if admin else config["owner"]
    if (
        actual["ACCOUNT_NAME"].upper() != config["account"]
        or actual["ROLE_NAME"] != wanted_role
    ):
        raise ValueError(f"Unexpected Snowflake account or role: {actual}")
    if not admin:
        if actual["USER_NAME"] != config["ci_user"]:
            raise ValueError(
                f"Unexpected Snowflake service user: {actual['USER_NAME']}"
            )
        rows = query(
            config,
            f"""
            SHOW DCM PROJECTS LIKE 'ADF_PROJECT' IN SCHEMA {config["db"]}.API
              ->> SELECT "owner" AS OWNER FROM $1 WHERE "name" = 'ADF_PROJECT'
        """,
            admin=False,
            purpose="Verify the WIF release role owns the registered DCM project.",
        )
        if rows != [{"OWNER": config["owner"]}]:
            raise ValueError(
                "The release role does not own the registered DCM project."
            )
    print(f"Verified Snowflake session {json.dumps(actual)}", flush=True)


def bootstrap_sql(command, values):
    template = (SOURCE / "bootstrap" / (command + ".sql")).read_text()
    # Only validated unquoted identifiers, canonical UUIDs and the derived marker
    # are interpolated into these trusted templates.
    return re.sub(r"\{\{ ([a-z_]+) \}\}", lambda match: values[match[1]], template)


def inbound(config, *, preview=False):
    def public_id(name):
        value = os.environ.get(name, "").strip()
        if preview and (not value or value.startswith("$(")):
            return f"<unresolved {name}>"
        return str(UUID(setting(name)))

    return {
        **config,
        "issuer": f"https://login.microsoftonline.com/{public_id('AZURE_TENANT_ID')}/v2.0",
        "principal": public_id("CI_PRINCIPAL_ID"),
    }


def observations(config, checks):
    """Run the labeled reads together, projecting only public configuration fields."""
    if not checks:
        return {}
    sql = "\n".join(
        f"-- {name}\n{dedent(statement).strip()};" for name, statement in checks
    )
    rows = query(
        config,
        sql,
        admin=True,
        purpose="Inspect the following Snowflake configuration and grants.",
    )
    if len(checks) == 1:
        rows = [rows]
    if len(rows) != len(checks):
        raise ValueError("Snowflake returned an incomplete administrative read-back.")
    results = {}
    for (name, _), result in zip(checks, rows, strict=True):
        results[name] = result
        print(
            f"{name} {json.dumps(result) if result else '(no matching rows)'}",
            flush=True,
        )
    return results


def role_grants(role):
    return (
        f"Direct grants to {role}.",
        f"""
        SHOW GRANTS TO ROLE {role}
          ->> SELECT "privilege" AS PRIVILEGE, "granted_on" AS OBJECT_TYPE,
                     "name" AS OBJECT_NAME, "grant_option" AS CAN_GRANT FROM $1
              ORDER BY OBJECT_TYPE, OBJECT_NAME, PRIVILEGE""",
    )


def user_checks(user):
    return [
        (
            f"Roles assigned to {user}.",
            f'SHOW GRANTS TO USER {user} ->> SELECT "role" AS ROLE_NAME FROM $1 ORDER BY ROLE_NAME',
        ),
        (
            f"Public workload identity binding for {user}.",
            f"""
            SHOW USER WORKLOAD IDENTITY AUTHENTICATION METHODS FOR USER {user}
              ->> SELECT "name" AS METHOD, "type" AS TYPE, "status" AS STATUS,
                         TRY_PARSE_JSON("additional_info"::VARCHAR):issuer::VARCHAR AS ISSUER,
                         TRY_PARSE_JSON("additional_info"::VARCHAR):subject::VARCHAR AS SUBJECT FROM $1""",
        ),
    ]


def egress_plan(db):
    return f"""
        EXECUTE DCM PLAN FROM BEGIN
          DEFINE NETWORK RULE {db}.API.ADF_HOSTS MODE=EGRESS TYPE=HOST_PORT
            VALUE_LIST=('login.microsoftonline.com:443','management.azure.com:443');
          DEFINE EXTERNAL ACCESS INTEGRATION {db}_ADF_EGRESS
            ALLOWED_NETWORK_RULES=({db}.API.ADF_HOSTS)
            ENABLED=TRUE;
        END;
    """


def check_egress_plan(rows):
    # Inline plans return a versioned changeset. Registered projects also
    # supply a status field in their output artifact.
    report = json.loads(rows[0]["result"])
    show_query_id(report, "Egress capability plan")
    if (
        report.get("metadata", {}).get("command") != "PLAN"
        or not isinstance(report.get("changeset"), list)
        or report.get("status", "SUCCESSFUL") != "SUCCESSFUL"
    ):
        raise ValueError(
            "Snowflake did not return a successful egress capability plan."
        )


def named_object(kind, name, columns, scope=""):
    # All arguments come from validated names or these fixed metadata queries.
    return f"""SHOW {kind} LIKE '{name}' {scope}
          ->> SELECT {columns} FROM $1 WHERE "name" = '{name}'"""


def preview(config):
    verify(config, admin=True)
    db, wh, user = config["db"], config["warehouse"], config["ci_user"]
    checks = [
        (
            "Setup privileges held by active roles.",
            """
            SHOW GRANTS ON ACCOUNT
              ->> SELECT DISTINCT "privilege" AS PRIVILEGE, "grantee_name" AS ROLE_NAME FROM $1
                  WHERE "granted_to" = 'ROLE' AND IS_ROLE_IN_SESSION("grantee_name")
                  AND "privilege" IN ('CREATE DATABASE','CREATE ROLE','CREATE USER','CREATE INTEGRATION','MANAGE GRANTS')
                  ORDER BY PRIVILEGE, ROLE_NAME""",
        ),
        (
            "Configured warehouse.",
            named_object("WAREHOUSES", wh, '"name" AS NAME, "state" AS STATE'),
        ),
        (
            "Product database.",
            named_object("DATABASES", db, '"name" AS NAME, "owner" AS OWNER'),
        ),
        (
            "Product roles.",
            f"""SHOW ROLES LIKE '{db}_%' ->> SELECT "name" AS NAME, "owner" AS OWNER FROM $1 WHERE "name" IN ('{config["owner"]}','{config["caller"]}')""",
        ),
        (
            "CI service user.",
            named_object(
                "USERS", user, '"name" AS NAME, "type" AS TYPE, "owner" AS OWNER'
            ),
        ),
        (
            "External access integration.",
            named_object(
                "INTEGRATIONS",
                f"{db}_ADF_EGRESS",
                '"name" AS NAME, "type" AS TYPE, "enabled" AS ENABLED',
            ),
        ),
    ]
    state = observations(config, checks)
    followup = [role_grants(row["NAME"]) for row in state["Product roles."]]
    if state["CI service user."]:
        followup.extend(user_checks(user))
    if state["Product database."]:
        followup.append(
            (
                "Product API schema.",
                named_object(
                    "SCHEMAS",
                    "API",
                    '"name" AS NAME, "owner" AS OWNER',
                    f"IN DATABASE {db}",
                ),
            )
        )
    found = observations(config, followup)
    if found.get("Product API schema."):
        scope = f"IN SCHEMA {db}.API"
        observations(
            config,
            [
                (
                    "Registered DCM project.",
                    named_object(
                        "DCM PROJECTS",
                        "ADF_PROJECT",
                        '"name" AS NAME, "owner" AS OWNER',
                        scope,
                    ),
                ),
                (
                    "Outbound identity.",
                    named_object(
                        "SECRETS",
                        "ADF_IDENTITY",
                        '"name" AS NAME, "secret_type" AS TYPE, "owner" AS OWNER',
                        scope,
                    ),
                ),
                (
                    "Azure HTTPS egress rule.",
                    named_object(
                        "NETWORK RULES",
                        "ADF_HOSTS",
                        '"name" AS NAME, "mode" AS MODE, "type" AS TYPE, "owner" AS OWNER',
                        scope,
                    ),
                ),
            ],
        )
    if not state["Configured warehouse."]:
        print(
            f"The required warehouse {wh} must exist before foundation can run.",
            flush=True,
        )
    planned = inbound(config, preview=True)
    for value in (planned["issuer"], planned["principal"]):
        if "<unresolved " in value:
            print(
                f"Unresolved placeholder in the proposed identity binding: {value}",
                flush=True,
            )
    for command, purpose in PURPOSES.items():
        if command == "egress":
            announce(
                "PROPOSED READ ONLY",
                "Check external access support after the stable identity exists.",
                egress_plan(db),
            )
        announce("PROPOSED CHANGE", purpose, bootstrap_sql(command, planned))
    grants = "\n".join(
        f"GRANT USAGE ON PROCEDURE {db}.API.{signature} TO ROLE {config['caller']};"
        for signature in sorted(PUBLIC_SIGNATURES)
    )
    announce(
        "PROPOSED CHANGE",
        "DCM grants permission to call the two published procedures.",
        grants,
    )


def bootstrap(command, config, output):
    verify(config, admin=True)
    if command == "foundation":
        config = inbound(config)
    else:
        db = config["db"]
        namespace = query(
            config,
            f"""
            SHOW DATABASES LIKE '{db}'
              ->> SELECT COUNT(*) AS OK FROM $1 WHERE "name" = '{db}'
                  AND "owner" = 'ACCOUNTADMIN' AND "comment" = '{config["marker"]} database';
            SHOW SCHEMAS LIKE 'API' IN DATABASE {db}
              ->> SELECT COUNT(*) AS OK FROM $1 WHERE "name" = 'API'
                  AND "owner" = 'ACCOUNTADMIN' AND "comment" = '{config["marker"]} schema';
        """,
            admin=True,
            purpose="Verify the existing database and schema have the setup owner and purpose.",
        )
        if namespace != [[{"OK": 1}], [{"OK": 1}]]:
            raise ValueError(
                "The configured database and API schema must belong to this bootstrap."
            )
    if command == "egress":
        # Simulate both network objects before applying either. Trial accounts
        # report error 509009 here, leaving the independent identity intact.
        db = config["db"]
        rows = query(
            config,
            egress_plan(db),
            admin=True,
            purpose="Simulate the egress rule and integration to verify account support before changing either.",
        )
        check_egress_plan(rows)
    query(
        config,
        bootstrap_sql(command, config),
        admin=True,
        purpose=PURPOSES[command],
        action="CHANGE",
    )
    if command == "foundation":
        print(
            f"Verified {config['db']}.API, warehouse {config['warehouse']}, DCM project {config['db']}.API.ADF_PROJECT, roles {config['owner']} and {config['caller']}, service user {config['ci_user']} and its Azure identity.",
            flush=True,
        )
        observations(
            config,
            [
                role_grants(config["owner"]),
                role_grants(config["caller"]),
                *user_checks(config["ci_user"]),
            ],
        )
    if command == "identity":
        rows = query(
            config,
            f"""
            DESC SECRET {config["db"]}.API.ADF_IDENTITY
              ->> SELECT "workload_identity_federation_issuer" AS ISSUER,
                         "workload_identity_federation_subject" AS SUBJECT FROM $1
        """,
            admin=True,
            purpose="Read the public issuer and subject for the Entra federated identity credential.",
        )
        identity = {"issuer": rows[0]["ISSUER"], "subject": rows[0]["SUBJECT"]}
        if (
            not (identity["issuer"] or "").startswith("https://")
            or not identity["subject"]
        ):
            raise ValueError(
                "Snowflake did not return an outbound WIF issuer and subject."
            )
        output.write_text(json.dumps(identity) + "\n")
        print(
            f"Verified {config['db']}.API.ADF_IDENTITY public trust {json.dumps(identity)}",
            flush=True,
        )
    if command == "egress":
        db = config["db"]
        observations(
            config,
            [
                (
                    "Configured Azure destinations.",
                    f"""DESC NETWORK RULE {db}.API.ADF_HOSTS ->> SELECT "value_list" AS HOSTS FROM $1""",
                ),
                (
                    "External access integration settings.",
                    f"""DESC INTEGRATION {db}_ADF_EGRESS ->> SELECT "property" AS PROPERTY, "property_value" AS VALUE FROM $1 WHERE "property" IN ('ENABLED','ALLOWED_NETWORK_RULES','ALLOWED_AUTHENTICATION_SECRETS','ALLOWED_API_AUTHENTICATION_INTEGRATIONS') ORDER BY PROPERTY""",
                ),
                role_grants(config["owner"]),
            ],
        )
    print(
        f"Verified {command} in {config['account']} using {config['db']}.", flush=True
    )


def prepare_project(destination, config):
    # Snow CLI resolves the manifest target before it sends templates to Snowflake.
    manifest = Template((SOURCE / "manifest.yml").read_text()).substitute(
        account=json.dumps(config["account"]),
        project=json.dumps(f"{config['db']}.API.ADF_PROJECT"),
        owner=json.dumps(config["owner"]),
    )
    (destination / "manifest.yml").write_text(manifest)
    shutil.copytree(SOURCE / "sources", destination / "sources")
    # Snowflake expands the two canonical sources into inline Python procedure bodies.
    macros = destination / "sources" / "macros"
    macros.mkdir()
    for source, macro, arguments in (
        ("handler.py", "adf_runtime", "tenant_id, runtime_client_id"),
        ("api.py", "adf_api", "db"),
    ):
        (macros / f"{macro}.sql").write_text(
            "{% macro "
            + macro
            + "("
            + arguments
            + ") -%}\n"
            + (SOURCE / source).read_text()
            + "\n{%- endmacro %}\n"
        )


def plain_fqn(value):
    return value.replace('"', "").upper()


def is_product_procedure(name, db, *, allow_private):
    signatures = (
        PUBLIC_SIGNATURES | {PRIVATE_SIGNATURE} if allow_private else PUBLIC_SIGNATURES
    )
    return plain_fqn(name).replace(" ", "") in {
        f"{db}.API.{signature}" for signature in signatures
    }


def check_role_changes(changes, role, config):
    expected_privilege = "USAGE" if role == config["caller"] else "OWNERSHIP"
    for collection in changes:
        if collection.get("collection_name") != "grants" or not collection.get(
            "changes"
        ):
            raise ValueError(
                "DCM attempted to change a role outside the procedure grants."
            )
        for grant in collection["changes"]:
            obj = grant.get("item_id", {})
            if (
                grant.get("kind") not in {"added", "modified"}
                or obj.get("securable_object_domain") != "PROCEDURE"
                or not is_product_procedure(
                    obj.get("securable_object_name", ""),
                    config["db"],
                    allow_private=role == config["owner"],
                )
                or not grant.get("changes")
            ):
                raise ValueError(
                    "DCM attempted to remove or retarget a procedure grant."
                )
            for privileges in grant["changes"]:
                items = privileges.get("changes", [])
                if (
                    privileges.get("collection_name") != "privileges"
                    or not items
                    or any(
                        item.get("kind") != "added"
                        or item.get("item_id", {}).get("privilege")
                        != expected_privilege
                        or any(
                            option
                            != {
                                "kind": "set",
                                "attribute_name": "with_grant_option",
                                "value": False,
                            }
                            for option in item.get("changes", [])
                        )
                        for item in items
                    )
                ):
                    raise ValueError(
                        "DCM plan contains an unexpected grant or ownership transfer."
                    )


def check_plan(report, config):
    changes = report.get("changeset")
    if report.get("status", "SUCCESSFUL") != "SUCCESSFUL" or not isinstance(
        changes, list
    ):
        raise ValueError(
            "DCM did not return a successful plan with an explicit changeset."
        )
    for change in changes:
        obj = change["object_id"]
        fqn = plain_fqn(obj["fqn"])
        operation = change["type"]
        if (
            obj["domain"] == "ROLE"
            and fqn in {config["caller"], config["owner"]}
            and operation == "ALTER"
        ):
            check_role_changes(change["changes"], fqn, config)
        elif (
            obj["domain"] != "PROCEDURE"
            or not is_product_procedure(fqn, config["db"], allow_private=True)
            or operation not in {"CREATE", "ALTER"}
        ):
            raise ValueError(
                f"Release refused out-of-scope DCM change: {operation} {obj['domain']} {fqn}"
            )
        print(f"{operation} {obj['domain']} {fqn}", flush=True)
    print(f"DCM plan contains {len(changes)} changes.", flush=True)
    return changes


def show_query_id(report, operation):
    query_id = report.get("metadata", {}).get("query_id")
    if query_id:
        print(f"{operation} Snowflake query ID {query_id}", flush=True)


def verify_worker_grants(config):
    rows = query(
        config,
        f"""
        SHOW GRANTS ON PROCEDURE {config["db"]}.API.{PRIVATE_SIGNATURE}
          ->> SELECT "privilege" AS PRIVILEGE, "granted_to" AS GRANTEE_TYPE,
                     "grantee_name" AS GRANTEE FROM $1
    """,
        admin=False,
        purpose="Verify only the owner has a direct grant on the private Python worker.",
    )
    if rows != [
        {"PRIVILEGE": "OWNERSHIP", "GRANTEE_TYPE": "ROLE", "GRANTEE": config["owner"]}
    ]:
        raise ValueError(
            f"Unexpected direct grants on the private Python worker: {rows}"
        )
    print(
        f"Verified the private ADF_REQUEST procedure is owned by {config['owner']} and has no other direct grants.",
        flush=True,
    )


def release(config, *, deploy):
    verify(config, admin=False)
    db = config["db"]
    enabled = query(
        config,
        f"""
        SHOW INTEGRATIONS LIKE '{db}_ADF_EGRESS'
          ->> SELECT "enabled"::BOOLEAN AS READY FROM $1
              WHERE "name" = '{db}_ADF_EGRESS' AND "comment" = '{config["marker"]} egress'
    """,
        admin=False,
        purpose="Check that the WIF release role can see the enabled product egress integration.",
    )
    if enabled != [{"READY": True}]:
        raise ValueError(
            "The release role cannot use the configured egress integration. Complete the bootstrap egress step."
        )
    env = dict(
        os.environ,
        SNOWFLAKE_DATABASE=db,
        AZURE_TENANT_ID=str(UUID(setting("AZURE_TENANT_ID"))),
        RUNTIME_CLIENT_ID=str(UUID(setting("RUNTIME_CLIENT_ID"))),
    )
    command, connection = cli(config, admin=False)
    with tempfile.TemporaryDirectory(prefix="snow-adf-dcm-") as work:
        path = Path(work)
        project = path / "project"
        project.mkdir()
        prepare_project(project, config)
        args = [db + ".API.ADF_PROJECT", "--from", str(project), *connection]

        def plan():
            plan_command = [*command, "dcm", "plan", *args, "--save-output"]
            announce(
                "DCM PLAN",
                "Upload sources to session-scoped temporary stages and calculate changes against the registered project.",
                shlex.join(plan_command),
            )
            execute(plan_command, cwd=path, env=env)
            report = json.loads((path / "out" / "plan_result.json").read_text())
            show_query_id(report, "DCM plan")
            return check_plan(report, config)

        changes = plan()
        if deploy and changes:
            deploy_command = [*command, "dcm", "deploy", *args, "--save-output"]
            announce(
                "CHANGE",
                "Apply the checked procedure definitions and caller grants.",
                shlex.join(deploy_command),
            )
            execute(deploy_command, cwd=path, env=env)
            deployed = path / "out" / "deploy_result.json"
            if deployed.is_file():
                show_query_id(json.loads(deployed.read_text()), "DCM deployment")
            if plan():
                raise ValueError("Snowflake still reports changes after deployment.")
        if deploy:
            verify_worker_grants(config)
            print("Verified zero DCM drift.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for command in ("preview", "foundation", "egress", "verify-ci", "plan", "deploy"):
        subs.add_parser(command)
    subs.add_parser("identity").add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    config = configuration()
    if args.command == "preview":
        preview(config)
    elif args.command in {"foundation", "identity", "egress"}:
        bootstrap(args.command, config, getattr(args, "output", None))
    elif args.command == "verify-ci":
        verify(config, admin=False)
    else:
        release(config, deploy=args.command == "deploy")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, KeyError) as error:
        sys.exit(str(error))
