# Backend: Triggers, auth, and observability

Type: grilling
Status: resolved. Contract update: 2026-12-04 (see the end of this file).
Blocked by: 02, 05
Area: backend

## Question

Define who drives the weekly lifecycle and how failures are observed and recovered.

Decide:

- Who triggers:
  - external cron/systemd calling the API;
  - the bot's scheduler;
  - a manual bot/API command;
  - or a combination.
  - Existing README guidance says scheduling is external and FastAPI should not run the cron loop.
- Exact trigger points: shortlist creation, finalization/body generation, publish confirmation.
- Token model:
  - one shared `INGEST_TOKEN`;
  - or separate `CRON_TOKEN`, `BOT_TOKEN`, `ADMIN_TOKEN`.
  - Proposed: separate bot and cron/admin tokens with rotation.
- Endpoint surface for bot and scheduler, including idempotency keys and version/ETag-style concurrency checks.
- Catch-up behavior:
  - a missed weekly trigger;
  - the bot was offline during shortlist or publish;
  - duplicate trigger calls.
- Observability:
  - structured logs for lifecycle transitions, AI calls, selection, publish;
  - health/readiness additions;
  - metrics or audit trail for shortlist and selection.
- Manual recovery endpoints and who may call them.
- Rate limiting and abuse protection for bot/admin routes.

## Answer

### Trigger sequence

1. Admin slash command starts the shortlist. The external scheduler is planned.
2. Bot posts the review message and stores its ID.
3. Curators vote through the persistent select.
4. Curator slash command closes the Post. The external scheduler is planned.
5. Close computes the selection. The bot immediately calls body generation.
6. The bot posts a preview when `POST_BODY_REQUIRE_APPROVAL=true`.
7. Curator or admin slash command publishes. If approval is disabled, the bot publishes immediately after body generation.
8. Admin slash commands can extend, cancel, or recover a stuck Post.

The API never runs a background trigger loop.

### Authorization

| Token | Scope |
|---|---|
| `INGEST_TOKEN` | Existing email ingest and read routes. |
| `BOT_TOKEN` | Bot reads, review message, ballots, extend, close, body, publish. |
| `ADMIN_TOKEN` | All bot endpoints plus shortlist, cancel, results, and recovery. |

`ADMIN_TOKEN` is a superset. The bot holds both tokens. It uses `BOT_TOKEN` for curator actions and `ADMIN_TOKEN` only after checking the Discord admin role. The backend cannot verify Discord roles, so the bot is the role boundary.

### Slash command permissions

- Curator role: extend, close, publish.
- Admin role: everything, including shortlist, cancel, and recovery.
- The bot checks the role before it chooses which token to send.
- The backend checks the token scope, not the Discord role.

### Idempotency

State-changing requests accept an `Idempotency-Key` header. The bot derives one from the Discord interaction ID. The scheduler derives one from the Post ID and action.

- Store keys in `idempotency_keys` with scope, request hash, response status, response body, and expiry.
- TTL defaults to `IDEMPOTENCY_TTL_HOURS=24`.
- A repeated key with the same request returns the stored response.
- A repeated key with a different request returns `409 Conflict`.
- Natural keys still apply. Ballots are unique by `(post_id, user_id)`. Review and publish message IDs are unique.
- Close, body, extend, cancel, and publish are safe to retry.

### Observability

Add `post_events` as an append-only audit table:

| Column | Notes |
|---|---|
| `id` | Primary key. |
| `post_id` | FK to `posts`. |
| `event` | `created`, `shortlisted`, `review_posted`, `ballot_submitted`, `ballot_withdrawn`, `extended`, `reminder_sent`, `deadline_action`, `closed`, `body_generated`, `published`, `cancelled`, `failed`. |
| `actor_type` | `bot`, `admin`, `scheduler`, or `system`. |
| `actor_id` | Discord user ID, token name, or null. |
| `metadata` | JSONB with counts, message IDs, and error context. |
| `created_at` | Timestamp. |

Logs:

- Structured log line for every lifecycle transition.
- Include `post_id`, `status`, `action`, `actor_type`, `outcome`, and duration.
- Never log tokens or raw ballot contents beyond item IDs.

Health:

- `/healthz` adds `posts` counts by status and the active Post ID.
- Keep the existing queue and version fields.

Metrics:

- No Prometheus or OpenTelemetry in v1.
- The Post event table and structured logs are the audit source.

### Environment settings

| Env variable | Default | Meaning |
|---|---|---|
| `IDEMPOTENCY_TTL_HOURS` | `24` | Stored key lifetime. |
| `BOT_TOKEN` | empty | Bot bearer token. |
| `ADMIN_TOKEN` | empty | Admin bearer token. |

### Consequences

- Body generation starts automatically after close.
- The bot needs both tokens in its environment.
- Admin recovery is available through Discord slash commands and through the admin token.
- Retries are safe through idempotency keys and natural keys.
- V1 audit relies on `post_events` and logs, not an external metrics system.

## Contract update (2026-12-04)

- There are no dedicated recovery endpoints. Recovery retries `POST /body` and `POST /publish`.
- `Idempotency-Key` is optional. Natural keys still protect ballots, publish, and review messages.
- Add `X-Interaction-Id` and `X-Actor-Id` for audit.
- `post_events` adds `reminder_sent` and `deadline_action`.
- `/healthz` adds Post counts and `active_post_id`.
- Auth scope is unchanged. Admin is a superset of bot.
- Link: [weekly-post-api.md](../../../docs/weekly-post-api.md).
