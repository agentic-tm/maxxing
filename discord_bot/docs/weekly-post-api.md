# Weekly Post API contract

Status: ready for bot review
Owner: backend
Source decisions: [weekly-post-backend-plan.md](weekly-post-backend-plan.md), [.scratch/weekly-post-pipeline](../.scratch/weekly-post-pipeline/map.md)
Bot plan: [weekly-post-bot-plan.md](weekly-post-bot-plan.md)
Last updated: 2026-12-14

## Scope

This document defines the HTTP API between the Discord bot and the FastAPI backend. The bot owns Discord rendering, slash commands, role checks, reminders, and scheduling. The backend owns PostgreSQL, the Post lifecycle, AI calls, idempotency, and audit.

The base path is `/api/v1`. The API accepts and returns JSON. The OpenAPI document at `/openapi.json` is the executable copy of this contract.

## Contract decisions

These decisions close the gaps in the backend and bot plans.

- A shortlist with zero items cancels the Post with `cancel_reason=no_items`, creates the next collecting Post, and returns an empty candidate list.
- `GET /posts/current` returns the review Post first. `GET /posts/collecting` returns the next collecting Post.
- `review` starts when the shortlist is generated. The ballot deadline starts when the review message is recorded.
- `POST /publish` accepts the Discord message ID and channel ID only. The backend owns the rendered body.
- Recovery uses the existing body and publish endpoints. There are no separate recovery endpoints.
- `POST /cancel` is allowed in any non-terminal state. `published` stays terminal.
- `Idempotency-Key` is optional on every state-changing Post route. Natural keys still protect ballots, publish, and review messages.
- Domain errors use a `detail` object with a stable `code`, a message, and context. Pydantic request errors keep the standard FastAPI 422 shape.
- Ballot submit and withdraw responses include the updated ballot count and per-candidate vote counts.
- Candidate and body items include `source` and `item_date`. The backend snapshots both at shortlist time.
- The bot records reminder and deadline markers through `POST /posts/{id}/bot-state`.

## Authentication

All Post routes require a bearer token in the `Authorization` header.

| Token | Environment variable | Scope |
|---|---|---|
| Ingest | `INGEST_TOKEN` | Existing email ingest and read routes. Not accepted on Post routes. |
| Bot | `BOT_TOKEN` | Bot reads, review message, ballots, extend, close, body, publish. |
| Admin | `ADMIN_TOKEN` | Every bot route plus shortlist, cancel, and results. |

The admin token is a superset. A request with the admin token succeeds on every bot route. A request with the bot token fails on admin routes.

The bot holds both tokens. It uses the bot token for curator actions and the admin token only after it checks the Discord admin role. The backend checks the token scope. It cannot check Discord roles.

If a required token is not configured, the route returns `500 server_misconfigured`. If the header is missing or the token is wrong, the route returns `401 unauthorized` with `WWW-Authenticate: Bearer`.

## Conventions

### Timestamps

All timestamps are UTC ISO 8601 strings with an offset, for example `2026-12-03T18:00:05+00:00`.

`period_start` and `period_end` are local dates in `WEEK_TIMEZONE`, written as `YYYY-MM-DD`.

### Identifiers

Backend identifiers are integers. Discord user, message, channel, and guild IDs are strings. Never send a Discord ID as a JSON number.

### Headers

| Header | Required | Purpose |
|---|---|---|
| `Authorization` | Yes | Bearer token. |
| `Content-Type` | Yes for requests with a body | `application/json`. |
| `Idempotency-Key` | No | Replay a completed mutation safely. |
| `X-Interaction-Id` | No | Discord interaction ID for audit. |
| `X-Actor-Id` | No | Discord user ID for audit. |
| `X-Request-Id` | No | Correlates the request with backend logs. |

The bot should send `X-Interaction-Id` and `X-Actor-Id` on every mutation that comes from a Discord interaction. The backend records them in `post_events` and `post_ballot_events` when present. For ballot routes, the `user_id` path segment is the actor ID.

The backend accepts `X-Request-Id` when it has 1 to 200 printable characters, otherwise it generates one. Every response returns the ID in the `X-Request-Id` header, and every log line for the request and its AI calls carries it.

### Idempotency

`Idempotency-Key` is optional on every state-changing Post route. The backend stores completed responses for `IDEMPOTENCY_TTL_HOURS`, which defaults to 24.

- A repeated key with the same method, path, and body returns the stored status and body. The response includes `Idempotency-Replayed: true`.
- A repeated key with a different method, path, or body returns `409 idempotency_conflict`.
- A duplicate request that arrives while the first request is still running returns `409 idempotency_in_progress` with `Retry-After: 1`.
- The backend stores completed 2xx, 409, and 422 responses. It does not store 401, 403, 404, 5xx, or idempotency errors.
- The key must be 1 to 200 printable characters. The bot should derive it from the Discord interaction ID and the action, for example `discord:1180000000000000000:close`.

Natural keys still apply. Ballots are unique by `(post_id, user_id)`. A review message is unique by message ID. A publish is unique by message ID. Close and cancel are naturally idempotent.

### Errors

Domain errors use this shape.

```json
{
  "detail": {
    "code": "no_quorum",
    "message": "Close requires at least 1 ballot.",
    "context": {
      "ballot_count": 0,
      "min_ballots": 1
    }
  }
}
```

`code` is stable. `message` is for logs and debugging. The bot branches on `code` and reads `context`.

