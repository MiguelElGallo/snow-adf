"""Manage private Azure DevOps resources using the DevOps administrator's own login."""

from __future__ import annotations

import re
from urllib.parse import quote, urlencode, urlsplit
from uuid import UUID

if __package__:
    from .ado import (
        BOOTSTRAP_POOL,
        ENDPOINT,
        GROUP,
        GROUP_SETTINGS,
        TARGET_SETTINGS,
        DevOps,
    )
    from .installation import is_placeholder, yaml_parser
    from .pipeline_folders import (
        LEGACY_PIPELINE,
        PRODUCT_PIPELINES,
        create_folders,
        enroll_definitions,
        inspect_folder,
        matches_definition,
        normalize_folder,
        show_enrollment_commands,
    )
else:
    from ado import (
        BOOTSTRAP_POOL,
        ENDPOINT,
        GROUP,
        GROUP_SETTINGS,
        TARGET_SETTINGS,
        DevOps,
    )
    from installation import is_placeholder, yaml_parser
    from pipeline_folders import (
        LEGACY_PIPELINE,
        PRODUCT_PIPELINES,
        create_folders,
        enroll_definitions,
        inspect_folder,
        matches_definition,
        normalize_folder,
        show_enrollment_commands,
    )


GROUP_VERSION = "7.1-preview.2"
LEGACY = "snow-adf-bootstrap"
DEPLOY = "snow-adf-deploy"
SMOKE = "snow-adf-smoke"
AUDIENCE = "api://AzureADTokenExchange"


def _item(ado, repo, commit, path, *, contents=False):
    params = {
        "path": path,
        "versionDescriptor.versionType": "commit",
        "versionDescriptor.version": commit,
        "$format": "json",
    }
    if contents:
        params["includeContent"] = "true"
    row = ado.request(f"git/repositories/{repo['id']}/items?" + urlencode(params))
    if row.get("gitObjectType") != "blob" or row.get("path") != path:
        raise ValueError(f"The reviewed private source does not contain {path}.")
    return row


def _main(ado, repo, commit):
    refs = ado.request(f"git/repositories/{repo['id']}/refs?filter=heads/main")["value"]
    if [r["objectId"] for r in refs if r["name"] == "refs/heads/main"] != [commit]:
        raise ValueError(
            "Private main changed or the approved commit belongs to another repository. Review the current private revision."
        )


def _source(ado, repository, commit):
    """Verify the private project, default branch, pinned commit and both product YAML files."""
    if not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError(
            "Supply the full reviewed SHA-1 commit from private Azure Repos main."
        )
    project = ado.request("projects/" + quote(ado.project, safe=""), org=True)
    repo = ado.request("git/repositories/" + quote(repository, safe=""))
    if (
        project.get("visibility") != "private"
        or repo.get("project", {}).get("id") != project["id"]
        or repo["name"].casefold() != repository.casefold()
        or repo.get("defaultBranch") != "refs/heads/main"
    ):
        raise ValueError(
            "Choose the exact private project, repository and default main branch."
        )
    _main(ado, repo, commit)
    for path in PRODUCT_PIPELINES.values():
        _item(ado, repo, commit, path)
    return project, repo


def _group(ado, project):
    rows = ado.request(
        "distributedtask/variablegroups?groupName=" + GROUP, version=GROUP_VERSION
    )["value"]
    if len(rows) > 1 or (
        rows and (rows[0]["name"] != GROUP or rows[0]["type"] != "Vsts")
    ):
        raise ValueError(
            "The Library group name or type is ambiguous. Review the project before changing anything."
        )
    if not rows:
        return None
    row = rows[0]
    refs = row.get("variableGroupProjectReferences") or []
    shared = row.get("isShared")
    if (
        shared is True
        or (not refs and shared is not False)
        or (refs and [r["projectReference"]["id"] for r in refs] != [project["id"]])
    ):
        raise ValueError(
            "Azure DevOps must identify the Library group as exclusive to the selected private project."
        )
    return row


