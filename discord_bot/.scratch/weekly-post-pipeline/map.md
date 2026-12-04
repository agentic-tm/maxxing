# Weekly Post Pipeline

## Destination

A decision-complete implementation spec for the weekly Post pipeline, split into backend and Discord bot workstreams, ready to hand off for implementation.

## Notes

- Local-markdown Wayfinder map under `discord_bot/.scratch/weekly-post-pipeline/`.
- A prior round-and-vote draft was removed from `docs/`. The current direction is simpler: one Post, a one-to-many relation to news items, a 10-item shortlist, a human choice of up to 5, then AI body generation and publication.
- Team-facing current and deferred brief: `discord_bot/docs/open-questions.md`.
- Backend delivery plan: `discord_bot/docs/weekly-post-backend-plan.md`.
- Bot delivery plan: `discord_bot/docs/weekly-post-bot-plan.md`.
- Current API contract: `discord_bot/docs/weekly-post-api.md` (2026-12-04). It supersedes API details in the tickets below where they differ.
- Current stack: FastAPI + PostgreSQL + Alembic, Dockerized backend. The Discord bot does not exist yet.
- All AI work belongs in the backend. The bot handles Discord UX, captures the human selection, and publishes.
- Weekly cadence; timezone `Europe/Bucharest`.
- Configuration policy: every tunable value (batch size, candidate count, thresholds, timeouts, retries, deadlines, character limits, model names) must be an env-backed setting in `app/config.py` with a safe default. Only true invariants stay constants.
- Ticket types: `research`, `prototype`, `grilling`, `task`. `research` is AFK; the rest are HITL unless stated.
- Frontier means open, unblocked, and unclaimed tickets.

## Decisions so far

- [Research: Discord constraints for review and final post](issues/01-research-discord-constraints.md): one review message with 10 embeds and a persistent 5-of-10 select; one final message with 5 embeds; discord.py 2.7.1, no privileged intents, and the bot must stay online during review.
- [Backend: Post lifecycle and intake boundaries](issues/02-backend-post-lifecycle.md): one collecting Post; next created at shortlist; Monday-Sunday `Europe/Bucharest`; terminal cancel; pick-up-to-five ballots on the Post, top five by inclusion.
- [Backend: Post/news-item schema and item decisions](issues/03-backend-schema-and-item-decisions.md): `post_items` join table with one Post per item; six decision states; snapshots at shortlist; reprocess allowed while collecting and blocked at review; no backfill.
- [Backend: Weekly shortlist and dedupe](issues/04-backend-shortlist-and-dedupe.md): exact dedupe plus AI duplicate flags; score, reason, duplicate output; deterministic fallback; regeneration until the review message exists; batched calls with env-backed limits.
- [Backend: Selection API and state transitions](issues/05-backend-selection-and-api.md): one ballot per curator with up to five picks; `post_item_id`; top voted items only, no fill; quorum default 1; extend deadline on no quorum; bot-triggered close now, scheduler later; separate bot and admin tokens.
- [Backend: Body generation contract](issues/06-backend-body-generation.md): AI intro in casual tone plus stored item summaries; selected snapshots only; preview approval env-backed default true; deterministic fallback; regenerate until publish; structured body plus rendered text; AI blurbs deferred.
- [Backend: Triggers, auth, and observability](issues/07-backend-triggers-auth-observability.md): body generation starts after close; curator and admin slash commands use Discord roles; bot holds bot and admin tokens; admin token is a superset; idempotency keys plus natural keys; `post_events` audit and health counts.
- [Bot: Runtime and deployment topology](issues/08-bot-runtime-and-deployment.md): separate Docker service on the same VPS; discord.py 2.7.1 gateway; guild commands; no privileged intents; heartbeat healthcheck; startup re-registers views; clicks during downtime are not recoverable.
- [Bot: Candidate review UX](issues/09-bot-candidate-review-ux.md): one review message with 10 embeds and an up-to-five select; live aggregate counts with debounced edits; hide AI rank; normal channel replies; persistent view re-registered on startup.
- [Bot: Scheduling and operations](issues/11-bot-scheduling-and-operations.md): manual commands in v1; planned host systemd timer Monday 09:00; review ping and 24 hour reminder; env-backed deadline policy with notify or close on quorum and extend, wait, or cancel without quorum; startup reconciliation.
- [Bot: Final post rendering and publish recovery](issues/10-bot-final-post-and-recovery.md): one message with the custom body and one embed per item; normal publish channel; no mentions; preview with Approve, Regenerate, and Cancel; publish by message ID and channel ID with manual crash recovery.

## Contract updates

The API contract closed these gaps on 2026-12-04. It is the source of truth for request and response shapes.

- A zero-item shortlist cancels the Post with `cancel_reason=no_items` and creates the next collecting Post.
- `review` starts at shortlist generation. `POST /review-message` records the message and starts the ballot deadline.
- `GET /posts/current` returns the review Post first. `GET /posts/collecting` returns the next collecting Post.
- `POST /cancel` is allowed in any non-terminal state. Cancelling the collecting Post creates a replacement for the current week.
- `POST /publish` accepts the Discord message ID and channel ID only. Recovery retries the existing body and publish routes.
- `Idempotency-Key` is optional. Domain errors use the `detail` object with a stable code.
- Ballot mutations return updated counts.
- Candidate and body items carry `source` and `item_date` snapshots.
- The bot records `reminder_sent_at` and `deadline_action_at` through `POST /posts/{id}/bot-state`.
- The reprocess guard returns `409 invalid_state` with `reason=post_locked`.

## Not yet specified

- Retention, archival, and analytics for published and rejected posts.
- Whether events ever appear in a weekly post. Working assumption: no; events stay on their own pipeline.

## Out of scope

- Event posting pipeline and event API changes.
- CI/CD and production deployment mechanics; staged in `discord_bot/docs/ci-cd-plan.md`.
- Cloudflare Worker and email-ingestion changes.
- Implementing the feature. This map produces decisions and a spec, not code.