Pydantic request validation keeps the standard FastAPI 422 shape, where `detail` is a list of field errors. Ballot pick validation uses the domain error shape with `code=validation_error`.

## Post lifecycle

### Statuses

| Status | Meaning | Allowed actions |
|---|---|---|
| `collecting` | Accepts news items for the current weekly Post. | Shortlist, cancel. |
| `review` | The shortlist exists. The review message may still be pending. | Shortlist regeneration before the message ID exists, review message, ballot submit and withdraw, extend, close, cancel. |
| `selected` | Ballots are closed and one to five items are selected. | Body generation, cancel. |
| `ready` | The body is generated. | Body regeneration, publish, cancel. |
| `published` | Final. The body and Discord message IDs are immutable. | None. |
| `cancelled` | Final. The Post is not reopened. | None. |

`review` means the shortlist exists, not that the review message is live. The bot uses `shortlist_message_id IS NULL` to detect a review that was never posted and must be recovered.

Ballots are closed while `ballot_deadline_at` is null. `POST /review-message` sets the deadline and opens voting.

### Transitions

| From | Action | To | Side effects |
|---|---|---|---|
| `collecting` | `POST /shortlist` with at least one item | `review` | Writes the shortlist, snapshots, run row, and creates the next collecting Post. |
| `collecting` | `POST /shortlist` with zero items | `cancelled` | Sets `cancel_reason=no_items` and creates the next collecting Post. |
| `collecting` | `POST /cancel` | `cancelled` | Creates a replacement collecting Post for the current week. |
| `review` | `POST /shortlist` before the message ID exists | `review` | Resets decisions and snapshots, then runs the shortlist again. No new collecting Post. |
| `review` | `POST /review-message` | `review` | Stores the Discord IDs, sets `review_started_at` and `ballot_deadline_at`. |
| `review` | `POST /extend` | `review` | Adds one extension and moves the deadline. |
| `review` | `POST /close` with quorum | `selected` | Tallies ballots, marks selected and not_chosen, sets positions and timestamps. |
| `review` | `POST /cancel` | `cancelled` | The bot updates the Discord review message. |
| `selected` | `POST /body` | `ready` | Generates the intro, renders the body, and writes a body run. |
| `selected` | `POST /cancel` | `cancelled` | The bot removes or updates the preview. |
| `ready` | `POST /body` | `ready` | Replaces the body and writes a new body run. |
| `ready` | `POST /publish` | `published` | Stores the Discord message and channel IDs. |
| `ready` | `POST /cancel` | `cancelled` | The bot removes or updates the preview. |
| `published` | None | Terminal | |
| `cancelled` | None | Terminal | |

### Weekly period

A Post covers Monday 00:00 through Sunday 23:59 in `WEEK_TIMEZONE`. The backend stores the local dates in `period_start` and `period_end`.

The next collecting Post covers the week after the shortlisted Post. If that week has already started, the backend uses the current week instead. This keeps a stale collecting Post from creating another stale Post.

A delayed newsletter can attach to the next week. That is accepted so the shortlist stays stable.

### Review window

The review window starts at `POST /review-message`, not at shortlist time. The default deadline is `BALLOT_WINDOW_HOURS`, which defaults to 48.

`POST /extend` adds `BALLOT_EXTENSION_HOURS`, which defaults to 24. `BALLOT_MAX_EXTENSIONS=0` means unlimited extensions. A positive value caps the number of extensions.

The backend rejects a ballot after the deadline, but it does not close the Post. The bot or the planned scheduler calls `POST /close` after the deadline.

### No-news week

If a collecting Post has no pending items, `POST /shortlist` does not call the AI. It cancels the Post with `cancel_reason=no_items`, creates the next collecting Post, and returns `run=null` and `candidates=[]`. The bot posts the no-news notice.

### Cancel

`POST /cancel` is allowed in `collecting`, `review`, `selected`, and `ready`. `published` is terminal. Cancelling an already cancelled Post returns 200 with `already_cancelled=true`.

Cancelling the collecting Post creates a replacement collecting Post for the current week. The response includes `replacement_post_id`. The cancelled Post keeps its items and they are not reused.

### Recovery

There are no separate recovery endpoints.

- If the bot sends the Discord message and crashes before recording it, it calls `POST /publish` again with the same message ID. The backend returns the stored result.
- If body generation fails or the bot restarts before the body is ready, it calls `POST /body` again. Regeneration is allowed in `selected` and `ready`.
- If the bot restarts during review, `GET /posts/current` returns the review Post. A null `shortlist_message_id` means the bot must post the review. A stored message ID means the bot re-registers the view and refreshes the counts.

The bot should include the Post ID in the review and preview Discord messages so it can recover a review, selected, or ready Post after a restart.

## Objects

### Post

```json
{
  "id": 42,
  "status": "review",
  "period_start": "2026-11-30",
  "period_end": "2026-12-06",
  "shortlist_message_id": "1180000000000000000",
  "review_channel_id": "1170000000000000000",
  "shortlist_run_id": 7,
  "shortlist_mode": "ai",
  "shortlist_model": "gpt-4.1-mini",
  "shortlist_prompt_tokens": 1200,
  "shortlist_completion_tokens": 320,
  "shortlisted_at": "2026-12-03T18:00:00+00:00",
  "review_started_at": "2026-12-03T18:00:05+00:00",
  "ballot_deadline_at": "2026-12-05T18:00:05+00:00",
  "ballot_extensions": 0,
  "reminder_sent_at": null,
  "deadline_action_at": null,
  "closed_at": null,
  "selected_at": null,
  "body_intro": null,
  "body": null,
  "body_mode": null,
  "body_generated_at": null,
  "body_run_id": null,
  "body_model": null,
  "body_prompt_tokens": 0,
  "body_completion_tokens": 0,
  "published_message_id": null,
  "published_channel_id": null,
  "published_at": null,
  "cancelled_at": null,
  "cancel_reason": null,
  "error": null,
  "created_at": "2026-11-30T00:00:00+00:00",
  "item_counts": {
    "pending": 0,
    "shortlisted": 10,
    "selected": 0,
    "not_chosen": 0,
    "filtered_out": 4,
    "duplicate": 2
  },
  "ballot_count": 3
}
```

