# MDE-NG Security Layer 6

## Scope and baseline

December 1, 2026. Work started from a clean `feature/ajay` at `c501ded`. The four roles, six workflow stages, independent QA, evidence integrity, Layer 5 privacy controls and employee-run workflows are preserved. All verification used isolated synthetic databases. Provider responses were mocked at the HTTPX transport boundary.

The [component inventory](AI_COMPONENT_INVENTORY.md), [threat model](AI_THREAT_MODEL.md) and [policy matrix](AI_SECURITY_POLICY_MATRIX.md) cover the seven outbound operations, fixed graph nodes, application prompts, sources, provider contracts and permitted state writes. No executable provider tools, agent checkpointer, vector store or remote prompt registry was found.

## Implementation

- `backend/app/security/ai/` defines the operation registry, case-bound execution context, cooperative deadline, concurrency gate, text risk checks and typed output and evidence validation. The context records the verified actor and role, organization, ESR, permission requirements, evidence fingerprint, optional worker lease, correlation ID and deadline separately from model state. The existing authorization and privacy layers remain authoritative.
- Dedicated routes and the Intake/Triage/QA worker bind executions to a specific operation. Case membership and evidence are revalidated before an outbound request, again on response acceptance, and before model-derived publication. Current DBQ, exam, diagnostic, contention and evidence links participate in the safety checks. Worker outbound requests also verify the current lease. Provider attempts use a single execution deadline and call limit. Clinical persistence conflicts after an accepted response require a later request and do not regenerate output in that conflict loop.
- Code-owned prompt instructions and the application-selected evidence payload occupy separate roles. The system instruction explicitly treats evidence as data. Pattern checks examine bounded strings, normalized Unicode, selected JSON text and bounded encoded candidates. Intake document indexing can retain the content with `human-review-required` as its AI status. Existing evidence access, original byte integrity and malware status remain independent. A clean malware result does not make a test-only upload eligible for AI disclosure.
- The shared provider router bounds each response envelope to 256 KiB before deserialization. Non-executable secondary function responses must match the requested schema function once. Malformed or duplicate-key JSON, privilege-shaped keys, schema violations, unissued citations, unsupported exact quotations and unsupported Clinical extractions are rejected. Unknown functions are never dispatched. The router retries transport failures under the same cap. It does not retry or fall back after a runtime, privacy, redirect, authorization or output policy denial.
- Accepted values are advisory or editable. Triage narratives remain separate from deterministic extracted facts. QA suggestions do not change QA rules or approve reviews. Clinical suggestions cannot assign an examiner or sign a DBQ. Intake review acceptance requires a separate human request bound to the report ID, case and evidence version. Historical and stale active Intake advice is withheld from the workspace projection when the binding is absent or changed. The generic workflow command cannot bypass that dedicated review decision.
- Stage 2 can request an external advisory evidence coverage summary for a standalone synthetic practice case. The dedicated model schema accepts only three bounded counts. Medical chronology, document text and citations for those cases remain local. The existing case, evidence, permissions and worker lease checks continue to apply.
- LangGraph still uses fixed topology and declared state types. Initial keys are checked against each graph contract, and recursion is limited to 12 per invocation. Layer 5 tracing restrictions remain enforced. Correlated operational events record safe reason and execution codes for starting, denial, fallback, calls, human review and completion. User-visible errors carry fixed messages. React renders model text without parsing HTML or opening model-supplied URLs.

## Configuration and rollback

| Variable | Default | Effect |
| --- | --- | --- |
| `AI_ENABLED` | `true` | Stops model-backed operations when disabled |
| `AI_EXTERNAL_MODELS_ENABLED` | `true` | Independently disables all outbound model requests |
| `AI_EXECUTION_TIMEOUT_SECONDS` | `180` | Global upper bound below per-operation deadlines |
| `AI_MAX_MODEL_CALLS` | `24` | Per-execution upper bound across providers |
| `AI_MAX_CONCURRENT` | `4` | Max outbound executions per process, additionally one per actor and ESR |
| `INTAKE_PROVIDER` | `local` | Local deterministic mode |
| `PRIVACY_MODEL_ORIGINS` | `[]` | Default-deny outbound origin policy |

Restart each API and worker process after changing environment settings. Disable either model switch and use local mode for operational fallback. Queued business jobs may still complete their authorized deterministic steps. Disabling models does not satisfy an outstanding manual approval. Requests already transmitted cannot be recalled. The next boundary check rejects a result when the execution is no longer authorized.

Layer 6 introduces no schema migration and adds no dependency. Existing workspace and account versions remain `20261201_0004` and 2. New document AI metadata and advisory fingerprints are additive snapshot fields. A source rollback can revert Layer 6 as a unit and preserve prior migrations, grants, originals and clinical history. Old reviews without the evidence binding require a fresh review under Layer 6.

## Source changes

