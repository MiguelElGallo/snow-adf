"""Bootstrap Snowflake on the administrative agent and release through Azure WIF."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import UUID

SOURCE = Path(__file__).resolve().parents[1] / "snowflake"
PUBLIC_SIGNATURES = {
    "TRIGGER_PIPELINE(VARCHAR,VARCHAR,VARCHAR,VARCHAR,OBJECT)",
    "GET_PIPELINE_RUN(VARCHAR,VARCHAR,VARCHAR,VARCHAR)",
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


def query(config, sql, *, admin):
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
               CURRENT_USER() AS USER_NAME, CURRENT_ROLE() AS ROLE_NAME
    """,
        admin=admin,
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
        )
        if rows != [{"OWNER": config["owner"]}]:
            raise ValueError(
                "The release role does not own the registered DCM project."
            )
    print(json.dumps(actual), flush=True)


def bootstrap_sql(command, values):
    template = (SOURCE / "bootstrap" / (command + ".sql")).read_text()
    # Only validated unquoted identifiers, canonical UUIDs and the derived marker
    # are interpolated into these trusted templates.
    return re.sub(r"\{\{ ([a-z_]+) \}\}", lambda match: values[match[1]], template)


def bootstrap(command, config, output):
    verify(config, admin=True)
    if command == "foundation":
        config["issuer"] = (
            "https://login.microsoftonline.com/"
            + str(UUID(setting("AZURE_TENANT_ID")))
            + "/v2.0"
        )
        config["principal"] = str(UUID(setting("CI_PRINCIPAL_ID")))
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
        )
        if namespace != [[{"OK": 1}], [{"OK": 1}]]:
            raise ValueError(
                "The configured database and API schema must belong to this bootstrap."
            )
    if command == "egress":
        # Simulate both network objects before applying either. Trial accounts
        # report error 509009 here, leaving the independent identity intact.
        db = config["db"]
        query(
            config,
            f"""
            EXECUTE DCM PLAN FROM BEGIN
              DEFINE NETWORK RULE {db}.API.ADF_HOSTS MODE=EGRESS TYPE=HOST_PORT
                VALUE_LIST=('login.microsoftonline.com:443','management.azure.com:443');
              DEFINE EXTERNAL ACCESS INTEGRATION {db}_ADF_EGRESS
                ALLOWED_NETWORK_RULES=({db}.API.ADF_HOSTS)
                ALLOWED_AUTHENTICATION_SECRETS=({db}.API.ADF_IDENTITY) ENABLED=TRUE;
            END;
        """,
            admin=True,
        )
    query(config, bootstrap_sql(command, config), admin=True)
    if command == "identity":
        rows = query(
            config,
            f"""
            DESC SECRET {config["db"]}.API.ADF_IDENTITY
              ->> SELECT "workload_identity_federation_issuer" AS ISSUER,
                         "workload_identity_federation_subject" AS SUBJECT FROM $1
        """,
            admin=True,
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
        f"Verified {command} in {config['account']} using {config['db']}.", flush=True
    )


def prepare_project(destination):
    shutil.copy(SOURCE / "manifest.yml", destination)
    shutil.copytree(SOURCE / "sources", destination / "sources")
    # Snowflake expands the generated macro into both inline procedure bodies.
    # No external Python stage or IMPORTS lifecycle is needed.
    macros = destination / "sources" / "macros"
    macros.mkdir()
    body = (SOURCE / "handler.py").read_text()
    (macros / "adf_runtime.sql").write_text(
        "{% macro adf_runtime(tenant_id, runtime_client_id) -%}\n"
        + body
        + "\n{%- endmacro %}\n"
    )


def plain_fqn(value):
    return value.replace('"', "").upper()


def is_product_procedure(name, db):
    return plain_fqn(name).replace(" ", "") in {
        f"{db}.API.{signature}" for signature in PUBLIC_SIGNATURES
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
                    obj.get("securable_object_name", ""), config["db"]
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
            or not is_product_procedure(fqn, config["db"])
            or operation not in {"CREATE", "ALTER"}
        ):
            raise ValueError(
                f"Release refused out-of-scope DCM change: {operation} {obj['domain']} {fqn}"
            )
        print(f"{operation} {obj['domain']} {fqn}", flush=True)
    print(f"DCM plan contains {len(changes)} changes.", flush=True)
    return changes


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
        prepare_project(project)
        args = [db + ".API.ADF_PROJECT", "--from", str(project), *connection]

        def plan():
            execute(
                [*command, "dcm", "plan", *args, "--save-output"], cwd=path, env=env
            )
            report = json.loads((path / "out" / "plan_result.json").read_text())
            return check_plan(report, config)

        changes = plan()
        if deploy and changes:
            execute([*command, "dcm", "deploy", *args], cwd=path, env=env)
            if plan():
                raise ValueError("Snowflake still reports changes after deployment.")
        if deploy:
            print("Verified zero DCM drift.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for command in ("foundation", "egress", "verify-ci", "plan", "deploy"):
        subs.add_parser(command)
    subs.add_parser("identity").add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    config = configuration()
    if args.command in {"foundation", "identity", "egress"}:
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
