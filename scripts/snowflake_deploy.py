"""Snowflake metadata helpers and hosted procedure releases through Azure WIF."""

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


def setting(name):
    """Read a required environment setting and reject an unexpanded pipeline variable."""
    value = os.environ.get(name, "").strip()
    if not value or value.startswith("$("):
        raise ValueError(f"Configure {name}.")
    return value


def identifier(value, name):
    """Normalize an unquoted Snowflake identifier and reject unsupported names."""
    value = value.upper()
    if not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,239}", value):
        raise ValueError(f"{name} must be an unquoted Snowflake identifier.")
    return value


def configuration():
    """Resolve release object names, role names and the warehouse from the environment."""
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
    """Run Snowflake CLI and scrub bearer tokens and JWTs from failure diagnostics."""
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
    """Select the named administrator connection or the CI workload identity arguments."""
    if admin:
        command = [os.environ.get("SNOW_ADF_ADMIN_CLI", "snow")]
        name = config.get("connection") or os.environ.get("SNOW_ADF_ADMIN_CONNECTION")
        connection = ["--connection", name] if name else []
        if config.get("admin_warehouse"):
            connection.extend(["--warehouse", config["admin_warehouse"]])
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
    """Print the operation, its purpose and the SQL or command for operator review."""
    print(f"[{action}] {purpose}\n{dedent(content).strip()}", flush=True)


def query(config, sql, *, admin, purpose, action="READ ONLY"):
    """Execute SQL through the selected Snowflake CLI connection and decode its JSON rows."""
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
    """Verify the active account and role and, for CI, the service user and DCM project owner."""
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
              ->> SELECT "owner" AS OWNER, "comment" AS MARKER FROM $1 WHERE "name" = 'ADF_PROJECT'
        """,
            admin=False,
            purpose="Verify the WIF release role owns the registered DCM project.",
        )
        if rows != [
            {"OWNER": config["owner"], "MARKER": config["marker"] + " project"}
        ]:
            raise ValueError(
                "The registered DCM project has unexpected ownership or installation marker."
            )
    print(f"Verified Snowflake session {json.dumps(actual)}", flush=True)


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
    """Build a labeled inventory query for a role's direct privileges."""
    return (
        f"Direct grants to {role}.",
        f"""
        SHOW GRANTS TO ROLE {role}
          ->> SELECT "privilege" AS PRIVILEGE, "granted_on" AS OBJECT_TYPE,
                     "name" AS OBJECT_NAME, "grant_option" AS CAN_GRANT FROM $1
              ORDER BY OBJECT_TYPE, OBJECT_NAME, PRIVILEGE""",
    )


def user_checks(user):
    """Build the queries for a service user's assigned roles and workload identity binding."""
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
    """Build an inline DCM plan that probes external access capability for both Azure hosts."""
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
    """Validate the inline DCM response before the administrator proceeds with egress setup."""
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
    """Build an exact-name inventory query over the requested SHOW result."""
    # All arguments come from validated names or these fixed metadata queries.
    return f"""SHOW {kind} LIKE '{name}' {scope}
          ->> SELECT {columns} FROM $1 WHERE "name" = '{name}'"""


def prepare_project(destination, config):
    """Write the DCM manifest and package the canonical Python sources as template macros."""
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
    """Normalize quoting and case before matching a DCM object name."""
    return value.replace('"', "").upper()


def is_product_procedure(name, db, *, allow_private):
    """Match a qualified signature against the permitted public or private procedures."""
    signatures = (
        PUBLIC_SIGNATURES | {PRIVATE_SIGNATURE} if allow_private else PUBLIC_SIGNATURES
    )
    return plain_fqn(name).replace(" ", "") in {
        f"{db}.API.{signature}" for signature in signatures
    }


def check_role_changes(changes, role, config):
    """Validate each planned role change against the allowed procedure grants."""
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
    """Return a successful DCM changeset after validating its objects and privileges."""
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
    """Print the Snowflake query ID when DCM supplies one in its result metadata."""
    query_id = report.get("metadata", {}).get("query_id")
    if query_id:
        print(f"{operation} Snowflake query ID {query_id}", flush=True)


def verify_worker_grants(config):
    """Require the deployment owner to hold the private worker's only direct grant."""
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
    """Plan changes to the registered DCM project using the CI identity.

    Deploy mode applies a nonempty checked plan, then verifies zero drift and the
    private worker's ownership.
    """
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
    """Dispatch the verify-ci, plan or deploy action selected by the release pipeline."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("verify-ci", "plan", "deploy"))
    args = parser.parse_args()
    config = configuration()
    if args.command == "verify-ci":
        verify(config, admin=False)
    else:
        release(config, deploy=args.command == "deploy")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, KeyError) as error:
        sys.exit(str(error))