def _values(group, expected, *, complete):
    actual = group["variables"]
    if not TARGET_SETTINGS.issubset(actual):
        raise ValueError(
            "The existing Library group lacks the six original installation bindings. Its owner must establish its identity before reuse."
        )
    if set(actual) - set(expected) or any(
        row.get("isSecret") or row.get("value") != expected[k]
        for k, row in actual.items()
    ):
        raise ValueError(
            "The current Library record contains conflicting settings, secrets or unrelated keys. Retain the record for its owner."
        )
    if complete and set(expected) != set(actual):
        raise ValueError("The Library group is missing approved installation settings.")
    return set(expected) - set(actual)


def _endpoint(ado, project, azure, *, create=False):
    """Resolve the release service connection and read its generated federation claims."""
    route = "serviceendpoint/endpoints"
    rows = ado.request(route + "?endpointNames=" + ENDPOINT)["value"]
    if len(rows) > 1:
        raise ValueError("Multiple release endpoints match this installation.")
    if not rows and not create:
        return None
    if rows:
        eid = rows[0]["id"]
    else:
        data = {
            "name": ENDPOINT,
            "type": "azurerm",
            "url": "https://management.azure.com/",
            "authorization": {
                "scheme": "WorkloadIdentityFederation",
                "parameters": {
                    "tenantid": azure["tenantId"],
                    "serviceprincipalid": azure["ciClientId"],
                },
            },
            "data": {
                "subscriptionId": azure["subscriptionId"],
                "subscriptionName": azure["subscriptionName"],
                "environment": "AzureCloud",
                "scopeLevel": "Subscription",
                "creationMode": "Manual",
            },
            "isShared": False,
            "isReady": True,
            "serviceEndpointProjectReferences": [
                {
                    "name": ENDPOINT,
                    "projectReference": {"id": project["id"], "name": project["name"]},
                }
            ],
        }
        eid = ado.request(
            route,
            "POST",
            data,
            org=True,
            purpose=f"Create the private manual ARM WIF endpoint {ENDPOINT} for this CI identity. Leave all pipelines unauthorized.",
        )["id"]
    row = ado.request(f"{route}/{eid}")
    auth = row["authorization"]
    claims = auth["parameters"]
    data = row["data"]
    if (
        str(UUID(row["id"])) != eid
        or row["name"] != ENDPOINT
        or row["type"].lower() != "azurerm"
        or row.get("isShared") is not False
        or row.get("isReady") is not True
        or row["url"].rstrip("/") != "https://management.azure.com"
        or [
            r["projectReference"]["id"]
            for r in row.get("serviceEndpointProjectReferences", [])
        ]
        != [project["id"]]
        or auth["scheme"] != "WorkloadIdentityFederation"
        or claims.get("tenantid") != azure["tenantId"]
        or claims.get("serviceprincipalid") != azure["ciClientId"]
        or data.get("subscriptionId") != azure["subscriptionId"]
        or (data.get("environment"), data.get("scopeLevel"), data.get("creationMode"))
        != ("AzureCloud", "Subscription", "Manual")
    ):
        raise ValueError(
            "The named release endpoint belongs to another project, identity, cloud or subscription, or is not ready."
        )
    issuer = claims.get("workloadIdentityFederationIssuer")
    subject = claims.get("workloadIdentityFederationSubject")
    parsed = urlsplit(issuer or "")
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
        or not isinstance(subject, str)
        or not subject.strip()
    ):
        raise ValueError(
            "The saved endpoint has not returned the expected workload issuer and subject. Re-read the same endpoint after DevOps finishes provisioning it."
        )
    return {"endpointId": eid, "issuer": issuer, "subject": subject}


def _pair(ado, folder, repo):
    """Verify the two enabled definitions and their bindings to the private main branch."""
    ids = enroll_definitions(ado, folder, repo["name"], verify_existing=True)
    for name, i in ids.items():
        row = ado.request(f"build/definitions/{i}")
        if (
            not matches_definition(row, folder, repo)
            or row["name"] != name
            or row.get("queueStatus") != "enabled"
            or row["repository"].get("defaultBranch") != "refs/heads/main"
        ):
            raise ValueError(
                f"The definition {i} has a different binding, default branch or queue status."
            )
    return ids


