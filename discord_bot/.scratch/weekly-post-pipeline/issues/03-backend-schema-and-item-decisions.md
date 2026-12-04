# Backend: Post/news-item schema and item decisions

Type: grilling
Status: resolved. Contract update: 2026-12-04 (see the end of this file).
Blocked by: 02
Area: backend

## Question

Define the persistence model for Posts and their news items.

Decide:

- Relationship shape:
  - direct `news_items.post_id` foreign key, strictly one Post per item;
  - or a `post_items` join table with `UNIQUE(news_item_id)`, which has the same one-to-many cardinality but is easier to migrate and can later become many-to-many.
  - Proposed: `post_items`, unless ticket 03 settles that items are never reused and a direct FK is preferred.
- Item decision states. Proposed: `shortlisted`, `selected`, `not_chosen`, `filtered_out`, `duplicate`. What state does an item outside the top 10 get? Is it terminal?
- Can a rejected or filtered item be considered in a later week?
  - If yes, the relation must be many-to-many and `UNIQUE(news_item_id)` must be dropped.
  - Proposed: no reuse; keep the unique constraint.
- What snapshots does a post item need at publish time (title, summary, URL, tags) so a later digest reprocess cannot corrupt a published post?
- Alembic migration and backfill:
  - how to add the new tables/columns;
  - whether existing `news_items` are eligible for the first Post;
  - whether a first Post is seeded automatically.
- Constraints and indexes: one Post per item, unique positions, one active Post, lookup by decision/status.
- What happens when an email's digest is reprocessed after its items are linked or shortlisted? Proposed: block reprocess once the Post has left `collecting`, and preserve snapshots.
- What audit fields are required (`selected_by`, timestamps, rank/reason, Discord IDs)?

## Answer

Use a `post_items` join table with `UNIQUE(news_item_id)`. Do not add `post_id` to `news_items`. The unique constraint keeps the one-Post-per-item rule, and the join table avoids altering the existing digest tables.

### Tables

#### `posts`

| Column | Notes |
|---|---|
| `id` | Primary key. |
| `status` | `collecting`, `review`, `selected`, `ready`, `published`, `cancelled`. |
| `period_start`, `period_end` | Local dates for the Monday-Sunday week. |
| `shortlist_message_id`, `review_channel_id` | Discord review message and channel. |
| `body` | Generated final body. |
| `body_model`, `body_prompt_tokens`, `body_completion_tokens` | Generation metadata. |
| `created_at`, `shortlisted_at`, `selected_at`, `body_generated_at`, `published_at` | Lifecycle timestamps. |
| `published_message_id` | Final Discord message. |
| `error` | Last failure summary. |

Add a partial unique index so only one `collecting` Post can exist:

```sql
CREATE UNIQUE INDEX posts_one_collecting
ON posts (status)
WHERE status = 'collecting';
```

#### `post_items`

| Column | Notes |
|---|---|
| `id` | Primary key. |
| `post_id` | FK to `posts`, `ON DELETE CASCADE`. |
| `news_item_id` | FK to `news_items`, `ON DELETE CASCADE`. |
| `decision` | `pending`, `shortlisted`, `selected`, `not_chosen`, `filtered_out`, `duplicate`. Default `pending`. |
| `rank` | Nullable 1-10 AI shortlist rank. |
| `position` | Nullable 1-5 final post position. |
| `duplicate_of_id` | Nullable self-FK to the kept `post_items` row. |
| `decision_reason` | Short audit note for duplicate or filtered items. |
| `title_snapshot`, `summary_snapshot`, `url_snapshot`, `canonical_url_snapshot`, `tags_snapshot`, `source_snapshot`, `item_date_snapshot` | Copied from `news_items` and the source email at shortlist time. |
| `created_at`, `decided_at` | Timestamps. |

Constraints:

- `UNIQUE(news_item_id)` enforces one Post per item.
- `UNIQUE(post_id, rank)` where `rank IS NOT NULL`.
- `UNIQUE(post_id, position)` where `position IS NOT NULL`.
- Index `(post_id, decision)` for review and tally queries.

`decision` states:

- `pending`: attached to a collecting Post, not yet shortlisted.
- `shortlisted`: in the top 10.
- `selected`: in the final selection, which can contain one to five items.
- `not_chosen`: shortlisted but not selected.
- `filtered_out`: valid but outside the top 10.
- `duplicate`: duplicate of another item.

#### `post_ballots`

| Column | Notes |
|---|---|
| `id` | Primary key. |
| `post_id` | FK to `posts`, `ON DELETE CASCADE`. |
| `user_id` | Discord user ID. |
| `created_at`, `updated_at` | Timestamps. |

`UNIQUE(post_id, user_id)` enforces one current ballot per curator. Latest submission wins.

#### `post_ballot_items`

| Column | Notes |
|---|---|
| `ballot_id` | FK to `post_ballots`, `ON DELETE CASCADE`. |
| `post_item_id` | FK to `post_items`, `ON DELETE CASCADE`. |

Primary key `(ballot_id, post_item_id)`. The app validates one to five picks in a transaction. Postgres cannot express the five-row maximum as a simple check constraint. Use app validation, or add a deferred constraint trigger if database-level enforcement is required.

#### `post_ballot_events`

Append-only audit row per submit or withdraw:

- `post_id`, `user_id`, `action` (`submit` or `withdraw`), `picks` as JSONB, `interaction_id`, `created_at`.

### Snapshots and reprocessing

- Snapshot `title`, `summary`, `url`, `canonical_url`, and `tags` into `post_items` when the item is shortlisted.
- The review message and final body read the snapshot, not live `news_items`.
- Allow digest reprocessing while the Post is `collecting`. The digest rows are replaced, `post_items` cascade, and the new items attach to the same collecting Post.
- Block reprocessing once the Post leaves `collecting`. Return `409 Conflict` if any item from the digest is linked to a Post in `review`, `selected`, `ready`, `published`, or `cancelled`.
- A cancelled Post keeps its items. They are not reused.

### Bootstrap and backfill

- No backfill of existing `news_items`.
- On startup, if no Post exists, create one `collecting` Post for the current `Europe/Bucharest` week.
- Existing news items stay unlinked and do not appear in the first Post.
- If a crash leaves no collecting Post, startup creates one for the current week.

### Tally

- Count distinct ballots that include each `post_item_id`.
- Sort by inclusion count descending.
- Tie-break by `post_items.rank` ascending, then `news_items.created_at` ascending.
- Mark up to five voted items `selected` and set `position` 1 to N. Do not fill empty slots. Mark the other shortlisted items `not_chosen`.

### Consequences

- No `curation_status` column on `news_items`.
- No `curation_rounds` table for v1.
- `post_items` is the single source of per-Post decision state and snapshots.
- The selection API accepts one to five `post_item_id` values.
- The bot never reads live `news_items` for a review or final post. It reads the snapshot.

## Contract update (2026-12-04)

The API contract adds these schema details.

- `post_items` snapshots add `source_snapshot` and `item_date_snapshot`. `source` is the newsletter subject, falling back to the envelope sender. `item_date` is `news_items.created_at`.
- `posts` adds `cancel_reason`, `cancelled_at`, `reminder_sent_at`, and `deadline_action_at`.
- The reprocess guard returns `409 invalid_state` with `context.reason=post_locked`, `context.post_id`, and `context.post_status`.
- Link: [weekly-post-api.md](../../../docs/weekly-post-api.md).
