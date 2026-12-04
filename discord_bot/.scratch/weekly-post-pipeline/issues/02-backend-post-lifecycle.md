# Backend: Post lifecycle and intake boundaries

Type: grilling
Status: resolved. Contract update: 2026-12-04 (see the end of this file).
Blocked by: none
Area: backend

## Question

Define the Post state machine and the boundary between posts.

Decide:

- Exact statuses. Proposed: `collecting` → `review` → `selected` → `ready` → `published`, plus `cancelled`. Is `ready` separate from `selected`, or is body generation a field on `selected`?
- Is there exactly one `collecting` Post at a time? How is that enforced?
- When is the next Post created?
  - Proposed recommendation: when the current Post leaves `collecting` (at shortlist time), so late-arriving newsletters have a home.
  - Alternative: only after the final Discord post is published, which is closer to the literal phrase "created when the previous post is decided to be posted."
- What is the weekly window and timezone? Proposed: Monday 00:00 through Sunday 23:59 `Europe/Bucharest`, with shortlist on Sunday evening or Monday morning.
- What happens to news items that arrive while the current Post is in `review`, `selected`, or `ready`? Proposed: they attach to the next `collecting` Post.
- Can a Post be cancelled, reopened, or retried? What happens to its items?
- Confirm the prior round-and-vote model is dropped. Proposed: no curation rounds and no 1-5 reaction voting; the Post is the single unit of curation.

## Progress

Settled so far:

- Status machine: `collecting -> review -> selected -> ready -> published`, with `cancelled` as a terminal side state.
- Next Post: create it when the current Post leaves `collecting` at shortlist time.
- Week and intake: Monday 00:00 through Sunday 23:59 `Europe/Bucharest`; attach items by `news_items.created_at` to the current collecting Post.
- Empty and short weeks: send a notice when zero items exist; send the review when one to nine items exist.
- Short-week selection: always allow picking up to five items, even when fewer than five candidates exist.
- Cancel and reopen: terminal cancel. No reopen. Body regeneration and publish retries still work.
- Voting session: votes live on the Post for now; a separate round entity is deferred.

Still open:

- Voting model for ranking the shortlist and choosing the final five.

## Answer

The weekly Post is the unit of curation. The old round-and-vote model is dropped for v1.

### Lifecycle

`collecting -> review -> selected -> ready -> published`, with `cancelled` as a terminal side state.

- `collecting` accepts news items.
- `review` means the shortlist exists. The review message may still be pending, and ballots open when `POST /review-message` sets the deadline.
- `selected` means the final selection is known. It can contain one to five items.
- `ready` means the body is generated and the Post can be published.
- `published` is final.
- `cancelled` is final. A cancelled Post is not reopened.

Create the next Post when the current Post leaves `collecting` at shortlist time. This keeps a collecting Post available for newsletters that arrive during review, selection, body generation, and publishing. Enforce one `collecting` Post with a database constraint, not only application code.

### Week and intake

- Week window: Monday 00:00 through Sunday 23:59 `Europe/Bucharest`. The timezone, week start day, and maximum picks are env-backed settings (`WEEK_TIMEZONE`, `WEEK_START_DAY`, `BALLOT_MAX_PICKS`).
- Attach a news item to the Post that is collecting when `news_items.created_at` is written.
- A delayed email can slip into the next week. That is accepted to keep the shortlist stable.
- Zero items: mark the Post cancelled with `cancel_reason=no_items`, send a no-news notice, do not open a ballot, and create the next collecting Post.
- One to nine items: send the review and run the normal ballot.
- Ten or more items: AI shortlists to 10 before the ballot.
- Exact shortlist trigger time belongs to Bot: Scheduling and operations.

### Ballot

- Curators pick up to five items from the shortlist. This is approval voting with a five-item cap, not a strict five-of-ten ballot.
- One ballot per curator, keyed by `(post_id, user_id)`.
- The latest submission wins until the deadline.
- Count how many ballots include each item. The top up to five items by inclusion count win. Do not fill empty slots.
- Tie-break by AI shortlist rank, then by earliest `news_items.created_at`.
- No separate curation round entity for v1. Votes live on the Post.
- A short week uses the same ballot with a lower cap. If only four items exist, a curator can pick one to four.

### Cancel and retry

- Terminal cancel. Cancel from any non-terminal state before publish.
- No reopen. Start a new Post instead.
- Body regeneration is allowed in `selected` or `ready`.
- Publish retries are allowed from `ready`.
- News items stay attached to the cancelled Post unless the schema ticket decides otherwise.

### Consequences

- The old `curation_rounds` and 1-5 reaction grading model are not part of v1.
- The selection API must accept up to five item IDs, not exactly five.
- The bot review message uses a persistent string select with `min_values = 1` and `max_values = min(5, candidate_count)`.
- Quorum, deadline, and tie-break ownership are detailed in Backend: Selection API and state transitions and Bot: Candidate review UX.

## Contract update (2026-12-04)

The API contract records these details.

- `review` means the shortlist exists. The review message may still be pending. `shortlist_message_id=null` means the bot must post the review.
- The ballot deadline starts at `POST /review-message`, not at shortlist time.
- A zero-item shortlist marks the Post `cancelled` with `cancel_reason=no_items` and creates the next collecting Post.
- Cancel is allowed in `collecting`, `review`, `selected`, and `ready`. `published` remains terminal.
- Cancelling the collecting Post creates a replacement collecting Post for the current week.
- The next collecting Post covers the week after the shortlisted Post, or the current week if that week has already started.
- Link: [weekly-post-api.md](../../../docs/weekly-post-api.md).
