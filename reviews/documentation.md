# Documentation review

This was the review for the first public release. It missed a Linux-only prerequisite in the bootstrap tutorial. The [subsequent evidence audit](documentation-audit.md) records the correction, the native macOS job and the checks repeated against the published guides.

The documentation began after the hosted DCM deployment, its empty follow-up plan, and two caller-role checks against the separate classic Data Factory fixture. One ADF run succeeded with a single filename. Another returned an intentional failure with two filenames and nested parameters. Azure Resource Manager confirmed the same run IDs and outcomes. A subsequent hosted check read the failed run again without starting another run.

The site has two tutorials, four how-to guides, two reference pages, an explanation and a landing page. The reviews use Diátaxis to distinguish the reader's purpose and FastAPI's tutorial style to pair runnable examples with expected results. [Diátaxis](https://diataxis.fr/) · [FastAPI tutorial](https://fastapi.tiangolo.com/tutorial/first-steps/)

## Pass 1 · Plan the reader journeys

| Reviewer | Change requested |
| --- | --- |
| Azure and Entra | Trace the two identities separately, use service-returned federation metadata, and distinguish role-definition scope from the factory-level assignment. List the Azure, Entra, DevOps and Snowflake administrators involved. |
| Snowflake | Start the WIF lesson with a saved-procedure status lookup. Compare public trust metadata, document the private worker and distinguish the assertion audience from the ARM access-token scope. |
| Architecture and usability | Give the installation tutorial a verifiable endpoint. Explain the GUI folder, private variables, team role handoff and branch controls at the stage where an operator needs them. |
| Documentation | Offer one starting point for operators and one for SQL callers. Keep the fixture independent and teach the exchange through observable steps. Use a static diagram and describe its signals in text. |

## Pass 2 · Check drafts against the implementation

| Reviewer | Evidence and corrections |
| --- | --- |
| Azure and Entra | Compared the CLI examples with the installed role, managed identities, endpoint and Library. Corrected the description of who supplies the CI assertion, who writes its temporary file, and which metadata diagnoses a mismatch. Verified the diagram's two token destinations. |
| Snowflake | Compared the saved SQL/Python behavior, role grants, error paths and both token exchanges with the examples. Added a Query History diagnosis path, the assigned account role, and the status-only path for a cancelled ADF run. |
| Documentation | Checked the ten topics, SQL/Python examples, WIF claims and navigation. Switched the Azure factory readback to JSON so the operator actually sees the resource ID. Added the public maintainer phase to the settings reference. |
| Architecture and usability | Exercised the Git import between object formats and checked the operator path, job authorization and PNG. Clarified the application-role handoff, the status-only smoke check, and how to isolate the documentation publisher's agent. |

## Pass 3 · Follow the rendered guides

| Reviewer | Final check |
| --- | --- |
| Azure and Entra | Approved all ten rendered pages. Checked both token recipients, principal and client IDs, exact factory scope, permission commands, both TLS destinations, and on-demand demo cost guidance. Opened the PNG from each of its three embeds. |
| Snowflake | Approved the rendered WIF lesson and its copyable examples. Checked caller and owner roles, cancellation handling, Entra and ARM requests, certifi and Query History. Compared 71 rendered code blocks with Markdown and ran 31 procedure, federation and smoke tests. |
| Architecture and usability | Approved both operator paths, GUI enrollment, status-only smoke test and isolated publisher. Verified internal navigation and tested the mobile and desktop presentation. |
| Documentation | Completed the first WIF tutorial call against the saved live Python procedure as the caller role with secondary roles disabled. Its five fields agreed with the independently captured Azure response. Verified ten pages on desktop and mobile, copyable examples and the 1920 × 1368 PNG. |

The strict build passed. A whole-site link check resolved 792 local file and fragment references across the ten content pages and the generated 404 page. All four reviewers approved the candidate.

## Reproduce the site checks

Run `uvx --from zensical==0.1.5 zensical build --clean --strict`. From the resulting site, open both tutorials, copy a SQL example, open the PNG at its full resolution and follow the header's repository link. The manual Azure Pipelines publication job checks the resulting files and compares the live home page, WIF tutorial and PNG byte for byte with the build. [Publisher](../scripts/publish_docs.py) · [Publication guide](../docs/how-to/publish-docs.md)