def _trust(
    ado,
    endpoint,
    ids,
    group,
    expected,
    confirmed_check_id,
    *,
    fresh=False,
    allow_pending=False,
):
    granted = ado.permitted("endpoint", endpoint["endpointId"])
    if fresh and granted:
        raise ValueError(
            "The new endpoint already authorizes pipelines. Resolve its access before handing off any federation claims."
        )
    if granted:
        if not ids or not granted.issubset(set(ids.values())) or group is None:
            raise ValueError(
                "Existing endpoint permissions are outside the approved release pair."
            )
        if not allow_pending and granted != set(ids.values()):
            raise ValueError(
                "A partially authorized endpoint needs the previously approved finalize handoff."
            )
        _values(group, expected, complete=True)
        if ado.permitted("variablegroup", group["id"]) != set(ids.values()):
            raise ValueError(
                "The existing Library group must authorize exactly the verified release pair before adoption."
            )
        if (
            ado.restrict_main(
                "endpoint",
                endpoint["endpointId"],
                ENDPOINT,
                apply=False,
                confirmed_id=confirmed_check_id,
            )
            is None
        ):
            raise ValueError(
                "The previously authorized release endpoint is missing an active main-branch control."
            )
    return granted


def _handoff(ado, project, repo, folder, commit, azure, ids, ep):
    return {
        "organization": ado.org,
        "projectId": project["id"],
        "repositoryId": repo["id"],
        "repository": repo["name"],
        "folder": folder,
        "commit": commit,
        "tenantId": azure["tenantId"],
        "subscriptionId": azure["subscriptionId"],
        "ciClientId": azure["ciClientId"],
        "deployId": ids[DEPLOY],
        "smokeId": ids[SMOKE],
        **ep,
        "trustBindingReady": True,
    }


def _ready_bindings(azure, prepared, ci, runtime, snowflake, settings):
    """Cross-check the identity and Snowflake handoffs before enabling release access."""
    if (
        not snowflake
        or not all(
            snowflake.get(k) is True
            for k in ("foundationReady", "identityReady", "egressReady")
        )
        or (
            snowflake.get("account", "").casefold(),
            snowflake.get("database", "").upper(),
            snowflake.get("tenantId"),
            snowflake.get("ciPrincipalId"),
        )
        != (
            settings["SNOWFLAKE_ACCOUNT"].casefold(),
            settings["SNOWFLAKE_DATABASE"].upper(),
            azure["tenantId"],
            azure["ciPrincipalId"],
        )
    ):
        raise ValueError(
            "Supply the ready Snowflake handoff from this installation before authorizing a release."
        )
    for label, trust, identity, source in [
        ("CI", ci, azure["ciResourceId"], prepared),
        ("runtime", runtime, azure["runtimeResourceId"], snowflake),
    ]:
        if (
            not trust
            or str(trust.get("identityResourceId", "")).lower() != identity.lower()
            or (trust.get("issuer"), trust.get("subject"), trust.get("audience"))
            != (source["issuer"], source["subject"], AUDIENCE)
        ):
            raise ValueError(
                f"The {label} identity binding does not match the issuing service and approved Azure identity."
            )


def _write_group(ado, project, group, expected):
    if group:
        if _values(group, expected, complete=False):
            ado.save_group_values(group, expected, GROUP_SETTINGS)
    else:
        data = {
            "name": GROUP,
            "type": "Vsts",
            "variables": {k: {"value": v} for k, v in expected.items()},
            "variableGroupProjectReferences": [
                {
                    "name": GROUP,
                    "projectReference": {"id": project["id"], "name": project["name"]},
                }
            ],
        }
        ado.request(
            "distributedtask/variablegroups",
            "POST",
            data,
            version=GROUP_VERSION,
            purpose="Create the private project Library group with all nine reviewed non-secret values in one write.",
        )
    observed = _group(ado, project)
    if observed is None or group and group["id"] != observed["id"]:
        raise RuntimeError("The Library group identity changed during update.")
    _values(observed, expected, complete=True)
    return observed