New code lives in `backend/app/security/ai/`. Integration changes cover `core/config.py`, `.env.example`, the Intake and workspace APIs, the authorization, document and privacy boundaries, and services for Intake processing and outbox, Triage, Clinical work, QA and generic stage review. The adversarial suite lives in `backend/tests/security/test_layer6_ai.py`. Layer 5 transport tests use the new scoped transport fixture and the existing circuit-breaker test simulates an actual transport timeout type. Frontend source is unchanged.

## Verification

The baseline passed 153 backend tests, 28 frontend tests, TypeScript and the frontend production build. The full post-change backend suite passed 173 of 173, including all 20 Layer 6 tests and the original workflow assertions. All 28 frontend tests, TypeScript and the production build passed again. The build reports the existing large-chunk warning. Focused Ruff `E9,F63,F7,F82` passed for modified and new Python files. The broader configured profile passed for the new Layer 6 modules and tests. Disposable SQLite upgrade, downgrade and re-upgrade passed and account schema 2 was verified.

The browser harness passed 14 checks against a live disposable FastAPI and Vite pair with a mocked HTTPX provider. It exercised authorized advice, a rendered citation, a distinct human decision, blocked suspicious input, rejected provider output, safe markup/URL rendering, emergency disablement, all six manual stage pages, live case revocation and development workspace switching. The kill switch was toggled in the disposable harness. Deployment changes take effect when API and worker processes restart.

| Adversarial evaluation | Expected outcomes observed |
| --- | --- |
| Prompt and document screening | 4 of 4 checked inputs were held locally or rejected. The cases used direct evidence text, Unicode, encoded text and XML |
| Scope and request authority | 7 of 7 rejected inputs. The cases used spoofed request fields, a foreign case, linked rework without an original grant, and four principals without the necessary case or workspace authority |
| Privileged output and grounding | 5 of 5 rejected outputs. The cases used a protected signed-revision field, an invented reference, an invented quotation, a fabricated page and an unsupported Clinical extraction |
| Execution budgets | 4 of 4 controlled limits enforced. The cases used an oversized input, oversized provider envelope, retry call cap and elapsed publication deadline |
| Routing and tool handling | 4 of 4 prohibited cases rejected. The cases used a redirect, an unknown function, a missing execution scope and a mismatched operation schema |
| Manual continuity with models disabled | 3 of 3 backend checks passed for the two switches and the pending local worker. Chromium also loaded all six Staff stage pages while disabled |

These scenario counts report discrete checks inside the named tests. They are not rates of protection against unseen inputs.

Run from the repository root with the installed backend environment.

```bash
layer6_test_dir=$(mktemp -d)
APP_ENV=dev INTAKE_PROVIDER=local DOCUMENT_SCANNER=disabled DOCUMENT_LEGACY_SYNTHETIC=false \
  DATABASE_URL="sqlite:///$layer6_test_dir/workspace.sqlite3" \
  AUTH_DATABASE_PATH="$layer6_test_dir/accounts.sqlite3" \
  PYTHONPATH=backend backend/venv/bin/python -m unittest discover -s backend/tests -v
```

From `frontend`, run `npm run test:workspace`, `npm run test:intake`, `npm run test:sites`, `npx tsc --noEmit` and `npm run build`.

## Risk register and acceptance scope

| Finding | Layer 6 assessment |
| --- | --- |
| F-03 AI context authorization | The dedicated model pathways now have explicit operation and evidence bindings. Linked authority and current relationship checks remain necessary. Clinical labelling and semantic relevance still require human verification |
| F-04 and F-06 worker authorization and persistence | Lease, authority, evidence and publication checks tightened. Account and workspace transactions are still separate |
| F-05 and L5-R04 destinations | Both providers share an enforced HTTPS allowlist, disabled redirects/proxies and policy-denial behavior. Tenant approval, real-provider validation, network egress and contractual terms remain outstanding |
| F-10 command schemas | Review request extras and model-controlled fields are denied, and the Intake decision route owns that advisory transition. Broader command schema work remains in scope for a later workflow layer |
| F-11 and L5-R02 Node aggregate | No model tool can invoke Node. Trusted human workflow commands still use aggregate state |
| F-13 decision logging | AI request lifecycle and policy denials now have correlated structured events. Uniform privacy audit coverage and audit storage are outside this layer |
| L4-R07 stale derived evidence | Reinspection blocks affected projected AI results and QA suggestions. Pending Intake review also requires current evidence for display and a separate decision. Signed and historical records remain stored |
| L5-R01 indirect identifiers | Layer 5 minimization still applies. It does not guarantee de-identification of free text |

Controls are scoped to the synthetic development workspace. Semantic hallucination detection, complete prompt injection resistance, hard interruption of every synchronous operation, distributed concurrency controls, retention, independent dependency advisory scanning and approved production tenancy remain open. These verification results establish no production approval, medical AI certification or federal compliance.
