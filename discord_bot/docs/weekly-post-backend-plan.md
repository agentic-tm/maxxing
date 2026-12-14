# Weekly Post backend plan

Owner: backend
Source of truth: [Wayfinder map](../.scratch/weekly-post-pipeline/map.md)
Team questions: [open-questions.md](open-questions.md)
Bot plan: [weekly-post-bot-plan.md](weekly-post-bot-plan.md)
Last updated: 2026-12-14

## Mission

Implement the Post data model, lifecycle, shortlist, ballot, body, publish, and auth APIs. Keep all AI work and database access in the backend. The Discord bot only calls the HTTP API.

## Current starting point

- FastAPI backend with PostgreSQL, Alembic, Docker, email ingest, digests, events, and bearer auth.
- `migrations/versions/0001_initial.py` is the current schema.
- No Post, ballot, shortlist, or body code exists yet.
- The bot does not exist yet.

## Handoff boundary

The backend owns the HTTP contract. The bot owns Discord rendering and interactions.

Freeze this before deeper work:

- [x] Write [docs/weekly-post-api.md](weekly-post-api.md) with endpoints, request bodies, response bodies, status codes, auth, idempotency, and examples.
- [ ] Get the bot owner to review and sign off on the contract.
- [ ] Publish OpenAPI examples from the FastAPI app.

The contract must define:

- `Post`, `Candidate`, `Ballot`, `CloseResult`, `BodyPreview`, and `PublishResult`.
- `BOT_TOKEN` and `ADMIN_TOKEN` per endpoint.
- `Idempotency-Key` behavior.
- `409 no_quorum`, `409 invalid_state`, `409 already_published`, and `422` validation errors.
- UTC ISO 8601 timestamps.
- Discord IDs as strings in JSON.
- Candidate `vote_count` and Post `ballot_count` for live counts.

References: [05 selection API](../.scratch/weekly-post-pipeline/issues/05-backend-selection-and-api.md), [07 auth](../.scratch/weekly-post-pipeline/issues/07-backend-triggers-auth-observability.md), [09 review UX](../.scratch/weekly-post-pipeline/issues/09-bot-candidate-review-ux.md), [10 final post](../.scratch/weekly-post-pipeline/issues/10-bot-final-post-and-recovery.md).

## Phase B1: Schema and lifecycle

Status: complete. Verified with the full test suite, a clean migration to `0002`, and a downgrade and upgrade check.

Build the base everything else reads.

- [x] Add `migrations/versions/0002_weekly_posts.py`.
- [x] Add `posts`, `post_items`, `post_ballots`, `post_ballot_items`, `post_ballot_events`, `post_shortlist_runs`, `post_body_runs`, `post_events`, and `idempotency_keys`.
- [x] Add the partial unique index for one `collecting` Post.
- [x] Add the Post lifecycle service.
- [x] Bootstrap one collecting Post for the current week on startup.
- [x] Create the next collecting Post when the current Post is shortlisted.
- [x] Attach new `news_items` to the current collecting Post after a digest is saved.
- [x] Block digest reprocessing once the Post leaves `collecting`.
- [x] Add tests for transitions, one active Post, attachment, bootstrap, and reprocess guard.

Suggested files:

```text
app/services/posts/lifecycle.py
app/services/posts/repository.py
app/api/posts.py
tests/test_posts.py
tests/test_post_lifecycle.py
```

References: [02 lifecycle](../.scratch/weekly-post-pipeline/issues/02-backend-post-lifecycle.md), [03 schema](../.scratch/weekly-post-pipeline/issues/03-backend-schema-and-item-decisions.md).

Done when:

- The migration applies to a clean database.
- Starting the app creates a collecting Post if none exists.
- A saved digest attaches its items to the current Post.
- A second collecting Post cannot be created.
- Reprocessing an email in review returns `409`.

## Phase B2: Auth, idempotency, and audit foundation

Add this before the mutating endpoints.

- [x] Add `require_bot_token` and `require_admin_token` dependencies.
- [x] Make admin a superset of bot.
- [x] Add `Idempotency-Key` storage and replay.
- [x] Add `post_events` writes for lifecycle transitions.
- [x] Add Post counts to `/healthz`.
- [x] Add structured logs with `post_id`, status, action, actor, outcome, and duration.
- [x] Add tests for token scopes, idempotent replay, key conflicts, and health output.

References: [07 triggers and auth](../.scratch/weekly-post-pipeline/issues/07-backend-triggers-auth-observability.md).

Done when:

- Bot and admin tokens are separate.
- Repeating a state-changing request with the same key returns the stored response.
- A different body with the same key returns `409`.
- `/healthz` shows Post counts by status.

## Phase B3: Shortlist

Status: complete. Verified with the full suite, the clean-database harness, a real HTTP shortlist and review-message run, and a live `response_format` probe against OpenCode Go with `deepseek-v4.1-flash`.

