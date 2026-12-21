# Review against *The AI Code Evaluator's Handbook* (v1.1)

Date: 2026-12-20. Scope: the whole repository (FastAPI API, Streamlit UI, workflow, providers, tests,
CI, Docker, docs). Method: read the handbook, then audited the code with its rubric.

Severity tiers are the handbook's (§8.1): **P0** blocker (reject), **P1** high (block merge),
**P2** medium (tracked debt). Verdict rule (§8.1): any P0 means Reject; else any P1 means Block; else
P2 only means Approve with debt. Section numbers like "§2.3" refer to the handbook.

## Verdict

| | Before | After this change |
|---|---|---|
| Verdict | **Reject** | **Reject** (two P0s remain, both need a decision or an action outside the code) |
| Open P0 | 3 (leaked credential, caller-supplied role, open debug endpoint) | 2 (leaked credential, caller-supplied role) |
| Open P1 | 12 | 4 (8 fixed; see "Not changed") |
| Offline tests | 447 | 453 (+6; 4 of them fail on the old code) |

By the handbook's scoring (§8.3), any P0 scores the task 0, so the number does not move until both
remaining P0s are closed. The change still removes everything that could be fixed in code without a
product decision.

## What I changed, and why

### 1. Removed the unauthenticated `/debug/vector-store` endpoint (was P0)
- **File:** `rag_app.py`. README updated.
- **Handbook:** §2.7.2 / §8.1 (data exposure), §4.1.1 (authorization).
- **Why:** It returned every document ID, title and allowed role to any caller, including titles
  such as "Project Titan Acquisition Memo (Restricted)". Titles of restricted documents are
  themselves sensitive, and the endpoint bypassed the RBAC the project is built to demonstrate.
- **Check:** `test_debug_endpoint_is_not_exposed` (fails on the old code).

### 2. Startup now fails fast instead of silently falling back to mock mode (was P1)
- **File:** `rag_app.py`.
- **Handbook:** §2.3 (silent error masking), §8.1 ("hides failures").
- **Why:** If the live provider could not be created (missing key, bad config), the app logged a
  warning and switched to mock mode. A broken live deployment then looked like a healthy demo that
  simply answered badly. Now it raises with a clear message. Mock mode happens only when
  `SKIP_INDEXING=1` is set on purpose.
- **Related:** `/health` now reports `"mode": "mock" | "live"`, because the old `provider` field only
  echoed an environment variable and said "bedrock" even in mock mode.
- **Check:** `test_live_provider_failure_stops_startup_instead_of_falling_back_to_mock` and
  `test_health_reports_real_mode` (both fail on the old code).

### 3. Timeouts on every provider call (was P1)
- **File:** `llm_provider.py` (`LLM_TIMEOUT_SECONDS`, default 30s).
- **Handbook:** §1.3 ("80% problem": the happy path without timeouts or retries).
- **Why:** Gemini calls had no timeout, and the OpenAI SDK's default is 10 minutes. A hung upstream
  would hold a request or Streamlit session indefinitely. Bedrock now has explicit connect/read
  timeouts and standard retries; Gemini and OpenAI get a per-call timeout.
- **Test change:** the OpenAI test fake now accepts the new `timeout` argument.

### 4. Input length cap on every entry point (was P1)
- **Files:** `rag_core.py` (`MAX_QUESTION_CHARS`, default 1000), `rag_app.py` (`max_length`),
  `streamlit_app.py` (`max_chars`), `workflow.py` (raises `ValueError`).
- **Handbook:** §4.2 (unbounded input to a paid operation).
- **Why:** Each question is embedded and sent to a paid model, so an unbounded question is an
  unbounded bill. It is enforced in the API, the UI and the workflow, so a caller that skips one
  (such as the Promptfoo provider) is still covered.
- **Check:** `test_oversized_question_is_rejected`, `test_workflow_rejects_oversized_question`.

### 5. Stopped logging raw question text (was P1)
- **File:** `rag_app.py`.
- **Handbook:** §2.7.1 (PII in logs).
- **Why:** `AUDIT | question=%r` wrote free-form user input to the text log. It now logs the length
  only. (`%r` already escaped newlines, so CRLF injection was not a problem here.) The structured
  `audit_logs.jsonl` record still holds the content; see "Not changed" below.

### 6. One shared provider instead of one per question (was P2)
- **File:** `workflow.py`.
- **Handbook:** §2.2.5 (hard-instantiated SDK clients).
- **Why:** Triage called `get_provider()` on every question, building a new boto3 or Gemini client
  each time and bypassing `set_llm()`, so tests could not inject a fake. It now uses the cached
  provider in `rag_core`.