def run(
    action,
    *,
    mode,
    settings,
    organization,
    project,
    repository,
    folder,
    commit,
    azure,
    devops=None,
    ci=None,
    runtime=None,
    snowflake=None,
    confirm=None,
    confirmed_check_id=None,
    archive_folder=None,
    legacy_id=None,
    publisher_run_id=None,
    publisher_definition_id=None,
    publisher_yaml="/.ado/publish-docs.yml",
    publisher_pool=None,
    agent_fenced=False,
    resume_ids=None,
    publisher_unused=False,
):
    """Use validated handoff payloads. Return trust material only after checking its source and permissions."""
    if action not in {"prepare", "finalize", "migrate"} or mode not in {
        "preview",
        "apply",
        "verify",
    }:
        raise ValueError(
            "Choose prepare, finalize or migrate and preview, apply or verify."
        )
    if mode == "apply" and confirm is None:
        raise ValueError(
            "Applying a DevOps change requires an explicit approval callback."
        )

    def approve(description):
        if mode != "apply" or confirm is None:
            raise RuntimeError("A read-only DevOps operation attempted a change.")
        allowed = confirm(description)
        if allowed:
            _main(ado, repo, commit)
        return allowed

    ado = DevOps(organization, project, confirm_write=approve)
    project_row, repo = _source(ado, repository, commit)
    folder = normalize_folder(folder)
    expected = (
        {**settings, "RUNTIME_CLIENT_ID": azure["runtimeClientId"]} if azure else {}
    )
    if (
        set(expected) != GROUP_SETTINGS
        or any(
            not isinstance(v, str) or not v.strip() or is_placeholder(v)
            for v in expected.values()
        )
        or azure["subscriptionId"] != settings["ADF_SUBSCRIPTION_ID"]
    ):
        raise ValueError(
            "Provide the eight private settings and matching Azure resource handoff, including the runtime client ID."
        )
    factory = f"/subscriptions/{azure['subscriptionId']}/resourceGroups/{settings['ADF_RESOURCE_GROUP']}/providers/Microsoft.DataFactory/factories/{settings['ADF_FACTORY_NAME']}"
    if azure["factoryId"].casefold() != factory.casefold():
        raise ValueError(
            "The Azure factory resource does not match the private settings."
        )
    if action == "migrate":
        return _migrate(
            ado,
            project_row,
            repo,
            folder,
            commit,
            azure,
            expected,
            mode=mode,
            confirmed_check_id=confirmed_check_id,
            archive_folder=archive_folder,
            legacy_id=legacy_id,
            publisher_run_id=publisher_run_id,
            publisher_definition_id=publisher_definition_id,
            publisher_yaml=publisher_yaml,
            publisher_pool=publisher_pool,
            agent_fenced=agent_fenced,
            publisher_unused=publisher_unused,
        )
    group = _group(ado, project_row)
    if group:
        _values(group, expected, complete=False)
    state = inspect_folder(ado, folder, repo["name"])
    ep = _endpoint(ado, project_row, azure)
    if action == "prepare":
        if state.children:
            raise ValueError(f"The folder {folder} contains nested folders.")
        ids = {}
        if state.managed:
            ids = _pair(ado, folder, repo)
        elif state.definitions:
            found = {r["name"]: r["id"] for r in state.definitions}
            if (
                not resume_ids
                or found != resume_ids
                or len(found) != len(state.definitions)
                or not all(
                    matches_definition(r, folder, repo) for r in state.definitions
                )
            ):
                raise ValueError(
                    f"The folder {folder} contains an unapproved or partial enrollment {found}. Use migration for the legacy trio, or explicitly reconcile IDs for an interrupted enrollment."
                )
        if ep:
            _trust(ado, ep, ids, group, expected, confirmed_check_id)
        print(
            f"DevOps prepare for {folder}: deploy {PRODUCT_PIPELINES[DEPLOY]}, smoke {PRODUCT_PIPELINES[SMOKE]}; {'reuse' if ep else 'create'} manual ARM endpoint {ENDPOINT}."
        )
        print(
            "Review who can edit or use this service connection and whether classic pipelines can use it in Project settings. The pipeline permission inventory covers YAML authorizations."
        )
        if mode == "preview" and not ids:
            show_enrollment_commands(
                ado,
                folder,
                repo,
                {
                    n: p
                    for n, p in PRODUCT_PIPELINES.items()
                    if not resume_ids or n not in resume_ids
                },
            )
        if not ids or not ep:
            if mode == "verify":
                raise ValueError(
                    "The two release definitions and the endpoint must already exist for verification."
                )
            if mode == "preview":
                return {"trustBindingReady": False}
        if not ids:
            enroll_definitions(ado, folder, repo["name"], resume_ids=resume_ids)
            ids = _pair(ado, folder, repo)
        fresh = ep is None
        if fresh:
            ep = _endpoint(ado, project_row, azure, create=True)
        if ep is None:
            raise RuntimeError("The release endpoint is missing after preparation.")
        _trust(ado, ep, ids, group, expected, confirmed_check_id, fresh=fresh)
        _main(ado, repo, commit)
        return _handoff(ado, project_row, repo, folder, commit, azure, ids, ep)
    if not state.managed or not ep:
        raise ValueError(
            "Prepare the DevOps release folder and endpoint before finalizing."
        )
    ids = _pair(ado, folder, repo)
    actual = _handoff(ado, project_row, repo, folder, commit, azure, ids, ep)
    if not devops or any(devops.get(k) != v for k, v in actual.items()):
        raise ValueError(
            "The approved DevOps handoff no longer matches the endpoint, source and definition IDs."
        )
    _ready_bindings(azure, actual, ci, runtime, snowflake, settings)
    endpoint_grants = _trust(
        ado, ep, ids, group, expected, confirmed_check_id, allow_pending=True
    )
    release_ids = set(ids.values())
    group_grants = ado.permitted("variablegroup", group["id"]) if group else set()
    if group_grants - release_ids:
        raise ValueError(
            "The Library group authorizes extra pipelines. Complete legacy migration or review it with its owner."
        )
    eid = ep["endpointId"]
    check = ado.main_control(
        "endpoint",
        eid,
        ENDPOINT,
        apply=mode == "apply",
        confirmed_id=confirmed_check_id,
    )
    missing = _values(group, expected, complete=False) if group else set(expected)
    complete = bool(
        check
        and not missing
        and group_grants == release_ids
        and endpoint_grants == release_ids
    )
    print(
        f"DevOps release permissions for {folder}: endpoint {eid}, release IDs {sorted(release_ids)}, Library settings to add {sorted(missing)}, main check {check['id'] if check else None}."
    )
    if mode == "verify" and not complete:
        raise ValueError("DevOps release resources have outstanding changes.")
    if mode == "preview" or complete:
        return {**actual, "releaseReady": complete}
    group = _write_group(ado, project_row, group, expected)

    def recheck_bindings():
        current_project, current_repo = _source(ado, repository, commit)
        if (
            current_project["id"] != project_row["id"]
            or current_repo["id"] != repo["id"]
            or _pair(ado, folder, current_repo) != ids
            or _endpoint(ado, current_project, azure) != ep
        ):
            raise ValueError(
                "The release definitions, repository or endpoint changed during finalization."
            )
        current_group = _group(ado, current_project)
        if not current_group or current_group["id"] != group["id"]:
            raise ValueError("The Library group identity changed during finalization.")
        _values(current_group, expected, complete=True)
        if (
            not check
            or ado.main_control(
                "endpoint", eid, ENDPOINT, apply=False, confirmed_id=confirmed_check_id
            )
            != check
        ):
            raise ValueError(
                "The branch control changed during finalization. Verify its current revision and enabled state."
            )

    def before_endpoint_grant():
        recheck_bindings()
        if ado.permitted("variablegroup", group["id"]) != release_ids:
            raise ValueError(
                "The Library permissions changed before endpoint authorization."
            )
        if ado.permitted("endpoint", eid) != endpoint_grants:
            raise ValueError("The endpoint permissions changed before authorization.")

    ado.authorize(
        "variablegroup",
        group["id"],
        sorted(release_ids),
        exclusive=True,
        before_send=recheck_bindings,
    )
    ado.authorize(
        "endpoint",
        eid,
        sorted(release_ids),
        exclusive=True,
        before_send=before_endpoint_grant,
    )
    recheck_bindings()
    if (
        ado.permitted("endpoint", eid) != release_ids
        or ado.permitted("variablegroup", group["id"]) != release_ids
    ):
        raise RuntimeError(
            "Final readback of release access failed. Reconcile this installation before running any release."
        )
    return {**actual, "releaseReady": True}