- [x] Implement exact dedupe by canonical URL and normalized title.
- [x] Implement batched AI ranking with score, reason, and `duplicate_of`.
- [x] Validate indices, scores, duplicate chains, and cycles.
- [x] Implement deterministic fallback.
- [x] Write snapshots at shortlist time, including source and item date.
- [x] Mark `shortlisted`, `filtered_out`, and `duplicate`.
- [x] Store `post_shortlist_runs` and the latest run on the Post.
- [x] Allow regeneration until `shortlist_message_id` exists.
- [x] Add env-backed shortlist settings.
- [x] Force `response_format` on the AI client, with `json_schema` first, `json_object` fallback, and an error log when the strict mode is rejected.
- [x] Add tests for dedupe, batch merge, fallback, duplicate resolution, short weeks, and regeneration.

Suggested files:

```text
app/services/posts/shortlist.py
app/ai/prompts.py
app/ai/schemas.py
tests/test_shortlist.py
```

References: [04 shortlist](../.scratch/weekly-post-pipeline/issues/04-backend-shortlist-and-dedupe.md), [01 Discord constraints](../.scratch/weekly-post-pipeline/issues/01-research-discord-constraints.md).

Done when:

- A week with duplicates produces one representative per story.
- A failed batch falls back for the whole shortlist.
- Every shortlisted item has a snapshot.
- Regeneration is blocked after the review message is stored.

## Phase B4: Ballots, deadlines, and close

Status: complete. Verified with the full suite and a real HTTP flow on a disposable database that shortlisted, recorded the review message, submitted and withdrew ballots, extended the deadline, recorded bot markers, closed, and replayed close. A follow-up added `GET /posts/{id}/results` and aligned the ballot, deadline, and close audit metadata with the contract.

- [x] Add `GET /posts/current`, `GET /posts/collecting`, `GET /posts/{id}`, and `GET /posts/{id}/candidates`.
- [x] Add ballot submit and withdraw endpoints using `post_item_id`.
- [x] Validate one to `BALLOT_MAX_PICKS` unique shortlisted items.
- [x] Enforce one ballot per `(post_id, user_id)` and latest-wins.
- [x] Add deadline fields, extensions, extension cap, `reminder_sent_at`, and `deadline_action_at`.
- [x] Add `POST /posts/{id}/extend` and `POST /posts/{id}/close`.
- [x] Add `POST /posts/{id}/bot-state` for reminder and deadline markers.
- [x] Implement quorum with `BALLOT_MIN_BALLOTS`.
- [x] Tally by inclusion count, then AI rank, then `created_at`.
- [x] Select only voted items, up to `BALLOT_MAX_PICKS`. Do not fill empty slots.
- [x] Return `409 no_quorum` when quorum is missing.
- [x] Return live `vote_count` and `ballot_count` for the bot.
- [x] Add `post_ballot_events` for every submit and withdraw.
- [x] Add tests for ballot validation, latest-wins, quorum, ties, no-fill, extensions, markers, and idempotent close.

References: [05 selection API](../.scratch/weekly-post-pipeline/issues/05-backend-selection-and-api.md), [09 review UX](../.scratch/weekly-post-pipeline/issues/09-bot-candidate-review-ux.md), [11 scheduling](../.scratch/weekly-post-pipeline/issues/11-bot-scheduling-and-operations.md).

Done when:

- A curator can submit, change, and withdraw a ballot.
- The bot can fetch aggregate counts for live edits.
- Close selects one to five voted items.
- Repeating close returns the same result.
- No quorum returns a clear error the bot can handle.

## Phase B5: Body, preview, and publish

Status: complete. Verified with the full suite, a real HTTP flow that generated, regenerated, published, replayed publish, and cancelled a Post, and a live body intro probe against OpenCode Go with `deepseek-v4.1-flash`. The follow-up contract alignment enforces `BALLOT_MIN_BALLOTS` at 1 or more and returns the `internal_error` domain shape for unhandled errors.

- [x] Implement the AI intro with selected snapshots only.
- [x] Use stored summaries for items and casual tone for the intro.
- [x] Add deterministic fallback intro.
- [x] Store `body_intro`, rendered `body`, mode, model, tokens, and `post_body_runs`.
- [x] Use the existing nullable `post_items.blurb` for the future AI blurb feature. It is already present in migration 0002.
- [x] Add `POST /posts/{id}/body`.
- [x] Add `POST /posts/{id}/publish` with message ID and channel ID.
- [x] Make publish idempotent by message ID.
- [x] Add cancel. Recovery uses the existing body and publish endpoints.
- [x] Add tests for intro success, fallback, variable item count, preview shape, publish retry, and recovery.

