# Backend: Body generation contract

Type: grilling
Status: resolved. Contract update: 2026-12-04 (see the end of this file).
Blocked by: 05, 01
Area: backend

## Question

Define what the AI produces for the final weekly post and what the bot is allowed to render.

Decide:

- Inputs: the five selected items, their snapshots, the week label, tone/brand instructions, and any overall week overview.
- Output schema:
  - a title and a short intro;
  - one blurb per selected item;
  - links and tags;
  - or fully AI-written prose.
- What is persisted:
  - structured content (title/intro/items) plus a rendered Discord body;
  - per-item snapshots;
  - model, prompt version, token usage, generation timestamp.
- Ownership: backend builds the complete body, or backend provides structured content and the bot formats it. Proposed: backend persists both; the bot only renders and never rewrites.
- Length target and fallback:
  - one message under 2,000 characters;
  - five embeds under 6,000 combined characters;
  - or a thread.
  - Depends on the Discord research ticket.
- Regeneration: allowed before publish? Is the previous version kept? What is the idempotency key?
- Failure behavior and retries; mock-mode behavior for tests.
- Is there a preview/approval step, or does the bot publish immediately after generation? Proposed: preview in the admin channel with an explicit publish action.

## Answer

V1 generates an AI intro and reuses the stored summary for each selected item. AI-written per-item blurbs are deferred.

### Body shape

- Intro: 2 to 3 casual sentences for the whole week.
- Items: one per selected `post_item`.
- Each item uses `title_snapshot`, `summary_snapshot`, `url_snapshot`, and `tags_snapshot`.
- The item summary is used verbatim. The AI does not rewrite it in v1.
- The final post can contain one to five items.

### Input

The AI receives only the selected `post_item` snapshots:

- title
- summary
- URL
- tags
- source
- item date
- week period

It does not receive the digest overview or the full email text. Those can mention stories that were not selected or add unrelated content.

### AI call

- Output schema: `{ "intro": "..." }`.
- The prompt uses a casual community tone.
- The model comes from `AI_MODEL`.
- The prompt version is a code constant and is stored with the run.
- Reuse the existing OpenAI-compatible client and its JSON fallback modes.

### Fallback

If the AI intro fails after `POST_BODY_MAX_ATTEMPTS`, build a deterministic intro from the selected item titles.

Example: “This week in Timisoara tech: a new AI lab, a seed round, and a robotics win.”

Set `body_mode = fallback` and log the failure. The items still render from their snapshots, and the post still ships.

### Storage

Add to `posts`:

- `body_intro`
- `body` for the rendered text
- `body_mode` (`ai` or `fallback`)
- `body_generated_at`
- `body_run_id`

Existing `body_model`, `body_prompt_tokens`, and `body_completion_tokens` stay.

Add `post_body_runs`:

| Column | Notes |
|---|---|
| `id` | Primary key. |
| `post_id` | FK to `posts`. |
| `mode` | `ai` or `fallback`. |
| `model` | Model name. |
| `prompt_version` | Code constant. |
| `intro` | Generated or fallback intro. |
| `prompt_tokens`, `completion_tokens` | Usage. |
| `error` | Nullable failure summary. |
| `created_at` | Timestamp. |

Add `post_items.blurb` as nullable text. V1 leaves it null and renders `summary_snapshot`. A later AI blurb feature fills it without another migration.

### Rendering

- `posts.body_intro` becomes the message content.
- One embed per selected item.
- Embed title is the snapshot title, linked to the snapshot URL.
- Embed description is `post_items.blurb` when present, otherwise `summary_snapshot`.
- Footer carries source, date, and tags.
- `posts.body` stores the rendered text used for preview and audit.

### Approval and regeneration

- `POST_BODY_REQUIRE_APPROVAL` defaults to `true`.
- When true, the Post moves to `ready` and waits for an explicit publish action.
- When false, the bot can publish immediately after body generation.
- Regeneration is allowed while the Post is `selected` or `ready`.
- Regeneration creates a new `post_body_runs` row and replaces the current body fields.
- After publish, the body is immutable.

### Environment settings

| Env variable | Default | Meaning |
|---|---|---|
| `POST_BODY_REQUIRE_APPROVAL` | `true` | Require an explicit publish action. |
| `POST_BODY_TONE` | `casual` | Intro tone. |
| `POST_BODY_INTRO_MAX_CHARS` | `600` | Intro length cap. |
| `POST_BODY_ITEM_MAX_CHARS` | `700` | Item text cap. |
| `POST_BODY_TOTAL_MAX_CHARS` | `5500` | Rendered body cap. |
| `POST_BODY_AI_TEMPERATURE` | `0.4` | Model temperature. |
| `POST_BODY_MAX_ATTEMPTS` | `3` | Attempts before fallback. |
| `POST_BODY_FALLBACK_ENABLED` | `true` | Allow deterministic intro. |

### Deferred

AI-written per-item blurbs are deferred. V1 uses the stored summary. This is recorded in `docs/open-questions.md`.

### Consequences

- The AI writes only the intro in v1.
- The casual tone applies to the intro until AI blurbs arrive.
- Preview is the default.
- The body can contain one to five items.
- `post_items.blurb` is ready for the later blurb feature.

## Contract update (2026-12-04)

- Body items include `source` and `item_date` snapshots.
- The backend always moves the Post to `ready`. `POST_BODY_REQUIRE_APPROVAL` is a bot setting.
- If fallback is disabled and the AI fails, the endpoint returns `502 body_failed`. If the Post was already `ready`, the previous body remains.
- Link: [weekly-post-api.md](../../../docs/weekly-post-api.md).
