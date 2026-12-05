import contextlib
import copy
import io
import json
import unittest
from unittest.mock import patch

from scripts import snowflake_admin as admin
from scripts import snowflake_deploy as deploy

TENANT = "10000000-0000-4000-8000-000000000001"
PRINCIPAL = "20000000-0000-4000-8000-000000000002"
CONFIG = {
    "account": "MYORG-MYACCOUNT",
    "db": "APP",
    "owner": "APP_OWNER",
    "caller": "APP_CALLER",
    "ci_user": "APP_CI",
    "warehouse": "OPS_WH",
    "marker": "snow-adf/APP",
    "connection": "admin",
}


def grants(owner, usage=None):
    rows = [
        {
            "PRIVILEGE": "OWNERSHIP",
            "GRANTEE_TYPE": "ROLE",
            "GRANTEE": owner,
            "CAN_GRANT": True,
        }
    ]
    if usage:
        rows.append(
            {
                "PRIVILEGE": "USAGE",
                "GRANTEE_TYPE": "ROLE",
                "GRANTEE": usage,
                "CAN_GRANT": False,
            }
        )
    return rows


def installed():
    def obj(name, marker, **fields):
        return [
            {
                "NAME": name,
                "OWNER": "ACCOUNTADMIN",
                "MARKER": "snow-adf/APP " + marker,
                **fields,
            }
        ]

    state: dict[str, list[dict]] = {
        "warehouse": [{"NAME": "OPS_WH"}],
        "owner": obj("APP_OWNER", "owner"),
        "caller": obj("APP_CALLER", "caller"),
        "database": obj("APP", "database"),
        "schema": obj("API", "schema", MANAGED="NO"),
        "database_grants": grants("ACCOUNTADMIN"),
        "schema_grants": grants("ACCOUNTADMIN"),
        "database_future": [],
        "schema_future": [],
        "user": obj(
            "APP_CI",
            "release",
            TYPE="SERVICE",
            DISABLED=False,
            HAS_KEY=False,
            HAS_PASSWORD=False,
            HAS_PAT=False,
            DEFAULT_ROLE="APP_OWNER",
            DEFAULT_WAREHOUSE="OPS_WH",
        ),
        "user_roles": [{"ROLE_NAME": "APP_OWNER"}, {"ROLE_NAME": "APP_CALLER"}],
        "user_wif": [
            {
                "METHOD": "DEFAULT",
                "TYPE": "AZURE",
                "STATUS": "ACTIVE",
                "ISSUER": f"https://login.microsoftonline.com/{TENANT}/v2.0",
                "SUBJECT": PRINCIPAL,
            }
        ],
        "project": obj("ADF_PROJECT", "project", OWNER="APP_OWNER"),
        "project_grants": grants("APP_OWNER"),
        "secret": obj(
            "ADF_IDENTITY", "outbound identity", TYPE="WORKLOAD_IDENTITY_FEDERATION"
        ),
        "trust": [
            {"ISSUER": "https://issuer.example.invalid/", "SUBJECT": "CaseSensitive"}
        ],
        "secret_grants": grants("ACCOUNTADMIN", "APP_OWNER"),
        "rule": obj("ADF_HOSTS", "hosts", TYPE="HOST_PORT", MODE="EGRESS"),
        "rule_grants": grants("ACCOUNTADMIN"),
        "hosts": [{"HOSTS": ",".join(sorted(admin.HOSTS))}],
        "bindings": [
            {
                "CONTAINER_NAME": "APP_ADF_EGRESS",
                "CONTAINER_TYPE": "INTEGRATION",
                "ACTION_TYPE": "ALLOW",
                "NETWORK_RULE_NAME": "APP.API.ADF_HOSTS",
            }
        ],
        "integration": [
            {
                "NAME": "APP_ADF_EGRESS",
                "TYPE": "EXTERNAL_ACCESS",
                "CATEGORY": "EXTERNAL_ACCESS",
                "MARKER": "snow-adf/APP egress",
            }
        ],
        "integration_grants": grants("ACCOUNTADMIN", "APP_OWNER"),
        "integration_settings": [
            {"PROPERTY": "ENABLED", "VALUE": "true"},
            {"PROPERTY": "ALLOWED_NETWORK_RULES", "VALUE": "APP.API.ADF_HOSTS"},
            {"PROPERTY": "ALLOWED_AUTHENTICATION_SECRETS", "VALUE": "[]"},
            {"PROPERTY": "ALLOWED_API_AUTHENTICATION_INTEGRATIONS", "VALUE": "[]"},
        ],
        "procedures": [
            {"SIGNATURE": s}
            for s in sorted({*deploy.PUBLIC_SIGNATURES, deploy.PRIVATE_SIGNATURE})
        ],
    }
    for key in ("owner", "caller"):
        state[key + "_recipients"] = [
            {"KIND": "USER", "NAME": "APP_CI"},
            {"KIND": "ROLE", "NAME": "SYSADMIN"},
        ]
        state[key + "_future"] = [{"TOTAL": 0}]
        state[key + "_grants"] = [
            {"PRIVILEGE": p, "OBJECT_TYPE": k, "OBJECT_NAME": n, "CAN_GRANT": "false"}
            for p, k, n in admin.product_grants(CONFIG, key)
        ]
        for priv, kind, _ in admin.product_grants(CONFIG, key):
            if kind in {"DATABASE", "SCHEMA"}:
                state[kind.lower() + "_grants"].append(
                    {
                        "PRIVILEGE": priv,
                        "GRANTEE_TYPE": "ROLE",
                        "GRANTEE": CONFIG[key],
                        "CAN_GRANT": False,
                    }
                )
    for proc in state["procedures"]:
        sig = proc["SIGNATURE"]
        state[sig] = grants(
            "APP_OWNER", "APP_CALLER" if sig in deploy.PUBLIC_SIGNATURES else None
        )
    return state