| Field | Type | Notes |
|---|---|---|
| `id` | integer | Post ID. |
| `status` | string | One of `collecting`, `review`, `selected`, `ready`, `published`, `cancelled`. |
| `period_start` | date | Monday of the week in `WEEK_TIMEZONE`. |
| `period_end` | date | Sunday of the week in `WEEK_TIMEZONE`. |
| `shortlist_message_id` | string or null | Discord review message ID. |
| `review_channel_id` | string or null | Discord review channel ID. |
| `shortlist_run_id` | integer or null | Latest successful shortlist run. |
| `shortlist_mode` | string or null | `ai` or `fallback`. |
| `shortlist_model` | string or null | Model used for the latest shortlist. |
| `shortlist_prompt_tokens` | integer | Latest shortlist prompt tokens. |
| `shortlist_completion_tokens` | integer | Latest shortlist completion tokens. |
| `shortlisted_at` | timestamp or null | When the shortlist was generated. |
| `review_started_at` | timestamp or null | When the review message was recorded. |
| `ballot_deadline_at` | timestamp or null | When ballots close. |
| `ballot_extensions` | integer | Number of extensions applied. |
| `reminder_sent_at` | timestamp or null | When the bot sent the deadline reminder. |
| `deadline_action_at` | timestamp or null | When the bot applied the deadline policy. |
| `closed_at` | timestamp or null | When ballots closed. |
| `selected_at` | timestamp or null | When the selection was written. |
| `body_intro` | string or null | AI or fallback intro. |
| `body` | string or null | Full rendered preview text for audit. |
| `body_mode` | string or null | `ai` or `fallback`. |
| `body_generated_at` | timestamp or null | When the body was generated. |
| `body_run_id` | integer or null | Latest body run. |
| `body_model` | string or null | Model used for the body. |
| `body_prompt_tokens` | integer | Body prompt tokens. |
| `body_completion_tokens` | integer | Body completion tokens. |
| `published_message_id` | string or null | Discord final message ID. |
| `published_channel_id` | string or null | Discord publish channel ID. |
| `published_at` | timestamp or null | When the Post was published. |
| `cancelled_at` | timestamp or null | When the Post was cancelled. |
| `cancel_reason` | string or null | `no_items`, `admin`, or a caller-supplied reason. |
| `error` | string or null | Last failure summary. |
| `created_at` | timestamp | When the Post was created. |
| `item_counts` | object | Counts for every decision state. |
| `ballot_count` | integer | Current number of ballots. |

### Candidate

```json
{
  "post_item_id": 17,
  "rank": 1,
  "position": null,
  "decision": "shortlisted",
  "title": "Timișoara AI lab opens",
  "summary": "A new applied AI lab opened in the city this week.",
  "url": "https://example.com/ai-lab",
  "canonical_url": "https://example.com/ai-lab",
  "tags": ["ai", "local"],
  "source": "Timișoara Tech Weekly #42",
  "item_date": "2026-12-01T09:30:00+00:00",
  "vote_count": 3
}
```

| Field | Type | Notes |
|---|---|---|
| `post_item_id` | integer | Use this ID in ballot requests. |
| `rank` | integer or null | AI shortlist rank, 1 to `SHORTLIST_CANDIDATE_COUNT`. |
| `position` | integer or null | Final position, 1 to `BALLOT_MAX_PICKS`, set at close. |
| `decision` | string | `shortlisted`, `selected`, or `not_chosen`. |
| `title` | string | Snapshot. |
| `summary` | string | Snapshot. |
| `url` | string | Snapshot. |
| `canonical_url` | string | Snapshot. |
| `tags` | array of strings | Snapshot. |
| `source` | string | Snapshot of the newsletter subject. If the subject is empty, the envelope sender address. |
| `item_date` | timestamp | Snapshot of `news_items.created_at`. |
| `vote_count` | integer | Number of distinct ballots that include the item. |

### Ballot

```json
{
  "user_id": "123456789012345678",
  "post_item_ids": [17, 21],
  "created_at": "2026-12-03T18:05:00+00:00",
  "updated_at": "2026-12-03T18:10:00+00:00"
}
```

| Field | Type | Notes |
|---|---|---|
| `user_id` | string | Discord user ID. |
| `post_item_ids` | array of integers | One to `BALLOT_MAX_PICKS` unique shortlisted items. |
| `created_at` | timestamp | First submission. |
| `updated_at` | timestamp | Latest submission. |

### Shortlist run

```json
{
  "id": 7,
  "mode": "ai",
  "model": "gpt-4.1-mini",
  "prompt_version": "shortlist-v1",
  "batch_size": 50,
  "batch_count": 1,
  "item_count": 16,
  "prompt_tokens": 1200,
  "completion_tokens": 320,
  "error": null,
  "created_at": "2026-12-03T18:00:00+00:00"
}
```