def _publisher(ado, repo, folder, commit, definition_id, run_id, yaml_path, pool):
    if not definition_id or not run_id or not pool or pool.casefold() == BOOTSTRAP_POOL:
        raise ValueError(
            "Provide the separately qualified documentation publisher definition, successful run and independent pool before disabling a used legacy publisher."
        )
    row = ado.request(f"build/definitions/{int(definition_id)}")
    source = row["repository"]
    if (
        row["id"] != definition_id
        or source["id"] != repo["id"]
        or row["process"].get("type") != 2
        or "/" + row["process"]["yamlFilename"].lstrip("/") != yaml_path
        or row["path"].casefold() == folder.casefold()
        or row["path"].casefold().startswith(folder.casefold() + "\\")
        or row.get("queueStatus") != "enabled"
    ):
        raise ValueError(
            "The publisher must have its own enabled definition, folder and reviewed YAML in the private repository."
        )
    document = yaml_parser().safe_load(
        _item(ado, repo, commit, yaml_path, contents=True)["content"]
    )
    candidates = []
    for job in document.get("jobs", []):
        dispatch = job.get("pool", document.get("pool", {}))
        if dispatch != {"name": pool}:
            continue
        candidates.extend(
            step.get("displayName")
            for step in job.get("steps", [])
            if step.get("bash", "").strip() == "python3 scripts/publish_docs.py"
            and step.get("displayName")
        )
    if not candidates:
        raise ValueError(
            "The reviewed publisher YAML does not run the public-site publisher on the independent pool."
        )
    build = ado.request(f"build/builds/{int(run_id)}")
    if (
        build.get("id"),
        build.get("status"),
        build.get("result"),
        build.get("reason"),
        build.get("sourceBranch"),
        build.get("sourceVersion"),
        build["definition"].get("id"),
        build["repository"].get("id"),
    ) != (
        run_id,
        "completed",
        "succeeded",
        "manual",
        "refs/heads/main",
        commit,
        definition_id,
        repo["id"],
    ):
        raise ValueError(
            "The replacement publisher run did not succeed manually from the approved private main revision."
        )
    timeline = ado.request(f"build/builds/{run_id}/timeline")["records"]
    if not any(
        r.get("type") == "Task"
        and r.get("name") in candidates
        and r.get("state") == "completed"
        and r.get("result") == "succeeded"
        for r in timeline
    ):
        raise ValueError(
            "The publisher run did not execute its publication and live-readback task successfully."
        )


