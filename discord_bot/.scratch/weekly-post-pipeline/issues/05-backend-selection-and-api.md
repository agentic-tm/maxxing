# Backend: Selection API and state transitions

Type: grilling
Status: resolved. Contract update: 2026-12-04 (see the end of this file).
Blocked by: 02, 03, 04
Area: backend

## Question

Define how the bot submits the human choice of five items and how the backend transitions the Post.

Decide:

- API shape for submitting the selection: `POST /api/v1/posts/{id}/select` with five news-item IDs? Include expected state/version for concurrency?
- Authorization: same `INGEST_TOKEN`, a separate `BOT_TOKEN`, or curator identity forwarded from Discord? How is `selected_by` recorded?
- Validation: exactly five, all shortlisted, all belong to this Post. What if there are fewer than five candidates? What if a curator submits fewer or more?
- Selection model:
  - one authorized curator submits five choices;
  - or multiple curators each submit a ranked/grade choice and the backend aggregates.
  - Proposed: one submission of five; the simpler interpretation of "we choose the best 5."
- Idempotency and concurrency:
  - repeated calls;
  - changing the selection before body generation;
  - a publish racing a re-selection;
  - stale UI from a restarted bot.
- Marking: selected five become `selected`; the other five candidates become `not_chosen`. What about candidates that were never resolved because of a timeout?
- Status guards: which transitions are legal, what HTTP status is returned for an invalid transition, and which operations are idempotent.
- Cancellation and reopening: what happens to the Post's items and Discord messages?
- Reprocess protection: once items are shortlisted or selected, can the source digest be reprocessed?
- What candidate-message and final-message Discord IDs are stored, and through which endpoints?

## Answer

### API surface

Base path `/api/v1/posts`. All routes require a bearer token.

| Method | Route | Auth | Purpose |
|---|---|---|---|
| `GET` | `/posts/current` | bot | Review Post first, else the collecting Post. |
| `GET` | `/posts/collecting` | bot | The next collecting Post. |
| `GET` | `/posts/{id}` | bot | Post state, period, deadlines, and item counts. |
| `GET` | `/posts/{id}/candidates` | bot | Shortlisted `post_item_id` values, snapshots, aggregate counts, and ballot count. |
| `POST` | `/posts/{id}/shortlist` | admin | Generate or regenerate the shortlist. |
| `POST` | `/posts/{id}/review-message` | bot | Store the review message and channel IDs and start the ballot deadline. |
| `PUT` | `/posts/{id}/ballots/{user_id}` | bot | Create or replace a curator ballot. |
| `DELETE` | `/posts/{id}/ballots/{user_id}` | bot | Withdraw a ballot. |
| `POST` | `/posts/{id}/extend` | bot or admin | Add one deadline extension. |
| `POST` | `/posts/{id}/bot-state` | bot | Record reminder and deadline markers. |
| `POST` | `/posts/{id}/close` | bot or admin | Close ballots and compute the selection. Idempotent. |
| `POST` | `/posts/{id}/cancel` | admin | Cancel any non-terminal Post. |
| `GET` | `/posts/{id}/results` | admin | Ballot audit and selection result. |
| `POST` | `/posts/{id}/body` | bot or admin | Generate or regenerate the body. |
| `POST` | `/posts/{id}/publish` | bot | Record the final message ID and channel ID. |

`INGEST_TOKEN` stays for the Worker and existing read routes. Use a separate `BOT_TOKEN` for the bot and `ADMIN_TOKEN` for operator routes. Secrets are env variables.

### Candidate list

