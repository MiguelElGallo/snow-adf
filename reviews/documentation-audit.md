# Documentation evidence audit

The original deployment tutorial required a Linux machine for bootstrap. We checked the public release at `86f5aa7`, traced its instructions to the implementation and repeated the uncertain steps. The audit covered the ten site pages, README, original plan, earlier review, setup prompts and architecture diagram.

## What ran where

| Operation | Evidence | What an installer can rely on |
| --- | --- | --- |
| Native macOS bootstrap | A native ARM64 Azure Pipelines agent 5.282.0 ran the shipped `preview` on a Mac. Its Python process completed 27 administrative reads, printed four proposed changes, and applied none. The temporary registration was removed. | An existing Mac can run the private bootstrap agent under an OS user with Azure CLI access and a Snowflake connection that selects `ACCOUNTADMIN`. This retest exercised preview. |
| Original administrative setup | A temporary Ubuntu 24.04 container accepted the job. A local helper checked the Azure DevOps run and commit and executed the administrative Python on the Mac with the operator’s authenticated CLIs. | The original apply proves the administrative workflow worked. Its job record alone cannot establish that the Python ran in Linux. |
| Routine deployment and smoke tests | The Azure DevOps initialization logs identify Microsoft-hosted Ubuntu 26.04 for the DCM deployment and both successful smoke jobs. Azure confirmed a successful ADF run and a deliberately failed one. | Ordinary jobs default to `ubuntu-latest`. When choosing a custom pool, the current release template requires a Linux agent. The installed Snowflake procedures run in Snowflake. |
| Hosted bootstrap | The installer rejects a Microsoft-hosted pool for `snow-adf-bootstrap`. The shipped job expects existing administrative CLI sessions. Microsoft-hosted jobs receive a fresh VM. | Hosted bootstrap would require different enrollment, routing and a preauthorized administrative sign-in. Selecting a different VM image is insufficient. |

