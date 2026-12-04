# Backend: Weekly shortlist and dedupe

Type: grilling
Status: resolved. Contract update: 2026-12-04 (see the end of this file).
Blocked by: 03
Area: backend

## Question

Define how a week's news items become the 10 candidates shown to curators.

Decide:

- Exact deduplication: canonical URL, normalized title, source, or a combination. What happens when the same story appears in several newsletters with different summaries?
- Near-duplicate clustering: use AI, heuristics, or both? Which fields are sent to the model?
- Ranking criteria and output schema: ordered top 10, importance score, short reason, or only an ordering?
- AI failure behavior: fallback ordering (recency/source diversity) vs fail the shortlist.
- Fewer than 10 unique items: shortlist all, or hold the Post until a minimum?
- What happens to every non-shortlisted item? Proposed statuses: `filtered_out` for valid but unselected items, `duplicate` for duplicates.
- Batch limits and input size for large backlogs.
- Is a shortlist immutable once generated? Can it be regenerated, and how is that made idempotent?
- What AI metadata is persisted for audit (model, prompt version, tokens, rank/reason)?
- How does this relate to the digest-level dedupe that already exists within one email?

## Answer

Use exact dedupe plus AI duplicate flags inside the ranking call. Add dedicated AI clustering later only if duplicates still slip through.

### Pipeline

1. Load all `post_items` for the collecting Post with `decision = pending`.
2. Run exact dedupe across the whole week.
   - Normalize the canonical URL: lowercase host, strip fragments, strip tracking parameters such as `utm_*`, `fbclid`, and `gclid`, and remove a trailing slash.
   - Normalize the title: Unicode NFKC, lowercase, strip punctuation, collapse whitespace.
   - Mark exact duplicates `duplicate` and set `duplicate_of_id` to the kept row.
3. Build compact AI input per item: title, summary truncated to `SHORTLIST_SUMMARY_MAX_CHARS`, source, URL, and `created_at`.
4. Split the survivors into batches of `SHORTLIST_BATCH_SIZE` and call the AI once per batch.
5. Validate and merge the batch results, then rank all items by score.
6. Resolve duplicate chains, drop duplicate rows, and take the top `SHORTLIST_CANDIDATE_COUNT`.
7. Mark the top items `shortlisted` with `rank` 1 to N. Write snapshots.
8. Mark the remaining valid items `filtered_out`.
9. Store a `post_shortlist_runs` row with mode, model, prompt version, batch count, item count, tokens, and error.
10. If fewer than `SHORTLIST_CANDIDATE_COUNT` items exist, shortlist all of them.

### AI output

Each batch returns:

```json
{
  "items": [
    { "index": 1, "score": 87, "reason": "Major local AI lab launch", "duplicate_of": null },
    { "index": 2, "score": 42, "reason": "Minor meetup update", "duplicate_of": null },
    { "index": 3, "score": 35, "reason": "Same robotics story as item 1", "duplicate_of": 1 }
  ]
}
```

Rules:

- `score` is 0 to 100.
- `reason` is at most 200 characters.
- `duplicate_of` is a batch-local index or null.
- Reject the batch if an index is out of range, a score is out of range, or an item points at itself.
- Resolve chains so every duplicate points at the kept representative. Reject cycles.
- AI duplicate flags only work within a batch. Exact dedupe remains the only cross-batch duplicate check in v1. A future clustering pass can close that gap.

### Ranking prompt

Use these criteria, in order:

1. Relevance to Timișoara and the local tech community.
2. Recency within the week.
3. Significance and concreteness of the news.
4. Source diversity as a tie-break.
5. Exclude ads, navigation, boilerplate, and non-news content.

The prompt receives the week window, the current date, and the candidate list. Use a low temperature. Reuse the existing OpenAI-compatible client and its JSON fallback modes.

### Fallback

If any batch fails after `SHORTLIST_MAX_ATTEMPTS`, fall back for the whole shortlist, not just the failed batch. Mixed AI and fallback scores are not comparable.

Fallback order:

1. Newest `created_at`.
2. Round-robin across sources for diversity.
3. Stable title order.

Set `mode = fallback` on the run and log the failure. The weekly post still ships.

### Regeneration

- Allowed while `posts.shortlist_message_id IS NULL` and the Post is in `review`.
- Regeneration resets previous `post_items` decisions to `pending`, clears rank, snapshots, and duplicate links, then runs the pipeline again.
- Once the review message ID is stored, the shortlist is immutable.
- Regeneration creates a new `post_shortlist_runs` row. The latest successful run is referenced by `posts.shortlist_run_id`.
- A cancelled Post cannot be regenerated.

### Schema additions

Add to `posts`:

- `shortlist_run_id` nullable FK to the latest successful run.
- `shortlist_model`, `shortlist_mode` (`ai` or `fallback`), `shortlist_prompt_tokens`, `shortlist_completion_tokens`.

Add `post_shortlist_runs`:

| Column | Notes |
|---|---|
| `id` | Primary key. |
| `post_id` | FK to `posts`. |
| `mode` | `ai` or `fallback`. |
| `model` | Model name. |
| `prompt_version` | Code constant. |
| `batch_size`, `batch_count`, `item_count` | Run shape. |
| `prompt_tokens`, `completion_tokens` | Usage. |
| `error` | Nullable failure summary. |
| `created_at` | Timestamp. |

### Environment settings

Every tunable comes from `app/config.py` and an env variable with a safe default. No magic values in the shortlist service.

| Env variable | Default | Meaning |
|---|---|---|
| `SHORTLIST_CANDIDATE_COUNT` | `10` | Number of candidates. |
| `SHORTLIST_BATCH_SIZE` | `50` | Items per AI call. |
| `SHORTLIST_SUMMARY_MAX_CHARS` | `500` | Summary truncation for the prompt. |
| `SHORTLIST_AI_TEMPERATURE` | `0.2` | Model temperature. |
| `SHORTLIST_MAX_ATTEMPTS` | `3` | Attempts per batch before fallback. |
| `SHORTLIST_FALLBACK_ENABLED` | `true` | Allow deterministic fallback. |
| `SHORTLIST_MAX_REASON_CHARS` | `200` | Reason length cap. |
| `BALLOT_MAX_PICKS` | `5` | Maximum picks per curator. |
| `WEEK_TIMEZONE` | `Europe/Bucharest` | Week boundary timezone. |
| `WEEK_START_DAY` | `0` | Monday, using Python weekday numbering. |

The prompt version is a code constant because it is an identifier, not a tunable.

### Consequences

- Exact dedupe is global. AI duplicate flags are batch-local.
- The shortlist can be regenerated until the review message exists.
- The AI fallback keeps the weekly cadence alive.
- All thresholds and limits are env-backed.
- `post_items.rank` and `decision_reason` hold the per-item result.
- `post_shortlist_runs` holds the run-level audit.

## Contract update (2026-12-04)

The API contract adds these shortlist details.

- A zero-item shortlist cancels the Post with `cancel_reason=no_items` and creates the next collecting Post. It writes no run row.
- Snapshots include `source` and `item_date`.
- If fallback is disabled and every AI batch fails, the endpoint returns `502 shortlist_failed` and leaves the Post and any previous shortlist unchanged.
- Link: [weekly-post-api.md](../../../docs/weekly-post-api.md).