`GET /posts/{id}/candidates` returns:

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
      "title": "...",
      "summary": "...",
      "url": "...",
      "canonical_url": "...",
      "tags": ["..."],
      "source": "...",
      "item_date": "2026-12-01T09:30:00+00:00",
      "vote_count": 4
    }
  ]
}
```

It includes aggregate `vote_count` and `ballot_count` so the bot can update live counts. It never includes voter identities. Detailed ballot audit stays on `/results`, which is admin-only.

### Ballot rules

- Body: `{ "post_item_ids": [1, 4, 7] }`.
- Accept 1 to `BALLOT_MAX_PICKS` unique IDs.
- Every ID must belong to this Post and have `decision = shortlisted`.
- One ballot per `(post_id, user_id)`. A new `PUT` replaces the previous picks in one transaction.
- Latest ballot wins until the deadline.
- `DELETE` removes the ballot and records a withdraw event.
- Reject ballots after close or after `ballot_deadline_at` with `409 Conflict`.
- Reject ballots from a user who is not an authorized curator in the bot. The backend trusts the bot token and records the Discord user ID it receives.

### Deadlines and quorum

- `ballot_deadline_at` is set when the review message is stored. Default window is `BALLOT_WINDOW_HOURS`.
- `POST /extend` adds `BALLOT_EXTENSION_HOURS` and increments `ballot_extensions`.
- `BALLOT_MAX_EXTENSIONS` defaults to `0`, meaning unlimited extensions. Set a positive value to cap them.
- `POST /close` requires at least `BALLOT_MIN_BALLOTS` current ballots. Default is 1.
- If the quorum is not met, `close` returns `409 Conflict` with `reason = "no_quorum"`. The bot calls `/extend`.
- Extensions continue until a ballot exists or an admin cancels. No AI fallback selection.
- If there are no ballots, do not fall back to AI selection. The weekly post does not ship without at least one curator ballot.

### Tally and selection

- Count distinct ballots that include each `post_item_id`.
- Selected items are the items with at least one vote, capped at `BALLOT_MAX_PICKS`.
- Sort by inclusion count descending, then `post_items.rank` ascending, then `news_items.created_at` ascending.
- Do not fill empty slots. If only three items receive votes, select three.
- Mark selected items `selected` and set `position` 1 to N.
- Mark other shortlisted items `not_chosen`.
- Set `posts.status = selected`, `posts.selected_at`, and `posts.closed_at`.
- Close is idempotent. If the Post is already `selected`, `ready`, or `published`, return the current selection. If it is `cancelled`, return `409`.

### Close trigger

- For now, a bot command calls `POST /posts/{id}/close`.
- The external scheduler is planned. It will call the same endpoint after the deadline.
- The API does not run a background close loop.

### Schema additions

Add to `posts`:

- `review_started_at`
- `ballot_deadline_at`
- `ballot_extensions`
- `reminder_sent_at`
- `deadline_action_at`
- `closed_at`
- `published_channel_id`
- `cancel_reason`
- `cancelled_at`
- shortlist fields from Backend: Weekly shortlist and dedupe

Existing `shortlist_message_id`, `review_channel_id`, and `published_message_id` cover the Discord message IDs. There are no per-candidate message IDs because the review is one message.

### Concurrency and audit

- `PUT` ballot locks the Post row, validates state, deletes old ballot items, inserts new items, and writes a `post_ballot_events` row.
- `close` locks the Post row and only one transition can win.
- `review-message` is idempotent by message ID and channel ID. A second call with the same pair returns success. A different pair returns `409`.
- Every ballot submit and withdraw records the Discord user ID, interaction ID, picks, and timestamp.

### Environment settings

| Env variable | Default | Meaning |
|---|---|---|
| `BALLOT_MAX_PICKS` | `5` | Maximum picks per ballot. |
| `BALLOT_MIN_BALLOTS` | `1` | Quorum before close. |
| `BALLOT_WINDOW_HOURS` | `48` | Initial review window. |
| `BALLOT_EXTENSION_HOURS` | `24` | Added by one extension. |
| `BALLOT_MAX_EXTENSIONS` | `0` | Extension cap. `0` means unlimited. |
| `BOT_TOKEN` | empty | Bot bearer token. |
| `ADMIN_TOKEN` | empty | Admin bearer token. |

The bot decides who may vote through its curator role or user allowlist. The backend records the user ID and enforces one ballot per user.

### Consequences

- The final post can contain one to five items.
- Body generation and final rendering must handle a variable item count.
- No AI fallback selection when nobody votes. The week waits or extends until a curator votes. An admin can cancel.
- Close is manual today and scheduled later.
- Admin and bot credentials are separate.

## Contract update (2026-12-04)

The API contract adds these response and behavior details.

- Candidates add `source`, `item_date`, `decision`, and `position`.
- Ballot PUT and DELETE responses include `ballot_count` and per-candidate vote counts.
- `POST /review-message` is idempotent by message ID and channel ID. A different pair returns `409 review_message_conflict`.
- `POST /extend` returns `max_extensions`.
- `POST /close` requires a recorded review message. It returns the selected items, not chosen IDs, and `already_closed`.
- `POST /cancel` is allowed in any non-terminal state. It returns `already_cancelled` and `replacement_post_id`.
- `POST /body` returns the intro, rendered body, mode, run, and items. The backend always moves the Post to `ready`.
- `POST /publish` accepts message ID and channel ID only and is idempotent by both. A different pair returns `409 already_published`.
- `POST /bot-state` records `reminder_sent_at` and `deadline_action_at`.
- `Idempotency-Key` is optional. Domain errors use the `detail` object with a stable code.
- Link: [weekly-post-api.md](../../../docs/weekly-post-api.md).