### Body item

```json
{
  "post_item_id": 17,
  "position": 1,
  "title": "Timișoara AI lab opens",
  "summary": "A new applied AI lab opened in the city this week.",
  "blurb": null,
  "url": "https://example.com/ai-lab",
  "canonical_url": "https://example.com/ai-lab",
  "tags": ["ai", "local"],
  "source": "Timișoara Tech Weekly #42",
  "item_date": "2026-12-01T09:30:00+00:00"
}
```

`blurb` is null in v1. The bot renders `blurb` when present, otherwise `summary`.

## Reads

### GET /posts/current

Auth: bot.

Returns the latest Post in `review`. If no review Post exists, returns the collecting Post. If neither exists, returns 404.

The review Post is selected by `review_started_at` descending with nulls last, then `id` descending. A review Post with a null `shortlist_message_id` is the recovery path for a review that was never posted.

Response 200 is a Post object.

| Status | Condition |
|---|---|
| 404 | No review Post and no collecting Post. |

### GET /posts/collecting

Auth: bot.

Returns the collecting Post. The admin bot command uses this Post ID for shortlist.

Response 200 is a Post object.

| Status | Condition |
|---|---|
| 404 | No collecting Post. |

### GET /posts/{id}

Auth: bot.

Returns one Post in any status. Use this route to recover a `selected` or `ready` Post after a restart.

Response 200 is a Post object.

| Status | Condition |
|---|---|
| 404 | Post not found. |

### GET /posts/{id}/candidates

Auth: bot.

Returns the review candidates and live vote counts. The endpoint returns items with `decision` in `shortlisted`, `selected`, or `not_chosen`, ordered by `rank` ascending and then `post_item_id` ascending. It returns an empty list for a collecting Post.

```json
{
  "post_id": 42,
  "status": "review",
  "ballot_count": 3,
  "ballot_deadline_at": "2026-12-05T18:00:05+00:00",
  "ballot_extensions": 0,
  "items": [
    {
      "post_item_id": 17,
      "rank": 1,
      "position": null,
      "decision": "shortlisted",
      "title": "Timișoara AI lab opens",
      "summary": "A new applied AI lab opened in the city this week.",
      "url": "https://example.com/ai-lab",
      "canonical_url": "https://example.com/ai-lab",
      "tags": ["ai", "local"],
      "source": "Timișoara Tech Weekly #42",
      "item_date": "2026-12-01T09:30:00+00:00",
      "vote_count": 3
    }
  ]
}
```

| Status | Condition |
|---|---|
| 404 | Post not found. |

### GET /posts/{id}/results

Auth: admin.

Returns the ballot audit and item decisions. It is available in every status. It includes Discord user IDs and picks. The items list includes every attached item, including `pending`, `filtered_out`, and `duplicate`. Items are ordered by decision in the order `pending`, `shortlisted`, `selected`, `not_chosen`, `filtered_out`, `duplicate`, then rank ascending, then `post_item_id` ascending. Pending items use the current news item title and URL because they have no snapshots.

```json
{
  "post_id": 42,
  "status": "selected",
  "ballot_count": 3,
  "ballots": [
    {
      "user_id": "123456789012345678",
      "post_item_ids": [17, 21],
      "created_at": "2026-12-03T18:05:00+00:00",
      "updated_at": "2026-12-03T18:10:00+00:00"
    }
  ],
  "items": [
    {
      "post_item_id": 17,
      "rank": 1,
      "decision": "selected",
      "position": 1,
      "vote_count": 3,
      "title": "Timișoara AI lab opens",
      "url": "https://example.com/ai-lab"
    }
  ]
}
```

| Status | Condition |
|---|---|
| 404 | Post not found. |

## Review lifecycle

### POST /posts/{id}/shortlist

Auth: admin.

Generates or regenerates the shortlist. The request has no body.

The Post must be `collecting`, or `review` with `shortlist_message_id=null`. Regeneration resets the previous shortlist decisions, ranks, snapshots, and duplicate links, then runs the pipeline again. Regeneration does not create another collecting Post.

A successful shortlist with items writes snapshots, marks the top items `shortlisted`, marks the rest `filtered_out` or `duplicate`, writes a shortlist run, and sets the Post to `review`. It also creates the next collecting Post. `next_post_id` identifies that Post. The first shortlist creates it. Regeneration reuses the existing one.

A shortlist with zero pending items cancels the Post with `cancel_reason=no_items` and creates the next collecting Post. It does not call the AI and does not write a run.

The AI can fail. If `SHORTLIST_FALLBACK_ENABLED=true`, the backend falls back for the whole shortlist and sets `run.mode=fallback` and `run.error`. If fallback is disabled, the endpoint returns `502 shortlist_failed` and leaves the Post and any previous shortlist unchanged.

Response 200:

```json
{
  "post": {
    "id": 42,
    "status": "review",
    "shortlist_message_id": null,
    "shortlist_run_id": 7,
    "shortlist_mode": "ai",
    "item_counts": {
      "pending": 0,
      "shortlisted": 10,
      "selected": 0,
      "not_chosen": 0,
      "filtered_out": 4,
      "duplicate": 2
    }
  },
  "run": {
    "id": 7,
    "mode": "ai",
    "model": "gpt-4.1-mini",
    "prompt_version": "shortlist-v1",
    "batch_size": 50,
    "batch_count": 1,
    "item_count": 16,
    "prompt_tokens": 1200,
    "completion_tokens": 320,
    "error": null,
    "created_at": "2026-12-03T18:00:00+00:00"
  },
  "candidates": [],
  "next_post_id": 43
}
```

