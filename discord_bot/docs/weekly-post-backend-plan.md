# Weekly Post backend plan

Owner: backend
Source of truth: [Wayfinder map](../.scratch/weekly-post-pipeline/map.md)
Team questions: [open-questions.md](open-questions.md)
Bot plan: [weekly-post-bot-plan.md](weekly-post-bot-plan.md)
Last updated: 2026-12-04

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

- [ ] Add `require_bot_token` and `require_admin_token` dependencies.
- [ ] Make admin a superset of bot.
- [ ] Add `Idempotency-Key` storage and replay.
- [ ] Add `post_events` writes for lifecycle transitions.
- [ ] Add Post counts to `/healthz`.
- [ ] Add structured logs with `post_id`, status, action, actor, outcome, and duration.
- [ ] Add tests for token scopes, idempotent replay, key conflicts, and health output.

References: [07 triggers and auth](../.scratch/weekly-post-pipeline/issues/07-backend-triggers-auth-observability.md).

Done when:

- Bot and admin tokens are separate.
- Repeating a state-changing request with the same key returns the stored response.
- A different body with the same key returns `409`.
- `/healthz` shows Post counts by status.

## Phase B3: Shortlist

- [ ] Implement exact dedupe by canonical URL and normalized title.
- [ ] Implement batched AI ranking with score, reason, and `duplicate_of`.
- [ ] Validate indices, scores, duplicate chains, and cycles.
- [ ] Implement deterministic fallback.
- [ ] Write snapshots at shortlist time, including source and item date.
- [ ] Mark `shortlisted`, `filtered_out`, and `duplicate`.
- [ ] Store `post_shortlist_runs` and the latest run on the Post.
- [ ] Allow regeneration until `shortlist_message_id` exists.
- [ ] Add env-backed shortlist settings.
- [ ] Add tests for dedupe, batch merge, fallback, duplicate resolution, short weeks, and regeneration.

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

- [ ] Add `GET /posts/current`, `GET /posts/collecting`, `GET /posts/{id}`, and `GET /posts/{id}/candidates`.
- [ ] Add ballot submit and withdraw endpoints using `post_item_id`.
- [ ] Validate one to `BALLOT_MAX_PICKS` unique shortlisted items.
- [ ] Enforce one ballot per `(post_id, user_id)` and latest-wins.
- [ ] Add deadline fields, extensions, extension cap, `reminder_sent_at`, and `deadline_action_at`.
- [ ] Add `POST /posts/{id}/extend` and `POST /posts/{id}/close`.
- [ ] Add `POST /posts/{id}/bot-state` for reminder and deadline markers.
- [ ] Implement quorum with `BALLOT_MIN_BALLOTS`.
- [ ] Tally by inclusion count, then AI rank, then `created_at`.
- [ ] Select only voted items, up to `BALLOT_MAX_PICKS`. Do not fill empty slots.
- [ ] Return `409 no_quorum` when quorum is missing.
- [ ] Return live `vote_count` and `ballot_count` for the bot.
- [ ] Add `post_ballot_events` for every submit and withdraw.
- [ ] Add tests for ballot validation, latest-wins, quorum, ties, no-fill, extensions, markers, and idempotent close.

References: [05 selection API](../.scratch/weekly-post-pipeline/issues/05-backend-selection-and-api.md), [09 review UX](../.scratch/weekly-post-pipeline/issues/09-bot-candidate-review-ux.md), [11 scheduling](../.scratch/weekly-post-pipeline/issues/11-bot-scheduling-and-operations.md).

Done when:

- A curator can submit, change, and withdraw a ballot.
- The bot can fetch aggregate counts for live edits.
- Close selects one to five voted items.
- Repeating close returns the same result.
- No quorum returns a clear error the bot can handle.

## Phase B5: Body, preview, and publish

- [ ] Implement the AI intro with selected snapshots only.
- [ ] Use stored summaries for items and casual tone for the intro.
- [ ] Add deterministic fallback intro.
- [ ] Store `body_intro`, rendered `body`, mode, model, tokens, and `post_body_runs`.
- [ ] Add nullable `post_items.blurb` for the future AI blurb feature.
- [ ] Add `POST /posts/{id}/body`.
- [ ] Add `POST /posts/{id}/publish` with message ID and channel ID.
- [ ] Make publish idempotent by message ID.
- [ ] Add cancel. Recovery uses the existing body and publish endpoints.
- [ ] Add tests for intro success, fallback, variable item count, preview shape, publish retry, and recovery.

References: [06 body](../.scratch/weekly-post-pipeline/issues/06-backend-body-generation.md), [10 final post](../.scratch/weekly-post-pipeline/issues/10-bot-final-post-and-recovery.md).

Done when:

- Body generation works for one to five selected items.
- The preview contains the intro and item embeds.
- The same publish call can be retried safely.
- A published Post cannot be regenerated.

## Phase B6: Integration and deploy

- [ ] Add a seed command or fixture that creates a Post with candidates, ballots, and a body.
- [ ] Run the full curl flow: shortlist, candidates, ballot, close, body, publish.
- [ ] Run `uv run pytest`.
- [ ] Build the backend image.
- [ ] Run the migration on the production database.
- [ ] Hand `BOT_TOKEN` and `ADMIN_TOKEN` to the bot owner through a secret channel.
- [ ] Deploy the backend before the bot.
- [ ] Verify `/healthz` and the OpenAPI docs.

Done when:

- The bot owner can run the full flow against a seeded Post.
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