def _outstanding(ado, legacy_id):
    rows = ado.list_items(
        f"build/builds?definitions={legacy_id}&$top=100",
        purpose="Read every build admitted to the exact legacy definition, including waiting and running work.",
    )
    return [int(b["id"]) for b in rows if b.get("status") != "completed"]


def _confirm_unused_publisher(ado, legacy_id):
    runs = ado.list_items(
        f"build/builds?definitions={legacy_id}&$top=100",
        purpose="Check whether the legacy definition used its optional documentation publisher.",
    )
    for build in runs:
        run = ado.request(f"pipelines/{legacy_id}/runs/{build['id']}")
        params = run.get("templateParameters")
        if not isinstance(params, dict) or params.get("phase") not in {
            "preview",
            "foundation",
            "complete",
        }:
            raise ValueError(
                "The legacy history includes a documentation publication or an unclassified run. Qualify an independent publisher before retirement."
            )


def _update_legacy(ado, legacy, repo, source, *, archive=None):
    number = legacy["id"]
    route = f"build/definitions/{number}"
    row = ado.request(route)
    if (
        row.get("revision") != legacy.get("revision")
        or not isinstance(row.get("revision"), int)
        or not matches_definition(row, source, repo, LEGACY_PIPELINE)
    ):
        raise ValueError(
            "The legacy definition changed before its update. Review the current revision."
        )
    if archive and row.get("queueStatus") != "disabled":
        raise ValueError("The legacy definition must remain disabled before archiving.")
    changes = {"path": archive} if archive else {"queueStatus": "disabled"}
    purpose = (
        f"Archive disabled definition {number} in {archive}, preserving its ID and history."
        if archive
        else f"Disable admissions to legacy definition {number} at {source}."
    )
    ado.request(route, "PUT", {**row, **changes}, private_body=True, purpose=purpose)
    result = ado.request(route)
    if (
        result.get("id") != number
        or result.get("queueStatus") != "disabled"
        or not matches_definition(result, archive or source, repo, LEGACY_PIPELINE)
    ):
        raise RuntimeError(
            "DevOps did not confirm the requested state and location of the legacy definition."
        )
    return result