The example uses an abbreviated Post and an empty candidate list. A real response includes the full Post object and the shortlisted candidates.

Zero-item response 200:

```json
{
  "post": {
    "id": 42,
    "status": "cancelled",
    "cancel_reason": "no_items",
    "item_counts": {
      "pending": 0,
      "shortlisted": 0,
      "selected": 0,
      "not_chosen": 0,
      "filtered_out": 0,
      "duplicate": 0
    }
  },
  "run": null,
  "candidates": [],
  "next_post_id": 43
}
```

| Status | Code | Condition |
|---|---|---|
| 404 | `not_found` | Post not found. |
| 409 | `invalid_state` | The Post is not collecting or review, or review already has a message ID. |
| 502 | `shortlist_failed` | Every AI batch failed and fallback is disabled. |

### POST /posts/{id}/review-message

Auth: bot.

Records the Discord review message and opens the ballot.

Request:

```json
{
  "message_id": "1180000000000000000",
  "channel_id": "1170000000000000000"
}
```

The Post must be `review`. The first successful call stores `shortlist_message_id`, `review_channel_id`, `review_started_at`, and `ballot_deadline_at`. The deadline is `now + BALLOT_WINDOW_HOURS`. The status stays `review`.

A repeated call with the same message ID and channel ID returns 200 with `already_recorded=true` and does not move the deadline. A different message ID, or the same message ID with a different channel ID, returns `409 review_message_conflict`.

Response 200:

```json
{
  "post": {
    "id": 42,
    "status": "review",
    "shortlist_message_id": "1180000000000000000",
    "review_channel_id": "1170000000000000000",
    "review_started_at": "2026-12-03T18:00:05+00:00",
    "ballot_deadline_at": "2026-12-05T18:00:05+00:00",
    "ballot_extensions": 0,
    "ballot_count": 0
  },
  "already_recorded": false
}
```

| Status | Code | Condition |
|---|---|---|
| 404 | `not_found` | Post not found. |
| 409 | `invalid_state` | The Post is not in `review`. |
| 409 | `review_message_conflict` | A different review message ID or channel ID is already stored. |

## Ballots

### PUT /posts/{id}/ballots/{user_id}

Auth: bot.

Creates or replaces a curator ballot. The latest ballot wins until the deadline.

`user_id` is a Discord user ID string. The backend trusts the bot to check the curator role. The bot must not send a user ID that failed the role check.

Request:

```json
{
  "post_item_ids": [17, 21]
}
```

Rules:

- `post_item_ids` must contain 1 to `BALLOT_MAX_PICKS` unique IDs.
- Every ID must belong to this Post and have `decision=shortlisted`.
- The Post must be `review`.
- `ballot_deadline_at` must be set and must be in the future.
- The operation replaces the previous ballot in one transaction. It never creates a second ballot for the same user.

Response 200:

```json
{
  "post_id": 42,
  "ballot": {
    "user_id": "123456789012345678",
    "post_item_ids": [17, 21],
    "created_at": "2026-12-03T18:05:00+00:00",
    "updated_at": "2026-12-03T18:10:00+00:00"
  },
  "ballot_count": 3,
  "counts": [
    {
      "post_item_id": 17,
      "vote_count": 3
    },
    {
      "post_item_id": 18,
      "vote_count": 1
    }
  ]
}
```

`counts` includes every candidate, including candidates with zero votes.

| Status | Code | Condition |
|---|---|---|
| 404 | `not_found` | Post not found. |
| 409 | `invalid_state` | The Post is not in `review`, or the deadline is not set. |
| 409 | `ballot_closed` | The deadline has passed. |
| 422 | `validation_error` | The picks are empty, too many, duplicated, or not shortlisted items of this Post. |

### DELETE /posts/{id}/ballots/{user_id}

Auth: bot.

Withdraws a curator ballot. It uses the same state, deadline, and auth rules as `PUT`.

The endpoint is idempotent. If the user has no ballot, it returns 200 with `ballot=null` and the current counts. It writes a `ballot_withdrawn` event only when a ballot existed.

Response 200:

```json
{
  "post_id": 42,
  "ballot": null,
  "ballot_count": 2,
  "counts": [
    {
      "post_item_id": 17,
      "vote_count": 2
    },
    {
      "post_item_id": 18,
      "vote_count": 1
    }
  ]
}
```

| Status | Code | Condition |
|---|---|---|
| 404 | `not_found` | Post not found. |
| 409 | `invalid_state` | The Post is not in `review`, or the deadline is not set. |
| 409 | `ballot_closed` | The deadline has passed. |

### POST /posts/{id}/extend

Auth: bot.

Adds one ballot extension. The request has no body.

The Post must be `review` and `ballot_deadline_at` must be set. The new deadline is the current deadline plus `BALLOT_EXTENSION_HOURS`. If `BALLOT_MAX_EXTENSIONS` is positive and the Post already used that many extensions, the endpoint returns `409 extension_limit_reached`.

Extensions are allowed after the deadline as long as the Post is still `review` and has not been closed. This is how the bot handles a no-quorum close.

Response 200:

```json
{
  "post_id": 42,
  "status": "review",
  "ballot_deadline_at": "2026-12-06T18:00:05+00:00",
  "ballot_extensions": 1,
  "max_extensions": 0
}
```

