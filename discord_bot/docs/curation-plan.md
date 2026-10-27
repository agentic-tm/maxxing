# Weekly News Curation Plan

Status: draft
Last updated: 2026-10-22

## Goal

Turn incoming newsletter emails into a curated weekly Discord post.

News is parsed and stored as it arrives. Once a week, the service uses AI to
deduplicate and rank the stored news, the Discord bot presents the top 10
candidates for reaction-based grading, and the final top 5 are turned into a
persisted post and published to Discord.

## Component responsibilities

| Component | Responsibility |
|---|---|
| Cloudflare Worker | Forwards inbound email as raw MIME |
| App / API | Parses email, stores news items, runs all AI work, persists rounds, votes, posts |
| Discord bot | Posts candidate messages, collects reactions, posts the final message |
| Weekly cron | Triggers round preparation through the API |
| PostgreSQL | Source of truth for news items, curation rounds, votes, and posts |

All AI processing stays in the app service. The bot must not need an AI key,
prompts, embeddings, or ranking logic.

## High-level flow

```text
Email worker
  -> POST /api/v1/ingest/emails
  -> API parses the email
  -> news_items stored with curation_status = new

Weekly cron
  -> POST /api/v1/curation/rounds/prepare
       -> select new news_items
       -> exact dedupe by canonical URL / normalized title
       -> AI near-duplicate clustering
       -> AI importance ranking
       -> mark duplicates deduped
       -> select top 10 candidates
       -> store round with status = prepared

Discord bot
  -> GET /api/v1/curation/rounds/pending
  -> post 10 candidate messages in the curation channel
  -> add 1-5 reactions to each
  -> save Discord message IDs through the API
  -> round status = voting

Curators
  -> grade candidates with reactions
  -> bot records votes through the API

Finalization
  -> POST /api/v1/curation/rounds/{id}/finalize
       -> compute top 5 from votes
       -> AI generates the post body from the selected news
       -> create posts + post_items
       -> post status = ready
       -> round status = post_ready

Discord bot
  -> GET /api/v1/posts/{id}
  -> post the final message to the publish channel
  -> POST /api/v1/posts/{id}/published with Discord message ID
  -> API marks:
       post = published
       top 5 news_items = picked
       other candidates = not_picked
       duplicates = deduped
       round = published
```

## Terminology

- **News item** — one saved news story extracted from a newsletter.
- **Curation round** — one weekly selection session: top 10 candidates and votes.
- **Candidate** — a news item in the top 10 for a round.
- **Post** — the generated Discord message body and its relation to the selected
  news items.

The statuses `picked`, `not_picked`, and `deduped` belong to news items. The post
has its own `generating`, `ready`, `published`, and `failed` lifecycle.

## Data model

### Extend `news_items`

Add:

| Column | Notes |
|---|---|
| `curation_status` | `new`, `candidate`, `picked`, `not_picked`, `deduped` |
| `duplicate_of_id` | Nullable FK to the kept news item |
| `importance_score` | AI ranking score |
| `curation_round_id` | Nullable FK to the round that processed it |
| `final_rank` | Nullable final position in the published post |

Existing news items start as `new`.

### `curation_rounds`

| Column | Notes |
|---|---|
| `id` | Primary key |
| `status` | `preparing`, `prepared`, `voting`, `finalizing`, `post_ready`, `published`, `failed` |
| `created_at` | Creation time |
| `prepared_at` | AI preparation completed |
| `finalized_at` | Top 5 computed and post generated |
| `published_at` | Final Discord message confirmed |
| `error` | Optional failure summary |

Only one active round should exist at a time.

### `curation_candidates`

| Column | Notes |
|---|---|
| `id` | Primary key |
| `round_id` | FK to `curation_rounds` |
| `news_item_id` | FK to `news_items` |
| `position` | 1-10 |
| `importance_score` | AI score |
| `discord_message_id` | Candidate message ID |
| `final_rank` | 1-5 if selected, otherwise null |

Constraints:

- unique `(round_id, news_item_id)`
- unique `(round_id, position)`

### `curation_votes`

| Column | Notes |
|---|---|
| `id` | Primary key |
| `candidate_id` | FK to `curation_candidates` |
| `user_id` | Discord user ID |
| `grade` | 1-5 |
| `created_at`, `updated_at` | Audit timestamps |

Constraint: unique `(candidate_id, user_id)`.