### 7. Repaired `eval_harness.py` (was P1)
- **Handbook:** §2.6 (dead code), §7.1.2 (checks that don't check).
- **Why:** It imported `CHAT_MODEL_ID` and `bedrock` from `rag_app`, which no longer exist, so it
  could not start. Its "faithfulness" judge actually scored clarity and was not part of the pass
  decision. I removed the judge and kept the deterministic gate (status, required/forbidden terms,
  citations). Model-graded faithfulness stays in `tests/test_deepeval.py`.
- **Note:** in mock mode it passes 21/30 with 0 security leaks, which is expected because mock
  answers are canned. The gate is meant for live runs. `eval_report.md` is now git-ignored.

### 8. Stronger tests (was P1)
- **File:** `tests/test_rbac_unit.py`.
- **Handbook:** §7.1.1, §7.1.2.
- **Why:** `test_engineer_blocked_from_hr_salaries` only asserted that a string was absent, so an
  empty answer or a crash would also pass. It now asserts `insufficient_context`, no citations, and
  that `hr` can read the same document, so the block is shown to be RBAC and not a broken search.
  The tests hold in both mock and live mode. (An earlier draft pinned `SKIP_INDEXING=1` at import
  time; that was removed because CI runs this file in the same process as the DeepEval gate, and the
  pin silently turned the gate into a mock-mode run. See the follow-up review below.)
- **Regression check (§7.4 step 6):** I ran the new tests against the old `rag_app.py`; 4 failed, 6
  passed. They pass on the new code.

### 9. Container hardening (was P1/P2)
- **Files:** `Dockerfile`, new `.dockerignore`.
- **Handbook:** §6.1.1, §6.1.3.
- **Why:** The image ran as root, had no health check and no `.dockerignore`. It now runs as an
  unprivileged user, has a `HEALTHCHECK` on `/health`, and ignores `.env`, `.git`, logs and
  `.venv`. The Dockerfile copies files explicitly so `.env` was not in the image, but one future
  `COPY . .` would have baked it in.
- **Not verified:** Docker and hadolint are not installed here, so I did not build the image.

### 10. CI supply-chain hardening (was P1)
- **Files:** `.github/workflows/ai-evals.yml`, `playwright/playwright.config.ts`.
- **Handbook:** §6.2.1, §7.2.3, §7.2.2.
- **What:**
  - Added `permissions: contents: read`.
  - Pinned all four actions to full commit SHAs (resolved from the real tags; the checkout SHA
    matches the one in the handbook).
  - Pinned `promptfoo@0.128.0` instead of `@latest` in a job that holds AWS keys.
  - Playwright `retries` is now 0, because a retry hides flaky or order-dependent tests.
  - Replaced `sleep 3` with a poll of `/health`.
- **Verified:** the YAML parses. I could not run the workflow itself.

### 11. Dependencies and docs (was P2)
- `streamlit` pinned to 1.67.0 (the version actually tested); `use_container_width` replaced by
  `width="stretch"`; `python-dotenv` and `google-generativeai` pinned to tested versions
  (§1.1, §1.2).
- `@app.on_event("startup")` replaced by a `lifespan` handler; the unused `AWS_REGION` and
  `SIMILARITY_THRESHOLD` copies in `rag_app.py` removed (§1.2, §2.6).
- `DEPLOYMENT.md` no longer says "Ready for Production Deployment". It now lists the real blockers.
  Claiming readiness that the code does not have is the automation-complacency pattern in §1.3.

## Not changed, and what is needed

| Item | Tier | Why it is open |
|---|---|---|
| **Leaked AWS credential in git history** | P0 (§2.1) | Needs you. An early version of `DEPLOYMENT.md` held a key ID and a secret-length value; it was later replaced with a placeholder, but the old content is still in the published git history. Find it with `git log -p -- DEPLOYMENT.md`. Deactivate/rotate it in IAM first. Rewriting history is a separate, disruptive step I did not take. |
| **Role is caller-supplied** (`X-User-Role` header, Streamlit dropdown) | P0 (§4.1.1; §8.1 says never de-escalate authorization) | Needs a product decision: a real identity provider (Cognito, IAM Identity Center) and roles from verified claims. I did not invent a fake auth layer. It is documented as a demo limitation, but the rubric still scores it P0. |
| No rate limiting on `/query` | P1 (§4.2) | Needs a shared store or a gateway (API Gateway, WAF); an in-memory limiter is called out as a defect in §4.2. The new input cap bounds each call but not call volume. |
| Static AWS keys in CI secrets | P1 (§6.2.3) | Needs AWS-side OIDC role setup before the workflow can switch. |
| DeepEval CI job runs 10 of 30 cases (`DEEPEVAL_LIMIT=10`) | P1-ish (§7.3) | Raising it raises the model bill; your call. |
| `google-generativeai` has ended support (the package says so on import) | P2 | Migrating to `google.genai` changes the provider code and was out of scope. I pinned it. |
| Audit log is a local file holding confidential document text, unredacted | P1 (§2.7.2) | Needs a destination (CloudWatch/S3 with KMS) and a retention policy. |
| Triage fails open on a parse error (`workflow.py`) | P2 | Documented design: RBAC still runs after it. Handbook §2.3 would prefer fail-closed. |
| Streamlit sidebar lists titles of locked documents | P2 | Deliberate demo feature; the API no longer exposes it. |
| Mock-mode triage keyword list (`ceo`, `secret`, …) blocks harmless questions | P2 | Known and documented mock-mode limitation. |

## How this was verified

- Offline suite: **453 passed** (`pytest --ignore=tests/test_deepeval.py`, which needs `deepeval`).
- New tests run against the old `rag_app.py`: 4 fail as intended.
- Streamlit run in mock mode: answers and RBAC unchanged, sidebar banner correct, no warnings in the
  server log. Live mode with an empty key shows the readable error box and makes no network call.
- **Not verified:** any live Bedrock/Gemini/OpenAI call, the Docker build, the CI workflow run, the
  Playwright suite, and the DeepEval job.

## Suggested next steps, in order
1. Rotate the old AWS key in IAM; then decide whether to rewrite git history.
2. Decide the authentication approach; it is the largest remaining gap.
3. Add rate limiting and OIDC for CI when the AWS side is ready.
4. Move audit records to a managed, encrypted store.

## Follow-up review (second pass)

A second review of the whole repository found these. Fixed in this PR:

- **Regression I introduced:** the module-level `SKIP_INDEXING=1` pin in `tests/test_rbac_unit.py`
  leaked into the shared pytest process, so the CI DeepEval job would have scored canned mock answers
  against its live-quality thresholds (§7.1.2, a gate that cannot fail). Removed; the tests now work in
  either mode.
- `build_embeddings.py` claimed an interrupted run resumes but saved only at the very end, and the
  `.npz` write was not atomic (a kill mid-write left a file that crashed startup). It now saves partial
  progress on interruption and writes via a temp file and rename. New test covers this.
- The triage fail-open path swallowed its exception with no log line (§2.3). It now logs a warning.
- `static/index.html` showed `[object Object]` for 422 validation errors; it now shows the messages.
- Dockerfile `HEALTHCHECK` start period raised from 10s to 120s: with no committed embeddings for the
  chosen provider, startup embeds every document before accepting connections.

Closed in a follow-up commit (see "Closed since the second pass" below); the table that was here
listed them as open.

## Closed since the second pass

| Item | Resolution |
|---|---|
| `model_id` ignored, so the Promptfoo "A/B" ran one model twice | `generate_answer(..., model_id=)` on all three providers overrides the chat model per call; `workflow` and `rag_core` pass it through; `promptfoo_provider` no longer forces a Bedrock default id. Tests check the Bedrock `modelId` and Gemini model actually used. |
| Only `embeddings/gemini.npz` committed; other providers embed everything at startup | Cannot be fully closed in code: a Bedrock/OpenAI cache needs a live key to build. Startup now logs a warning with the exact fix, and the README says so. Run `build_embeddings.py` for your provider and commit the file. |
| Unguarded provider replies (`response.text`, `content[0]["text"]`, `message.content`) | New `ProviderResponseError`. Bedrock scans content blocks for the first text block (reasoning blocks no longer break it); Gemini safety blocks and OpenAI `None` content raise it. The workflow records an `insufficient_context` audit entry; `/query` returns 502; triage fails open with a log line. |
| Per-query NumPy conversion of every document embedding | One cached float32 matrix; one matrix-vector product over the authorized rows only (RBAC still happens first). The cache key is content-based so a replaced store cannot serve stale vectors. Tests check ranking, role filtering, thresholds and cache refresh. |
| Raw exception text in the Streamlit error box | Hidden unless `APP_DEBUG=1`; the exception type is always shown. |
| Audit log: relative path, unrotated, world-readable, full document bodies copied | `AUDIT_LOG_PATH`, rotation at `AUDIT_LOG_MAX_BYTES`, created mode 0600, and `retrieved_contexts` omitted from the file unless `AUDIT_LOG_CONTEXTS=1`. **Still open:** the question and the answer are logged, so the file stays sensitive, and shipping it to an encrypted managed store (CloudWatch/S3 with KMS) remains a deployment decision. |