`max_extensions=0` means unlimited.

| Status | Code | Condition |
|---|---|---|
| 404 | `not_found` | Post not found. |
| 409 | `invalid_state` | The Post is not in `review`, the deadline is not set, or the Post is closed. |
| 409 | `extension_limit_reached` | The extension cap is reached. |

### POST /posts/{id}/close

Auth: bot.

Closes ballots and writes the selection. The request has no body.

The Post must be `review` and `ballot_deadline_at` must be set. If the review message was never recorded, the endpoint returns `409 invalid_state`. If the Post is already `selected`, `ready`, or `published`, the endpoint returns the current selection with `already_closed=true`. If it is `collecting` or `cancelled`, the endpoint returns `409 invalid_state`.

Quorum is `BALLOT_MIN_BALLOTS`, which defaults to 1. If the Post has fewer ballots, the endpoint returns `409 no_quorum` and changes nothing.

The tally counts distinct ballots that include each item. It selects up to `BALLOT_MAX_PICKS` items with at least one vote, sorted by vote count descending, then `post_items.rank` ascending, then `news_items.created_at` ascending. It does not fill empty slots. It marks the selected items `selected` with positions 1 to N, marks the other shortlisted items `not_chosen`, and sets `closed_at` and `selected_at`.

Response 200:

```json
{
  "post_id": 42,
  "status": "selected",
  "ballot_count": 3,
  "selected": [
    {
      "post_item_id": 17,
      "position": 1,
      "rank": 1,
      "vote_count": 3,
      "title": "Timișoara AI lab opens",
      "summary": "A new applied AI lab opened in the city this week.",
      "url": "https://example.com/ai-lab",
      "canonical_url": "https://example.com/ai-lab",
      "tags": ["ai", "local"],
      "source": "Timișoara Tech Weekly #42",
      "item_date": "2026-12-01T09:30:00+00:00"
    }
  ],
  "not_chosen": [18, 19],
  "closed_at": "2026-12-05T18:00:00+00:00",
  "already_closed": false
}
```

| Status | Code | Condition |
|---|---|---|
| 404 | `not_found` | Post not found. |
| 409 | `invalid_state` | The Post is `collecting` or `cancelled`, or the review message was never recorded. |
| 409 | `no_quorum` | The ballot count is below `BALLOT_MIN_BALLOTS`. |

## Body and publish

### POST /posts/{id}/body

Auth: bot.

Generates the body. The request has no body.

The Post must be `selected` or `ready`. The endpoint uses the selected item snapshots only. It writes an AI intro and reuses each item summary. If the AI fails and `POST_BODY_FALLBACK_ENABLED=true`, it writes a deterministic fallback intro and sets `body_mode=fallback`. If fallback is disabled, it returns `502 body_failed`.

A successful call sets the Post to `ready` and stores `body_intro`, `body`, `body_mode`, `body_generated_at`, `body_run_id`, `body_model`, `body_prompt_tokens`, and `body_completion_tokens`. Regeneration in `ready` replaces the previous body. If regeneration fails and the Post was already `ready`, the previous body remains.

`POST_BODY_REQUIRE_APPROVAL` is a bot setting. The backend always moves the Post to `ready`. The bot decides whether to publish immediately or wait for an approval button.

Response 200:

```json
{
  "post_id": 42,
  "status": "ready",
  "body_intro": "A new AI lab, a seed round, and a robotics win made this a strong week in Timișoara.",
  "body": "A new AI lab, a seed round, and a robotics win made this a strong week in Timișoara.\n\n1. Timișoara AI lab opens\nhttps://example.com/ai-lab\n...",
  "body_mode": "ai",
  "body_run_id": 9,
  "generated_at": "2026-12-05T18:01:00+00:00",
  "model": "gpt-4.1-mini",
  "prompt_tokens": 800,
  "completion_tokens": 120,
  "error": null,
  "items": [
    {
      "post_item_id": 17,
      "position": 1,
      "title": "Timișoara AI lab opens",
      "summary": "A new applied AI lab opened in the city this week.",
      "blurb": null,
      "url": "https://example.com/ai-lab",
      "canonical_url": "https://example.com/ai-lab",
      "tags": ["ai", "local"],
      "source": "Timișoara Tech Weekly #42",
      "item_date": "2026-12-01T09:30:00+00:00"
    }
  ]
}
```

The `body` string is the full rendered preview used for audit. The bot uses `body_intro` as the Discord message content and one embed per item from `items`.

| Status | Code | Condition |
|---|---|---|
| 404 | `not_found` | Post not found. |
| 409 | `invalid_state` | The Post is not `selected` or `ready`, or it has no selected items. |
| 502 | `body_failed` | The AI failed and fallback is disabled. |

### POST /posts/{id}/publish

Auth: bot.

Records the final Discord message. The request body contains the Discord IDs only. The backend does not accept rendered content.

Request:

```json
{
  "message_id": "1180000000000000000",
  "channel_id": "1170000000000000000"
}
```

The Post must be `ready` with a generated body. If the Post is already `published` with the same message ID and channel ID, the endpoint returns 200 with `already_published=true`. If it is published with a different message ID or channel ID, it returns `409 already_published`. If it is not ready and not already published with this message ID, it returns `409 invalid_state`.

Response 200:

```json
{
  "post_id": 42,
  "status": "published",
  "published_message_id": "1180000000000000000",
  "published_channel_id": "1170000000000000000",
  "published_at": "2026-12-05T18:02:00+00:00",
  "already_published": false
}
```

