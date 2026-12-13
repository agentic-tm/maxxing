# Weekly Post: current and deferred

Status: draft for team review
Last updated: 2026-12-08
Decision log: `discord_bot/.scratch/weekly-post-pipeline/map.md`
Delivery plans: [backend](weekly-post-backend-plan.md), [bot](weekly-post-bot-plan.md)

## What we have now

- FastAPI backend with PostgreSQL, Alembic, Docker config, email ingest, digest generation, events API, and bearer auth.
- Cloudflare Python Worker for inbound email.
- No Post, ballot, or Discord bot code yet.
- Manual deploys. CI/CD is not configured.
- The old `docs/curation-plan.md` was removed. The Wayfinder map is the decision log.

## Decided for v1

- Lifecycle: `collecting -> review -> selected -> ready -> published`, with terminal `cancelled`.
- Next Post is created when the current Post leaves `collecting` at shortlist time.
- Week runs Monday through Sunday in `Europe/Bucharest`. Items attach by `news_items.created_at`.
- `post_items` join table with one Post per item. Six item states. Snapshots at shortlist.
- Shortlist uses exact dedupe plus AI duplicate flags. The AI returns score, reason, and `duplicate_of`. Deterministic fallback on failure.
- One ballot per curator, up to five picks, latest wins. Candidates use `post_item_id`.
- Selected items are the top voted items, up to five. Empty slots are not filled.
- Deadline behavior is env-backed. Quorum action is `notify` or `close`. No-quorum action is `extend`, `wait`, or `cancel`. Defaults are `notify` and `extend`. Extension cap is env-backed; `0` means unlimited.
- Close is a bot command for now.
- Separate `BOT_TOKEN`, `ADMIN_TOKEN`, and `INGEST_TOKEN`.
- Every tunable is an env-backed setting in `app/config.py`.
- The final post can contain one to five items.
- The bot runs as a separate Docker service on the same VPS. It uses discord.py with a gateway connection, guild-scoped commands, no privileged intents, and a heartbeat healthcheck.
- Review UI: one message with 10 embeds, one up-to-five select, live aggregate vote counts, and normal channel replies.
- Final body preview uses Approve, Regenerate, and Cancel buttons in the admin channel. Publish records the Discord message ID.
- Final post: one message with the custom body and one embed per item, in a normal channel, with no mentions. The team can revisit layout, channel, and mentions.
- Review opens with a curator role ping. One reminder goes out 24 hours before the ballot deadline.

## Known operational limitation

If the bot is down during review, clicks on the select menu fail and are lost. Existing ballots stay in PostgreSQL, and the review message stays on Discord. On restart the bot re-registers the persistent view and alerts the admins. Curators must resubmit any click made while the bot was offline.

If the bot sends the final message and crashes before recording the message ID, an admin must attach the existing Post ID and message ID manually. The bot retries the API call automatically in every other failure case.

## Final post and channel for team review

Current v1: preview with Approve, Regenerate, and Cancel buttons; one message with the custom body and one embed per item; normal publish channel with replies; no mentions.

Questions for the team:

1. Final post layout. Current v1 is one message with the custom body and one embed per item. Other options: plain text, a thread with one message per item, or a forum post.
2. Channel behavior. Current v1 is a normal channel with replies. Other options: read-only announcement plus a discussion thread, or a forum post.
3. Mention policy. Current v1 is no mentions. Other options: ping the curator role once, or ping everyone.

## Deferred for later

| Item | Current v1 | Revisit when |
|---|---|---|
| CI/CD | Manual image build and deploy. | Later, as previously agreed. |
| External scheduler | Bot command triggers close. | After the bot is stable. Planned as a host systemd timer at Monday 09:00 `Europe/Bucharest`. |
| AI near-duplicate clustering | Exact dedupe plus AI duplicate flags inside the ranking call. | Duplicates still slip through. |
| Separate voting round entity | Votes live directly on the Post. | Multiple voting rounds become necessary. |
| AI-written per-item blurbs | V1 uses the stored summary for each item. The AI writes only the intro. | Stored summaries feel flat or inconsistent. |
| Fallback shortlist retry after review | Fallback is final once the review message exists. The shortlist is immutable after `shortlist_message_id` is stored. | Fallback quality is poor and the team wants a slash command to delete the review message and regenerate. |

## Access and operations for team review

V1 decision:

- Curator role can close, extend, and publish.
- Admin role can cancel, shortlist, and recover a stuck Post.
- Both roles act through Discord slash commands, not direct API calls.
- The bot holds `BOT_TOKEN` and `ADMIN_TOKEN`. The admin token is a superset and is used only after an admin-role check.
- The backend checks the token scope. The bot checks the Discord role.

Questions for the team:

1. Who gets the curator role, and who gets the admin role?
2. Who owns the bot host, the Discord application, and token rotation?
3. Do we accept the bot holding both tokens, or should admin recovery move outside Discord later?

## Questions for the team on the deferred items

1. CI/CD: when do we want it, and what pipeline should we use?
2. Scheduler: when do we switch from the bot command to the external scheduler, and who owns it?
3. AI clustering: what duplicate rate or example would justify adding a separate clustering pass?
4. Voting rounds: what scenario would require more than one round per Post?
5. AI blurbs: what quality issue would justify rewriting the stored summaries?
6. Fallback retry: if AI fallback produces a weak shortlist after the review message is posted, should an admin slash command delete the Discord review message, clear `shortlist_message_id` and `review_started_at`, and rerun the shortlist? What happens to ballots already cast, the ballot deadline, and the message history?