### `posts`

| Column | Notes |
|---|---|
| `id` | Primary key |
| `round_id` | Unique FK to `curation_rounds` |
| `title` | Generated post title |
| `body` | Generated intro/overview |
| `status` | `generating`, `ready`, `published`, `failed` |
| `model` | AI model used |
| `prompt_tokens`, `completion_tokens` | Usage |
| `created_at`, `published_at` | Timestamps |
| `discord_message_id` | Final message ID |
| `channel_id` | Published channel ID |
| `error` | Optional failure summary |

One final post per curation round.

### `post_items`

This is the explicit relation between a generated post and the saved news items.

| Column | Notes |
|---|---|
| `id` | Primary key |
| `post_id` | FK to `posts` |
| `news_item_id` | FK to `news_items` |
| `position` | 1-5 |
| `title_snapshot` | Title used in the post |
| `summary_snapshot` | Blurb used in the post |
| `url` | Link used in the post |

Constraints:

- unique `(post_id, news_item_id)`
- unique `(post_id, position)`

Snapshot fields keep the published post stable if a news item is edited later.

## AI curation

All AI work runs in `app/services/curation/`.

### Deduplication

1. Exact dedupe by canonical URL and normalized title.
2. AI near-duplicate clustering across the remaining items.
3. Keep one representative per story.
4. Mark the others `deduped` and set `duplicate_of_id`.
5. Duplicates are excluded from ranking and posting.

### Ranking

Send compact candidates to the AI:

- title
- summary
- URL
- source
- created time

Ranking criteria:

- recency
- relevance to Timișoara and tech
- significance and concreteness
- source diversity
- whether the item is actual news rather than an ad, boilerplate, or navigation

The AI returns an importance score and a short reason per item. Keep the score for
audit and tie-breaking.

### Selecting candidates

- Sort surviving items by AI importance.
- Take the top 10 as `candidate`.
- Mark non-duplicate items outside the top 10 as `not_picked`.
- If fewer than 10 items exist, take all available items.

For large backlogs, batch the AI calls and merge the results.

## Discord bot

The bot is a separate Docker service using `discord.py`. It needs a gateway
connection for reactions.

### Configuration

```dotenv
DISCORD_TOKEN=...
DISCORD_GUILD_ID=...
DISCORD_CURATION_CHANNEL_ID=...
DISCORD_PUBLISH_CHANNEL_ID=...
DISCORD_CURATOR_ROLE_ID=...
API_BASE_URL=http://app:8000
API_TOKEN=...
```

### Commands

| Command | Purpose |
|---|---|
| `/curation start` | Manually prepare a round if none is active |
| `/curation status` | Show the active round and vote counts |
| `/curation finalize` | Compute top 5, generate the post, post it to Discord |
| `/curation cancel` | Cancel the active round |

The weekly cron can prepare rounds automatically. `/curation start` remains useful
for manual recovery or testing.

### Candidate messages

For each of the 10 candidates, the bot:

- posts one message with the title, summary, source, and link;
- adds 1-5 reactions;
- stores the Discord message ID against the candidate.

### Voting semantics

- A curator selects one grade from 1-5 per candidate.
- One vote per `(candidate, user)`.
- Changing grade updates the vote.
- Removing the reaction removes the vote.
- The bot ignores its own reactions.
- If `DISCORD_CURATOR_ROLE_ID` is set, only members with that role may vote.

### Final score

Default:

1. Average grade.
2. Tie-break by number of votes.
3. Tie-break by AI importance score.

The top 5 become `picked`; the rest become `not_picked`.

## Post generation

The post body is generated **after** voting, when the final five items are known.

Suggested structure:

- AI writes a short weekly intro/overview.
- Each selected item gets a short blurb using its stored summary.
- `posts.body` stores the intro.
- `post_items` stores each item's blurb, title, summary, and URL.

The bot only renders the persisted content into Discord. If posting fails, the
same post can be retried without another AI call.

### Discord format

- One final message containing five embeds.
- Keep within Discord limits: 10 embeds and 6,000 combined characters.
- If content exceeds the limit, trim summaries, not the number of items.
- Suppress mentions with `allowed_mentions: { "parse": [] }`.

## Weekly lifecycle

Recommended default:

1. Weekly cron prepares the candidates.
2. Curators vote during the week.
3. A curator runs `/curation finalize` when voting is complete.
4. The bot publishes the final post.