After publish, the body is immutable. A later `POST /body` returns `409 invalid_state`.

| Status | Code | Condition |
|---|---|---|
| 404 | `not_found` | Post not found. |
| 409 | `invalid_state` | The Post is not `ready` and is not already published with this message ID. |
| 409 | `already_published` | The Post is published with a different message ID or channel ID. |

## Operations

### POST /posts/{id}/bot-state

Auth: bot.

Records the bot's reminder and deadline markers. The endpoint does not change the Post status and is allowed in every status.

Request:

```json
{
  "reminder_sent": true,
  "deadline_action": "notify"
}
```

At least one field is required.

- `reminder_sent=true` sets `reminder_sent_at` to the server time.
- `deadline_action` sets `deadline_action_at` to the server time and records the action in `post_events`. Allowed values are `notify`, `close`, `extend`, `wait`, and `cancel`.

The first value wins. A later call does not overwrite a stored timestamp. The response lists the fields that changed. The backend writes the audit event only when it sets the timestamp. Call this endpoint after the policy action completes.

Response 200:

```json
{
  "post": {
    "id": 42,
    "status": "review",
    "reminder_sent_at": "2026-12-04T18:00:00+00:00",
    "deadline_action_at": null
  },
  "changed": ["reminder_sent_at"]
}
```

| Status | Code | Condition |
|---|---|---|
| 404 | `not_found` | Post not found. |
| 422 | `validation_error` | Neither field is set, or `deadline_action` is not an allowed value. |

### POST /posts/{id}/cancel

Auth: admin.

Cancels the Post. The body is optional.

Request:

```json
{
  "reason": "duplicate week"
}
```

The reason is capped at 200 characters. If omitted, the backend stores `admin`.

Cancellation is allowed in `collecting`, `review`, `selected`, and `ready`. It is rejected in `published`. Cancelling an already cancelled Post returns 200 with `already_cancelled=true` and the original `cancelled_at`.

Cancelling the collecting Post creates a replacement collecting Post for the current week and returns `replacement_post_id`. The cancelled Post keeps its items and they are not reused.

Response 200:

```json
{
  "post_id": 42,
  "status": "cancelled",
  "cancel_reason": "duplicate week",
  "cancelled_at": "2026-12-03T17:00:00+00:00",
  "already_cancelled": false,
  "replacement_post_id": null
}
```

The bot updates or removes the Discord review or preview messages. The backend does not call Discord.

| Status | Code | Condition |
|---|---|---|
| 404 | `not_found` | Post not found. |
| 409 | `invalid_state` | The Post is `published`. |

### POST /api/v1/emails/{id}/reprocess

Auth: ingest.

This is an existing route. If any news item from the email is attached to a Post that is not `collecting`, the route returns `409 invalid_state` with `context.post_id`, `context.post_status`, and `context.reason=post_locked`. The digest stays unchanged.

If the email is not linked to a locked Post, the route replaces the digest. The old `post_items` cascade with the old `news_items`, and the new items attach to the collecting Post. Success returns `202 Accepted`.

### GET /healthz

Public.

Returns the build version, email queue counts, processor state, Post counts by status, and the active Post ID. `active_post_id` uses the same rule as `GET /posts/current`.

```json
{
  "status": "ok",
  "version": "abc1234",
  "queue": {
    "queued": 0,
    "processing": 0,
    "processed": 12,
    "failed": 0
  },
  "processor_running": true,
  "posts": {
    "collecting": 1,
    "review": 0,
    "selected": 0,
    "ready": 0,
    "published": 8,
    "cancelled": 0
  },
  "active_post_id": 43
}
```

## Error codes

| HTTP | Code | When | Context |
|---|---|---|---|
| 401 | `unauthorized` | Missing or invalid bearer token. | Empty. |
| 404 | `not_found` | Post not found. | Empty. |
| 409 | `invalid_state` | The action is not allowed in the current state. | `current_status`, `allowed_statuses`. |
| 409 | `no_quorum` | Close has too few ballots. | `ballot_count`, `min_ballots`. |
| 409 | `already_published` | Publish uses a different message ID or channel ID than the stored one. | `published_message_id`, `published_channel_id`. |
| 409 | `review_message_conflict` | Review message uses a different message ID or channel ID than the stored one. | `stored_message_id`, `stored_channel_id`. |
| 409 | `extension_limit_reached` | Extend is past the configured cap. | `ballot_extensions`, `max_extensions`. |
| 409 | `ballot_closed` | A ballot arrives after the deadline. | `ballot_deadline_at`. |
| 409 | `idempotency_conflict` | The same key is reused with a different request. | Empty. |
| 409 | `idempotency_in_progress` | The first request with this key is still running. | Empty. Sends `Retry-After: 1`. |
| 422 | `validation_error` | Domain validation failed for a ballot, bot-state field, or Idempotency-Key. | Field-specific. Ballot errors include `reason` and may include `max_picks` or the invalid IDs. Bot-state errors include `reason` or `deadline_action` with `allowed`. An invalid key includes `reason=invalid_idempotency_key`. |
| 500 | `server_misconfigured` | A required token is not configured. | `variable`. |
| 500 | `internal_error` | Unexpected server error. | Empty. |
| 502 | `shortlist_failed` | Every AI batch failed and fallback is disabled. | `run_id`, `error`. |
| 502 | `body_failed` | The AI intro failed and fallback is disabled. | `run_id`, `error`. |

