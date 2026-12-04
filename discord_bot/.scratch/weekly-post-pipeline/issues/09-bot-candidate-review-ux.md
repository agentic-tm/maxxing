# Bot: Candidate review UX

Type: grilling
Status: resolved. Contract update: 2026-12-04 (see the end of this file).
Blocked by: 01, 05
Area: bot

## Question

Define how curators see the 10 candidates and choose the best five.

Decide:

- Presentation:
  - one message with 10 embeds;
  - 10 separate candidate messages;
  - a thread/forum post with one message per candidate;
  - a single compact numbered list.
  - Consider Discord size limits and mobile usability.
- Selection mechanism:
  - a slash command with a multi-select component (max 5);
  - buttons;
  - a modal with five inputs;
  - reaction emojis on each candidate;
  - multiple rounds of voting.
- Who may choose: curator role, user-ID allowlist, or channel permissions. Proposed: a configured role, with one submission per authorized user.
- Enforcing exactly five:
  - reject incomplete submissions;
  - allow fewer with explicit confirmation;
  - what happens if the human choice conflicts with a concurrent choice.
- Changing or removing choices before confirmation, and whether the final submission needs a confirmation step.
- Information shown per candidate: title, summary, source, rank, tags, link. Should the AI rank/reason be visible?
- Timeout, reminder, and escalation behavior.
- Persistence: candidate message IDs, Discord user ID of the curator, submission timestamp, and selection audit.
- Bot restart behavior: can a pending review be resumed without reposting candidates?

## Answer

### Review message

Use one message in the curator review channel.

- Content: week label, deadline, instructions, and the number of curators who have voted.
- 10 compact embeds, one per candidate.
- One persistent string select with `min_values = 1` and `max_values = min(BALLOT_MAX_PICKS, candidate_count)`.
- Two optional buttons: My picks and Withdraw.
- Do not use reactions, ten separate messages, or a thread as the ballot home.
- Use normal channel replies for discussion. Do not auto-create a thread or use a forum channel.

### Candidate embed

Show:

- number and title, linked to the story URL
- summary truncated to `REVIEW_SUMMARY_MAX_CHARS`
- source and date
- up to `REVIEW_MAX_TAGS` tags
- aggregate vote count in the footer

Hide the AI rank and reason. Curators should judge the story, not the model's ordering.

Keep all ten embeds under `REVIEW_TOTAL_EMBED_CHARS` to stay below Discord's 6,000 combined character limit. Truncate at a word boundary and add an ellipsis.

### Live counts

- `GET /posts/{id}/candidates` returns aggregate `vote_count` per item and `ballot_count` for the Post. It never returns voter identities.
- The bot edits the review message after ballots change.
- Debounce edits with `REVIEW_COUNT_UPDATE_DEBOUNCE_SECONDS`.
- Enforce a minimum interval between edits with `REVIEW_COUNT_UPDATE_MIN_INTERVAL_SECONDS`.
- Use an `asyncio.Lock` per Post so only one edit runs at a time.
- Refresh counts on startup after re-registering the view.

Live counts can bias late voters. That is accepted. The counts are aggregate only.

### Curator flow

- Check the curator role on every select and button interaction.
- A select submission is saved immediately. The bot replies ephemerally with the current picks and a reminder that the latest ballot wins.
- My picks shows the current ballot ephemerally.
- Withdraw deletes the ballot and replies ephemerally.
- The API validates one to `BALLOT_MAX_PICKS` unique `post_item_id` values, all shortlisted and in the same Post.
- Reject submissions after the deadline or after close.

### Fewer than five candidates

- The select uses one to the number of candidates.
- If only four items exist, a curator can pick one to four.
- If there are zero candidates, do not post a review message. Use the zero-item notice.

### Persistence

- Use `View(timeout=None)` and explicit `custom_id` values that include the Post ID.
- Include the Post ID in the review message footer so an admin can recover the Post after a restart.
- On `setup_hook`, fetch the current Post, re-register the view by message ID, and refresh the counts.
- A bot restart does not lose existing ballots. Clicks made while the bot was offline are lost and must be retried.

### Environment settings

| Env variable | Default | Meaning |
|---|---|---|
| `REVIEW_SUMMARY_MAX_CHARS` | `350` | Candidate summary length. |
| `REVIEW_MAX_TAGS` | `3` | Tags shown per candidate. |
| `REVIEW_TOTAL_EMBED_CHARS` | `5500` | Combined embed budget. |
| `REVIEW_COUNT_UPDATE_DEBOUNCE_SECONDS` | `2` | Debounce after a ballot change. |
| `REVIEW_COUNT_UPDATE_MIN_INTERVAL_SECONDS` | `5` | Minimum time between message edits. |

### Consequences

- Curators see live aggregate counts.
- The bot edits the review message after ballots change.
- The review remains one message and one select.
- Discussion stays in normal channel replies.
- No AI rank or reason appears in the review.

## Contract update (2026-12-04)

- Candidate responses include `source` and `item_date`, plus `decision` and `position`.
- Ballot PUT and DELETE responses include updated `ballot_count` and per-candidate counts, so the bot can edit the review message without a refetch.
- A zero-item shortlist cancels the Post with `cancel_reason=no_items`. The bot posts the no-news notice and does not open a review.
- On startup, a review Post with `shortlist_message_id=null` means the bot must post the review. A stored message ID means re-register the view and refresh counts.
- Link: [weekly-post-api.md](../../../docs/weekly-post-api.md).