def _remove_permission(ado, kind, resource, old_id):
    before = ado.permitted(kind, resource)
    if old_id not in before:
        return
    ado.request(
        f"pipelines/pipelinepermissions/{kind}/{resource}",
        "PATCH",
        {"pipelines": [{"id": old_id, "authorized": False}]},
        version="7.1-preview.1",
        purpose=f"Remove only retired definition {old_id} from {kind} {resource}.",
    )
    if ado.permitted(kind, resource) != before - {old_id}:
        raise RuntimeError(
            "Other pipeline permissions changed during legacy retirement. Review live permissions before continuing."
        )


def _migrate(
    ado,
    project,
    repo,
    folder,
    commit,
    azure,
    settings,
    *,
    mode,
    confirmed_check_id,
    archive_folder,
    legacy_id,
    publisher_run_id,
    publisher_definition_id,
    publisher_yaml,
    publisher_pool,
    agent_fenced,
    publisher_unused,
):
    """Reconcile the legacy bootstrap pipeline and its grants before enrolling the release pair."""
    if not legacy_id or not archive_folder:
        raise ValueError(
            "Pin the legacy definition ID and a separate dedicated archive folder."
        )
    archive = normalize_folder(archive_folder)
    source = folder.casefold()
    dest = archive.casefold()
    if (
        source == dest
        or source.startswith(dest + "\\")
        or dest.startswith(source + "\\")
    ):
        raise ValueError(
            "Choose an archive outside the product folder and its ancestors."
        )
    repo_name = repo["name"]
    catalog = {**PRODUCT_PIPELINES, **LEGACY_PIPELINE}
    state = inspect_folder(ado, folder, repo_name)
    archived = inspect_folder(ado, archive, repo_name)
    legacy = ado.request(f"build/definitions/{int(legacy_id)}")
    moved = legacy.get("path", "").casefold() == dest
    if (
        legacy["id"] != legacy_id
        or not matches_definition(
            legacy, archive if moved else folder, repo, LEGACY_PIPELINE
        )
        or moved
        and legacy.get("queueStatus") != "disabled"
    ):
        raise ValueError(
            "The pinned legacy definition is foreign, was moved or is enabled inside the archive."
        )
    expected_names = set(PRODUCT_PIPELINES if moved else catalog)
    if (
        not state.exists
        or state.children
        or {d["name"] for d in state.definitions} != expected_names
        or len(state.definitions) != len(expected_names)
        or not all(
            matches_definition(d, folder, repo, catalog) for d in state.definitions
        )
    ):
        raise ValueError(
            "The product folder does not contain exactly the expected existing definitions. Preserve all IDs for owner review."
        )
    if archived.children or [r["id"] for r in archived.definitions] != (
        [legacy_id] if moved else []
    ):
        raise ValueError("The archive contains unrelated definitions or folders.")
    releases = {
        r["name"]: r["id"] for r in state.definitions if r["name"] in PRODUCT_PIPELINES
    }
    ids = set(releases.values())
    if any(
        row.get("queueStatus") != "enabled"
        or row["repository"].get("defaultBranch") != "refs/heads/main"
        for row in state.definitions
        if row["name"] in PRODUCT_PIPELINES
    ):
        raise ValueError(
            "The existing release pair must be enabled and bound to private main."
        )
    group = _group(ado, project)
    ep = _endpoint(ado, project, azure)
    if not group or not ep:
        raise ValueError(
            "Migration requires the matching installed release endpoint and Library group."
        )
    _values(group, settings, complete=True)
    if (
        ado.permitted("endpoint", ep["endpointId"]) != ids
        or ado.restrict_main(
            "endpoint",
            ep["endpointId"],
            ENDPOINT,
            apply=False,
            confirmed_id=confirmed_check_id,
        )
        is None
    ):
        raise ValueError(
            "The installed release endpoint must retain its exact pair and an enabled main-branch check."
        )
    group_grants = ado.permitted("variablegroup", group["id"])
    if not ids.issubset(group_grants) or group_grants - ids - {legacy_id}:
        raise ValueError(
            "The installed Library access differs from the release pair and the known legacy ID."
        )
    queues = ado.request("distributedtask/queues?queueName=" + BOOTSTRAP_POOL)["value"]
    if (
        len(queues) != 1
        or queues[0]["name"] != BOOTSTRAP_POOL
        or queues[0]["pool"].get("isHosted")
        or queues[0]["pool"].get("name") != BOOTSTRAP_POOL
    ):
        raise ValueError(
            "Cannot identify the legacy project queue and its self-hosted pool unambiguously."
        )
    queue = queues[0]
    old_queue = ado.permitted("queue", queue["id"])
    pending = _outstanding(ado, legacy_id)
    result = {
        **_handoff(ado, project, repo, folder, commit, azure, releases, ep),
        "legacyId": legacy_id,
        "archiveFolder": archive,
        "archived": moved,
        "pendingBuildIds": pending,
    }
    if mode == "preview":
        print(
            f"Legacy definition {legacy_id}: {legacy.get('queueStatus')} at {legacy['path']}. Pending build IDs: {pending}. Disable admissions, drain, revoke this ID and archive in {archive} only after publisher qualification and agent fencing."
        )
        return result
    if mode == "verify" and not moved:
        raise ValueError("The legacy definition has not yet been archived.")
    if moved and legacy_id not in old_queue | group_grants and not pending:
        if _pair(ado, folder, repo) != releases:
            raise ValueError(
                "The archived installation no longer has the original release pair."
            )
        return result
    if publisher_unused:
        _confirm_unused_publisher(ado, legacy_id)
    else:
        _publisher(
            ado,
            repo,
            folder,
            commit,
            publisher_definition_id,
            publisher_run_id,
            publisher_yaml,
            publisher_pool,
        )
    if not agent_fenced:
        raise ValueError(
            "Confirm that older privileged checkouts and agents have been fenced before disabling the legacy definition."
        )

    def fence():
        agents = ado.request(
            f"distributedtask/pools/{queue['pool']['id']}/agents?includeAssignedRequest=true",
            org=True,
        )["value"]
        if any(
            a.get("assignedRequest")
            or a.get("enabled", True)
            and str(a.get("status", "")).casefold() != "offline"
            for a in agents
        ):
            raise ValueError(
                "The legacy pool has an active or available agent. Its owner must fence it and drain active work first."
            )

    fence()
    if legacy.get("queueStatus") != "disabled":
        legacy = _update_legacy(ado, legacy, repo, folder)

    def drained():
        current = ado.request(f"build/definitions/{legacy_id}")
        tasks = _outstanding(ado, legacy_id)
        if current.get("queueStatus") != "disabled" or tasks:
            raise ValueError(
                f"Legacy admissions must remain disabled and outstanding jobs must finish or be cancelled by their owners. Outstanding IDs: {tasks}."
            )
        return current

    drained()
    if mode == "verify" and (legacy_id in old_queue or legacy_id in group_grants):
        raise ValueError(
            "The archived legacy definition still has project resource authorizations."
        )
    _remove_permission(ado, "queue", queue["id"], legacy_id)
    _remove_permission(ado, "variablegroup", group["id"], legacy_id)
    if not moved:
        if not archived.exists:
            create_folders(ado, archive)
        if not inspect_folder(ado, archive, repo_name).empty:
            raise ValueError("The archive changed before the move.")
        fence()
        legacy = drained()
        _update_legacy(ado, legacy, repo, folder, archive=archive)
    _main(ado, repo, commit)
    archived = inspect_folder(ado, archive, repo_name)
    if (
        _pair(ado, folder, repo) != releases
        or archived.children
        or [r["id"] for r in archived.definitions] != [legacy_id]
        or ado.permitted("queue", queue["id"]) != old_queue - {legacy_id}
        or ado.permitted("variablegroup", group["id"]) != ids
        or ado.permitted("endpoint", ep["endpointId"]) != ids
    ):
        raise RuntimeError(
            "Final cutover readback differs from the approved release IDs, archive or resource grants."
        )
    drained()
    return {**result, "archived": True, "pendingBuildIds": []}