References: [06 body](../.scratch/weekly-post-pipeline/issues/06-backend-body-generation.md), [10 final post](../.scratch/weekly-post-pipeline/issues/10-bot-final-post-and-recovery.md).

Done when:

- Body generation works for one to five selected items.
- The preview contains the intro and item embeds.
- The same publish call can be retried safely.
- A published Post cannot be regenerated.

## Phase B6: Application logging

Status: complete. Verified with the full suite (229 passed), including a route-level trace from an HTTP request into its shortlist AI call, and a real HTTP run with `LOG_FORMAT=json` and `LOG_LEVEL=DEBUG` on a disposable database. The run returned the supplied and generated request IDs, logged `/healthz` at debug, included actor fields on an authenticated route, and logged no tokens or request bodies. Request middleware now accepts or generates `X-Request-Id`, returns it on every response, and logs one `http_request` line with method, path, status, duration, request ID, and actor fields, at debug for `/healthz`. The structured `log_event` path carries the request ID into `post_transition` and a new `failed` audit event written on unexpected lifecycle errors. The AI client emits one `ai_call` line per live call with operation, model, response format, post ID or batch, outcome, duration, token counts, and a truncated error, and the strict-mode rejection log names `json_schema` and the `json_object` fallback. `LOG_FORMAT` selects a text or JSON formatter without a new dependency; JSON records are one line and text tracebacks follow their log line.

Before this phase the app had basic Python logging and the B2 transition logs. It did not log requests, request IDs, successful AI calls, or which response format the AI client used. The response format behavior was fixed in B3, so there is no setting or database audit field to add.

- [x] Log one structured line per AI call with `operation` (`digest`, `shortlist`, `body`), `model`, `response_format` (`json_schema` or `json_object`), `post_id` or `batch`, `outcome`, `duration_ms`, `prompt_tokens`, `completion_tokens`, and `error` when present. The error log must name the rejected `json_schema` mode and the fallback. Never log prompts, email bodies, API keys, or full model responses.
- [x] Add request logging for the API with `method`, `path`, `status_code`, `duration_ms`, `request_id`, and the actor fields when known. Do not log request bodies. Log `/healthz` at debug.
- [x] Add a request ID. Accept `X-Request-Id` or generate one, return it in the response, and include it in every log line for that request.
- [x] Add `LOG_FORMAT=text|json`, with `text` as the default for local development and `json` for production. Keep `LOG_LEVEL`. Use a small custom formatter, with no new dependency unless one is already present.
- [x] Include `request_id` in the existing `post_transition` log and in the `failed` audit event when present.
- [x] Add tests for the AI call log fields, the `json_schema` rejection log, request ID propagation, and the JSON formatter.
- [x] Document the log fields in `.env.example` and `.env.production.example`.

References: [07 triggers and auth](../.scratch/weekly-post-pipeline/issues/07-backend-triggers-auth-observability.md).

Done when:

- Every AI call log names the response format used and any strict-mode rejection.
- One request can be traced from the HTTP log to the AI call by request ID.
- Logs contain no tokens, prompts, email bodies, or model responses.

## Phase B7: Integration and deploy

- [ ] Add an opt-in `uv run python -m app.cli seed` command that runs the real services, not raw inserts. It ingests one or more fixture newsletters with `AI_MODE=mock`, reuses the current `collecting` Post or creates one, and never runs on startup or during migrations.
- [ ] Add `--through review|selected|ready` to `seed`. `review` runs shortlist and writes ranks, snapshots, a `post_shortlist_runs` row, and sample ballots from fake Discord IDs. `selected` runs close. `ready` runs body generation. The command prints the Post ID and the IDs the bot needs.
- [ ] Make `seed` rerunnable. It prints the Post ID, and `--reset <post_id>` deletes only that seeded Post and its child rows.
- [ ] Run the full curl flow: shortlist, candidates, ballot, close, body, publish.
- [ ] Run `uv run pytest`.
- [ ] Build the backend image.
- [ ] Run the migration on the production database.
- [ ] Hand `BOT_TOKEN` and `ADMIN_TOKEN` to the bot owner through a secret channel.
- [ ] Deploy the backend before the bot.
- [ ] Verify `/healthz` and the OpenAPI docs.

The seed is a developer aid. Sending fixture emails through the real ingest path remains the test for collecting. The seed adds the repeatable later states the bot needs.

Done when:

- The bot owner can start from a seeded `collecting` or `review` Post and run the full flow.
- The production migration is applied.
- Tokens are in both environments.
- The backend is running the expected version.

## Out of scope

- Discord commands, embeds, views, and bot hosting.
- Discord application setup.
- Retention, analytics, and event posts in the weekly Post.
- The external scheduler.
- AI blurbs, AI clustering, and separate voting rounds.

## First three actions

1. Write the API contract.
2. Add the migration and Post lifecycle.
3. Build the seed fixture so the bot owner can start.