[Bootstrap job](../.ado/bootstrap.yml) · [Pool check](../scripts/register.py) · [Release job](../.ado/templates/release-job.yml) · [Microsoft macOS agents](https://learn.microsoft.com/en-us/azure/devops/pipelines/agents/osx-agent?view=azure-devops) · [Microsoft-hosted agents](https://learn.microsoft.com/en-us/azure/devops/pipelines/agents/hosted?view=azure-devops)

## Page-by-page evidence

| Page | Check and finding |
| --- | --- |
| [Overview](../docs/index.md) and [README](../README.md) | Followed the two reader journeys and repository links. The operator’s workstation, bootstrap agent, hosted release job and runtime procedure have different jobs. |
| [Deploy and verify](../docs/tutorials/deploy-and-run.md) | Ran the native Mac preview and checked the original administrative and hosted job logs. Replayed importing the public SHA-256 source into an empty SHA-1 repository. A previous ADF run is needed for status verification and can be obtained after installation. |
| [Trace Snowflake federation](../docs/tutorials/snowflake-wif.md) | Read a saved ADF run through the Python Connector using the caller role with secondary roles disabled. All five returned fields matched the independently captured ARM response. Read the stable secret’s public issuer and subject and compared them with the runtime credential. |
| [Configure identity and access](../docs/how-to/identity-access.md) | Read both managed identities, their federated credentials, assignment scopes and the runtime role definition. Distinguished what the installer reads from a full directory access review. |
| [Register Azure Pipelines](../docs/how-to/enroll-pipelines.md) | Verified the three installed product definitions. In a separate empty GUI folder, ran the three published `az pipelines create` commands and read back the repository, branch and exact YAML paths. They queued zero runs. The pool, service connection and Library group permission lists stayed unchanged. Removed the test definitions and folder and verified their absence. Also replayed the import into a populated repository with colliding files. |
| [Troubleshoot](../docs/how-to/troubleshoot.md) | Compared the historical native secret-accessor and Entra transport failures with Query History. The operator’s stored-procedure diagnostic identified TLS verification code 20. The saved worker uses an explicit certifi CA context, and its authenticated two-host request succeeded. |
| [Publish the documentation](../docs/how-to/publish-docs.md) | Rebuilt the exact public revision and matched all ten public HTML pages, CSS and PNG byte for byte. Exercised first and repeat publication against a temporary Git repository with the real renderer. The original live publication used an authenticated maintainer GitHub CLI session. |
| [Installation settings](../docs/reference/settings.md) | Checked the public model against the private group, verified the local YAML/JSON file permissions, and replayed the refusal to retarget an existing installation. Confirmed the difference between selecting `ACCOUNTADMIN` and having that role available. |
| [Stored procedure reference](../docs/reference/procedures.md) | Read the deployed signatures and grants. Verified status through the caller role. A Snowflake-only Python probe showed where a nested high-precision decimal loses digits. The reference explains how passing a string preserves the exact value. |
| [How federation works](../docs/explanation/federation.md) | Verified two different trusts and the distinction between assertion audience and ARM scope. Inspected DCM history under the release owner. Re-exported the diagram with the documented tool and matched the original 1920 × 1368 PNG byte for byte. |

The [original plan](../PLAN.md) and [first review](documentation.md) now identify their historical scope. The wizard’s empty-pool message gives both macOS and Linux installation instructions.

## Independent review and retest

The review began with the published instructions, continued with targeted tests of claims that lacked evidence, and ended with a cross-check of the corrected guides. The federation tutorial received three passes covering the sequence and token recipients, the deployed identities and caller behavior, and the final reader-facing explanation.

| Reviewer | Evidence checked |
| --- | --- |
| Azure DevOps and Entra | Agent timelines, both managed identities, both federated credentials, assignment scopes and the project’s actual branch checks. |
| Snowflake | Deployed procedure definitions, role grants, the caller’s five returned fields, the certifi context and the handling of nested JSON numbers. |
| Architecture | Operator, administrator, release and caller responsibilities. Replayed adoption into both empty and populated private repositories and traced which commit each job consumes. |
| Documentation | Followed both Diátaxis tutorial journeys through the rendered site, exercised the SQL copy button and opened the full-resolution diagram. |
| Cross-page coherence | Compared the README, wizard, guides and historical records. Checked live external sections and verified that the corrected guides agree on source commits, pools and branch policies. |
| Shell and CLI | Exercised the three manual registration commands in Azure DevOps, checked the bindings and access lists, and verified cleanup. |

The documented unit-test command passed all 73 tests. Ruff lint, Ruff formatting and ty passed. Zensical 0.1.5 built all ten pages and the generated 404 page. All 796 internal file and section references resolved. Chromium opened each guide on a 1440-pixel desktop and a 390-pixel mobile viewport.

## Limits an operator should know

- **Branch controls.** The installed queue and service connection had enabled checks allowing `refs/heads/main`. Their policy did not require a reviewer. A local reproduction with a disabled check showed that the current installer will reuse matching branch settings without checking enablement. Verify **Approvals and checks** on each resource and configure the repository’s reviewer policy separately.
- **Permissions.** The factory-level Azure assignment covers all pipelines in that factory. The published role queries describe the assignments they examine. The account-role test verified direct, caller-only execution and separately observed an existing parent that inherited both caller and owner roles. No ordinary application team was granted access during this audit.
- **Inputs and results.** Smoke-job queue parameters are visible to users who can inspect the run. Supply non-secret values. Tests exercised real `Succeeded` and `Failed` ADF runs. Other documented states follow the ARM contract and local status-handling tests.
- **DCM and costs.** The original hosted release applied the project and produced an empty follow-up plan. Bootstrap preview displays the proposed inline egress plan. Bootstrap `complete` runs it to check external-access capability before applying those objects. The demo resource inventory showed an on-demand control-flow fixture. Charges depend on activity execution, monitoring and the actual workload.

## Reproduce the local checks

From the repository root, run the tests and the strict documentation build. The test command supplies the same YAML dependency as the setup wizard.

```bash
uv run --python 3.13 --with PyYAML==6.0.2 python -m unittest discover
uvx --from zensical==0.1.5 zensical build --clean --strict
```

For a live check on your installation, queue bootstrap `preview`, record its worker name and review the job log. Find an existing run in **Data Factory Studio → Monitor → Pipeline runs**. Use its UUID for the Snowflake caller check. To compare all five returned fields, read the same run from the ARM API. [Deployment tutorial](../docs/tutorials/deploy-and-run.md) · [Caller tutorial](../docs/tutorials/snowflake-wif.md) · [ADF pipeline run GET](https://learn.microsoft.com/en-us/rest/api/datafactory/pipeline-runs/get)