Alternative: the next weekly cron auto-finalizes the previous round before
preparing a new one. This is fully automatic but delays each final post by a week.

## Scheduling

External cron should call the preparation endpoint. Example:

```cron
0 9 * * 1 curl -fsS -X POST \
  -H "Authorization: Bearer $CRON_TOKEN" \
  https://api.example.com/api/v1/curation/rounds/prepare
```

This runs every Monday at 09:00 in the server timezone; set the server timezone
to `Europe/Bucharest` or adjust the cron expression.

The bot can poll `GET /api/v1/curation/rounds/pending` every 30-60 seconds. If the
bot is down when a round is prepared, it can resume posting candidates when it
comes back.

## API endpoints

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/v1/curation/rounds/prepare` | Run AI dedupe/ranking and create candidates |
| `GET` | `/api/v1/curation/rounds/pending` | Rounds waiting for bot posting |
| `GET` | `/api/v1/curation/rounds/current` | Active round |
| `GET` | `/api/v1/curation/rounds/{id}` | Round, candidates, votes |
| `PATCH` | `/api/v1/curation/candidates/{id}/message` | Save candidate Discord message ID |
| `PUT` | `/api/v1/curation/candidates/{id}/vote` | Upsert a user's grade |
| `DELETE` | `/api/v1/curation/candidates/{id}/vote/{user_id}` | Remove a vote |
| `POST` | `/api/v1/curation/rounds/{id}/finalize` | Compute top 5 and generate post |
| `GET` | `/api/v1/posts/{id}` | Fetch the ready post for Discord |
| `POST` | `/api/v1/posts/{id}/published` | Save Discord message ID and finalize statuses |
| `GET` | `/api/v1/posts` | Post history |
| `GET` | `/api/v1/news` | List saved news with status filters |

All routes require bearer-token auth. Consider a separate `CRON_TOKEN` and
`BOT_TOKEN` so credentials can be rotated independently.

## Atomicity and retries

1. Build and validate the complete post body before creating the `posts` row.
2. Store the generated post with status `ready`.
3. Bot posts it as one Discord message.
4. Only after Discord confirms, call `/published`.
5. In one DB transaction, mark the post published, news statuses final, and the
   round published.

If AI generation fails, no post is created and the round stays `finalizing` or
`failed`.

If Discord fails, the post stays `ready` and can be retried with the same body.

If the bot posts successfully but the DB call fails, a retry may duplicate the
message. Use a bot-token message nonce or an idempotency key based on the post ID
to reduce this risk.

## Testing

- Exact and AI dedupe grouping.
- Ranking schema validation and index handling.
- Top-10 selection and duplicate statuses.
- Vote upsert, grade changes, reaction removal.
- Top-5 selection with average, vote-count, and AI-score tie-breaks.
- Post body generation and Discord length limits.
- `/finalize` and `/published` state transitions.
- Retry behavior when AI or Discord fails.
- One active round at a time.
- Bot reaction handlers ignoring bots and unauthorized users.
- API auth for cron and bot routes.

## Acceptance criteria

- News items are stored as they arrive with `curation_status = new`.
- Weekly preparation marks duplicates `deduped` and creates 10 candidates.
- The bot posts candidates and records reaction grades.
- Finalization selects top 5 and persists a post with five `post_items`.
- The final post is published once and marked `published`.
- Selected items become `picked`; other eligible items become `not_picked`;
  duplicates become `deduped`.
- AI processing never runs in the bot container.
- A failed Discord post leaves the generated post `ready` for retry.
- Existing legacy `scraper/` scripts remain untouched.

## Defaults

- Grading: 1-5 reactions per candidate.
- Score: average, then vote count, then AI importance.
- Non-top-10 items: marked `not_picked` immediately.
- Eligible backlog: all `new` news items, including existing stored items.
- Final output: one Discord message with five embeds.
- Voters: members with a curator role.
- Weekly preparation: external cron; finalization manual via `/curation finalize`.

## Open decisions

1. Should the first round include all existing stored news, or only news arriving
   after the feature is enabled?
2. Should finalization be manual each week, or should the next weekly cron
   auto-finalize the previous round?
3. Should news items outside the top 10 remain `new` for a later round instead of
   being marked `not_picked`?
4. Should the post body be structured (AI intro + item blurbs) or fully AI-written
   prose with links?