class SnowflakeAdminTests(unittest.TestCase):
    def test_greenfield_plan_orders_every_dependency_and_preserves_service_identity(
        self,
    ):
        changes = admin.evaluate(
            CONFIG, {"warehouse": [{"NAME": "OPS_WH"}]}, TENANT, PRINCIPAL
        )
        statements = [ch.sql for ch in changes]
        self.assertEqual(len(set(statements)), len(changes))
        self.assertLess(
            statements.index("GRANT ROLE APP_OWNER TO ROLE SYSADMIN"),
            next(
                i for i, s in enumerate(statements) if "CREATE DCM PROJECT APP.API" in s
            ),
        )
        self.assertLess(
            next(i for i, s in enumerate(statements) if s.startswith("CREATE SECRET ")),
            next(
                i
                for i, s in enumerate(statements)
                if s.startswith("CREATE NETWORK RULE ")
            ),
        )
        self.assertIn(
            "USE ROLE APP_OWNER;",
            next(s for s in statements if "CREATE DCM PROJECT APP.API" in s),
        )
        create = next(s for s in statements if s.startswith("CREATE USER "))
        self.assertIn(f"SUBJECT='{PRINCIPAL}'", create)
        self.assertIn(f"https://login.microsoftonline.com/{TENANT}/v2.0", create)
        self.assertFalse(
            any("OR REPLACE" in sql or sql.startswith("DROP") for sql in statements)
        )

    def test_healthy_adoption_is_read_only_even_in_apply_mode(self):
        state = installed()
        state["caller_recipients"].append({"KIND": "ROLE", "NAME": "APP_OPERATORS"})
        with (
            patch.object(admin, "inventory", return_value=state),
            patch.object(deploy, "verify"),
            patch.object(
                deploy,
                "query",
                return_value=[
                    {
                        "result": json.dumps(
                            {"metadata": {"command": "PLAN"}, "changeset": []}
                        )
                    }
                ],
            ) as query,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = admin.run(
                CONFIG,
                TENANT,
                PRINCIPAL,
                mode="apply",
                confirm=lambda _: self.fail("unexpected write"),
            )
        self.assertEqual(query.call_count, 1)
        self.assertIn("EXECUTE DCM PLAN", query.call_args.args[1])
        self.assertTrue(result["egressReady"])
        self.assertEqual(
            (result["secretName"], result["subject"]),
            ("APP.API.ADF_IDENTITY", "CaseSensitive"),
        )

    def test_foreign_or_broadened_configuration_stops_the_plan(self):
        cases = [
            ("schema", "MANAGED", "YES"),
            ("project", "OWNER", "OTHER"),
            ("user", "HAS_PASSWORD", True),
            ("user_wif", "SUBJECT", TENANT),
            ("integration_grants", "GRANTEE", "OTHER"),
            ("bindings", "CONTAINER_NAME", "SHARED"),
            ("bindings", "ACTION_TYPE", "BLOCK"),
            ("bindings", "NETWORK_RULE_NAME", "FOREIGN.API.ADF_HOSTS"),
            ("owner_future", "TOTAL", 1),
            ("owner_grants", "CAN_GRANT", "true"),
            ("secret", "TYPE", "GENERIC_STRING"),
            ("rule", "MARKER", "foreign"),
            (deploy.PRIVATE_SIGNATURE, "GRANTEE", "APP_CALLER"),
        ]
        for key, field, value in cases:
            with self.subTest(key=key, field=field):
                state = installed()
                state[key][0][field] = value
                with self.assertRaises(ValueError):
                    admin.evaluate(CONFIG, state, TENANT, PRINCIPAL)
        state = installed()
        state["user_roles"].pop()
        with self.assertRaisesRegex(ValueError, "disagree"):
            admin.evaluate(CONFIG, state, TENANT, PRINCIPAL)

    def test_only_approved_installation_owned_egress_difference_is_changed_and_read_back(
        self,
    ):
        state = installed()
        state["integration_settings"][0]["VALUE"] = "false"

        def execute(c, sql, **options):
            if "EXECUTE DCM PLAN" in sql:
                return [{"result": '{"metadata":{"command":"PLAN"},"changeset":[]}'}]
            self.assertIn("CURRENT_ROLE() <> 'ACCOUNTADMIN'", sql)
            self.assertIn(
                "ALTER EXTERNAL ACCESS INTEGRATION APP_ADF_EGRESS SET ENABLED=TRUE", sql
            )
            state["integration_settings"][0]["VALUE"] = "true"
            return []

        with (
            patch.object(
                admin, "inventory", side_effect=lambda c, phases: copy.deepcopy(state)
            ) as inventory,
            patch.object(deploy, "verify"),
            patch.object(deploy, "query", side_effect=execute) as query,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = admin.run(
                CONFIG,
                TENANT,
                PRINCIPAL,
                mode="apply",
                phase="egress",
                confirm=lambda _: True,
            )
        self.assertEqual((inventory.call_count, query.call_count), (3, 2))
        self.assertTrue(result["egressReady"])

    def test_concurrent_trust_drift_before_approved_egress_is_detected_before_write(
        self,
    ):
        original = installed()
        original["integration_settings"][0]["VALUE"] = "false"
        changed = copy.deepcopy(original)
        changed["bindings"][0]["CONTAINER_NAME"] = "OTHER"
        with (
            patch.object(admin, "inventory", side_effect=[original, changed]),
            patch.object(deploy, "verify"),
            patch.object(
                deploy,
                "query",
                return_value=[
                    {"result": '{"metadata":{"command":"PLAN"},"changeset":[]}'}
                ],
            ) as query,
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(ValueError, "shared"),
        ):
            admin.run(CONFIG, TENANT, PRINCIPAL, mode="apply", confirm=lambda _: True)
        self.assertEqual(query.call_count, 1)

    def test_precise_verification_requires_real_secret_and_egress_and_never_asks_to_write(
        self,
    ):
        state = installed()
        del state["secret"]
        with (
            patch.object(admin, "inventory", return_value=state),
            patch.object(deploy, "verify"),
            patch.object(deploy, "query") as query,
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(ValueError, "outstanding Snowflake changes"),
        ):
            admin.run(CONFIG, TENANT, PRINCIPAL, mode="verify")
        query.assert_not_called()

    def test_read_only_plan_defers_egress_capability_on_empty_namespace(self):
        with (
            patch.object(
                admin, "inventory", return_value={"warehouse": [{"NAME": "OPS_WH"}]}
            ),
            patch.object(deploy, "verify"),
            patch.object(deploy, "query") as query,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = admin.run(CONFIG, TENANT, PRINCIPAL, mode="plan")
        self.assertFalse(result["identityReady"] or result["egressReady"])
        query.assert_not_called()

    def test_interrupted_secret_creation_resumes_from_server_state_and_preserves_its_subject(
        self,
    ):
        state = installed()
        original_secret = {
            key: state.pop(key) for key in ("secret", "secret_grants", "trust")
        }
        writes = []

        def execute(c, sql, **options):
            if "EXECUTE DCM PLAN" in sql:
                return [{"result": '{"metadata":{"command":"PLAN"},"changeset":[]}'}]
            writes.append(sql)
            if "CREATE SECRET APP.API.ADF_IDENTITY" in sql:
                state.update(copy.deepcopy(original_secret))
                state["secret_grants"] = grants("ACCOUNTADMIN")
                raise RuntimeError("Interrupted after the server accepted the create.")
            if "GRANT USAGE ON SECRET APP.API.ADF_IDENTITY TO ROLE APP_OWNER" in sql:
                state["secret_grants"] = grants("ACCOUNTADMIN", "APP_OWNER")
                return []
            self.fail(f"Unexpected write: {sql}")

        with (
            patch.object(
                admin, "inventory", side_effect=lambda c, phases: copy.deepcopy(state)
            ),
            patch.object(deploy, "verify"),
            patch.object(deploy, "query", side_effect=execute),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(RuntimeError, "Interrupted"):
                admin.run(
                    CONFIG,
                    TENANT,
                    PRINCIPAL,
                    mode="apply",
                    phase="identity",
                    confirm=lambda _: True,
                )
            result = admin.run(
                CONFIG, TENANT, PRINCIPAL, mode="apply", confirm=lambda _: True
            )
            second = admin.run(CONFIG, TENANT, PRINCIPAL, mode="verify")
        self.assertEqual(len(writes), 2)
        self.assertEqual(result, second)
        self.assertTrue(result["egressReady"])
        self.assertEqual(result["subject"], "CaseSensitive")

    def test_identity_phase_can_finish_while_an_egress_conflict_is_resolved(self):
        state = installed()
        state["integration_grants"][0]["GRANTEE"] = "FOREIGN"
        with (
            patch.object(admin, "inventory", return_value=state) as inspect,
            patch.object(deploy, "verify"),
            patch.object(deploy, "query") as transport,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = admin.run(
                CONFIG, TENANT, PRINCIPAL, mode="verify", phase="identity"
            )
        self.assertEqual(inspect.call_args.args[1], ("foundation", "identity"))
        self.assertTrue(result["identityReady"])
        self.assertFalse(result["egressReady"])
        transport.assert_not_called()

    def test_permissions_and_secret_rotation_during_approval_do_not_silently_pass(self):
        for field in ("database_future", "schema_future"):
            state = installed()
            state[field].append(
                {"PRIVILEGE": "USAGE", "KIND": "PROCEDURE", "GRANTEE": "PUBLIC"}
            )
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(ValueError, "future privileges"),
            ):
                admin.evaluate(CONFIG, state, TENANT, PRINCIPAL)
        state = installed()
        state["caller_recipients"].append({"KIND": "ROLE", "NAME": "PUBLIC"})
        with self.assertRaisesRegex(ValueError, "recipient"):
            admin.evaluate(CONFIG, state, TENANT, PRINCIPAL)
        state = installed()
        state["integration_settings"][0]["VALUE"] = "false"
        rotated = copy.deepcopy(state)
        rotated["trust"][0]["SUBJECT"] = "new-workload"
        with (
            patch.object(admin, "inventory", side_effect=[state, rotated]),
            patch.object(deploy, "verify"),
            patch.object(
                deploy,
                "query",
                return_value=[
                    {"result": '{"metadata":{"command":"PLAN"},"changeset":[]}'}
                ],
            ) as query,
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(ValueError, "changed during approval"),
        ):
            admin.run(CONFIG, TENANT, PRINCIPAL, mode="apply", confirm=lambda _: True)
        self.assertEqual(query.call_count, 1)

    def test_empty_foundation_does_not_inspect_missing_children_or_other_authorities(
        self,
    ):
        groups = []

        def observations(c, checks):
            groups.extend(checks)
            return {
                key: [{"NAME": "OPS_WH"}] if key == "warehouse" else []
                for key, _ in checks
            }

        with patch.object(deploy, "observations", side_effect=observations):
            actual = admin.inventory(CONFIG, ("foundation",))
        self.assertEqual(
            set(actual), {"database", "warehouse", "owner", "caller", "user"}
        )
        sql = " ".join(statement for _, statement in groups)
        for forbidden in (
            "DESC SECRET",
            "DESC INTEGRATION",
            "CREATE ",
            "ALTER ",
            "NETWORK_RULE_REFERENCES",
        ):
            self.assertNotIn(forbidden, sql)