Pydantic request shape errors return the standard FastAPI 422 body, where `detail` is a list. The bot should treat both shapes as validation failures.

## Configuration

Every value is an environment variable with a safe default.

| Variable | Default | Meaning |
|---|---|---|
| `BOT_TOKEN` | empty | Bot bearer token. |
| `ADMIN_TOKEN` | empty | Admin bearer token. |
| `IDEMPOTENCY_TTL_HOURS` | `24` | Stored idempotency response lifetime. |
| `WEEK_TIMEZONE` | `Europe/Bucharest` | Week boundary timezone. |
| `WEEK_START_DAY` | `0` | Monday, using Python weekday numbering. |
| `BALLOT_MAX_PICKS` | `5` | Maximum picks per ballot. |
| `BALLOT_MIN_BALLOTS` | `1` | Quorum before close. Must be at least 1. |
| `BALLOT_WINDOW_HOURS` | `48` | Initial review window. |
| `BALLOT_EXTENSION_HOURS` | `24` | Added by one extension. |
| `BALLOT_MAX_EXTENSIONS` | `0` | Extension cap. `0` means unlimited. |
| `SHORTLIST_CANDIDATE_COUNT` | `10` | Number of candidates. |
| `SHORTLIST_BATCH_SIZE` | `50` | Items per AI call. |
| `SHORTLIST_SUMMARY_MAX_CHARS` | `500` | Summary truncation for the prompt. |
| `SHORTLIST_AI_TEMPERATURE` | `0.2` | Model temperature. |
| `SHORTLIST_MAX_ATTEMPTS` | `3` | Attempts per batch before fallback. |
| `SHORTLIST_FALLBACK_ENABLED` | `true` | Allow deterministic fallback. |
| `SHORTLIST_MAX_REASON_CHARS` | `200` | Reason length cap. |
| `POST_BODY_TONE` | `casual` | Intro tone. |
| `POST_BODY_INTRO_MAX_CHARS` | `600` | Intro length cap. |
| `POST_BODY_ITEM_MAX_CHARS` | `700` | Item text cap. |
| `POST_BODY_TOTAL_MAX_CHARS` | `5500` | Rendered body cap. |
| `POST_BODY_AI_TEMPERATURE` | `0.4` | Model temperature. |
| `POST_BODY_MAX_ATTEMPTS` | `3` | Attempts before fallback. |
| `POST_BODY_FALLBACK_ENABLED` | `true` | Allow a deterministic intro. |
| `LOG_LEVEL` | `INFO` | Root log level. |
| `LOG_FORMAT` | `text` | `text` for local development, `json` for production. |

The backend validates these settings at startup. `BALLOT_MAX_PICKS`, `BALLOT_MIN_BALLOTS`, and `SHORTLIST_CANDIDATE_COUNT` must be at least 1.

## Audit events

The backend writes one `post_events` row for every lifecycle change. It writes one `post_ballot_events` row for every ballot submit and withdraw.

| Event | Written by | Metadata |
|---|---|---|
| `created` | Startup bootstrap, next Post creation, replacement Post creation | `period_start`, `period_end`, `reason`. |
| `shortlisted` | Shortlist | `run_id`, `mode`, `candidate_count`, `regenerated`. |
| `review_posted` | Review message | `message_id`, `channel_id`, `ballot_deadline_at`. |
| `ballot_submitted` | Ballot PUT | `picks`, `interaction_id`. |
| `ballot_withdrawn` | Ballot DELETE | `picks`, `interaction_id`. |
| `extended` | Extend | `ballot_extensions`, `ballot_deadline_at`, `previous_ballot_deadline_at`. |
| `reminder_sent` | Bot state | `interaction_id`. |
| `deadline_action` | Bot state | `action`, `interaction_id`. |
| `closed` | Close | `ballot_count`, `selected_count`, `selected_post_item_ids`, `min_ballots`. |
| `body_generated` | Body | `run_id`, `mode`, `item_count`. |
| `published` | Publish | `message_id`, `channel_id`. |
| `cancelled` | Cancel, no-news shortlist | `reason`. |
| `failed` | Unexpected lifecycle failure | `action`, `error`, `request_id` when the request has one. |

`actor_type` is `bot`, `admin`, `scheduler`, or `system`. It comes from the token that called the route, except the host scheduler, which identifies itself as `scheduler`. The startup bootstrap writes `system`. `actor_id` is the Discord user ID from `X-Actor-Id` or the ballot path, otherwise null. Unexpected lifecycle failures write a `failed` event with the action and the error text, plus the request ID when the request has one. Expected validation errors do not write a `failed` event.

## OpenAPI

FastAPI serves `/openapi.json` and `/docs`. Request bodies use Pydantic models. Response bodies are documented in this file; the app does not yet publish response schemas or examples in OpenAPI.

If a generated OpenAPI schema and this document disagree, the generated schema is the source of truth. Update this document in the same change that updates the schema.

## Bot review checklist

- Confirm the token split and the role mapping.
- Confirm `GET /posts/current` returns the review Post first and `GET /posts/collecting` returns the next collecting Post.
- Confirm `POST /publish` accepts the Discord IDs only.
- Confirm the error codes and the `detail` object.
- Confirm `source` and `item_date` cover the review and final post fields the bot renders.
- Confirm the reminder and deadline markers through `POST /posts/{id}/bot-state`.
- Confirm the recovery flow uses the existing body and publish endpoints.
