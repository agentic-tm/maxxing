# Weekly Post bot plan

Owner: bot
Source of truth: [Wayfinder map](../.scratch/weekly-post-pipeline/map.md)
Team questions: [open-questions.md](open-questions.md)
Backend plan: [weekly-post-backend-plan.md](weekly-post-backend-plan.md)
Last updated: 2026-12-02

## Mission

Build the Discord bot as a separate Docker service. It reads and writes the backend HTTP API, renders the review and final post, captures curator choices, sends reminders, and publishes. All AI work and database access stay in the backend.

## Current starting point

- No `discord_bot/bot/` project exists.
- The backend has no Post endpoints yet.
- The Discord application and channels do not exist yet.
- The API contract is not written yet.

## Handoff boundary

The bot depends on the backend contract and on Discord setup. It must not read PostgreSQL or call an AI model.

Freeze with the backend owner:

- [ ] Review `docs/weekly-post-api.md`.
- [ ] Confirm every endpoint, payload, error, and auth token.
- [ ] Confirm `BOT_TOKEN` and `ADMIN_TOKEN` handling.
- [ ] Confirm `Idempotency-Key` behavior.
- [ ] Confirm candidate `vote_count`, Post `ballot_count`, close, body, and publish payloads.

The bot can start with a mock API client against fixture data as soon as the contract is signed off.

## Phase D1: Discord setup

Do this early because it unblocks end-to-end testing.

- [ ] Create the Discord application.
- [ ] Create the bot and token.
- [ ] Enable no privileged intents. Do not request members, presences, or message content.
- [ ] Invite the bot with `bot` and `applications.commands`.
- [ ] Create the review channel.
- [ ] Create the publish channel.
- [ ] Create the admin channel.
- [ ] Create the curator role.
- [ ] Create the admin role.
- [ ] Record guild, channel, and role IDs for env files.
- [ ] Give the backend owner the IDs needed for local config. Do not share tokens in chat.

References: [08 runtime](../.scratch/weekly-post-pipeline/issues/08-bot-runtime-and-deployment.md), [07 auth](../.scratch/weekly-post-pipeline/issues/07-backend-triggers-auth-observability.md).

## Phase D2: Scaffold and API client

Create `discord_bot/bot/` as its own Python project.

```text
bot/
  pyproject.toml
  uv.lock
  Dockerfile
  .env.example
  src/
    main.py
    api_client.py
    commands.py
    review_view.py
    preview_view.py
    deadline.py
    config.py
  tests/
```

Tasks:

- [ ] Pin Python 3.12 and `discord.py>=2.7.1,<3`.
- [ ] Add `httpx.AsyncClient` with timeout and retry settings.
- [ ] Add `BOT_TOKEN` for curator actions and `ADMIN_TOKEN` after admin-role checks.
- [ ] Add idempotency keys derived from Discord interaction IDs.
- [ ] Add a mock API client or JSON fixtures matching the contract.
- [ ] Add structured logging.
- [ ] Add a heartbeat file task and Docker healthcheck.
- [ ] Add guild command sync in `setup_hook`.
- [ ] Add tests for config, token selection, retries, and heartbeat.

References: [08 runtime](../.scratch/weekly-post-pipeline/issues/08-bot-runtime-and-deployment.md), [07 auth](../.scratch/weekly-post-pipeline/issues/07-backend-triggers-auth-observability.md).

Done when:

- The bot connects to a test guild.
- Guild commands sync.
- The heartbeat updates.
- The API client can call a mock or seeded backend.

## Phase D3: Review message and live counts

Depends on backend shortlist and ballot endpoints.

- [ ] Fetch the current Post and shortlisted candidates.
- [ ] Post one review message with 10 compact embeds.
- [ ] Show number, title link, 350 character summary, source, date, up to three tags, and aggregate votes.
- [ ] Hide AI rank and reason.
- [ ] Add one persistent select with `min_values = 1` and `max_values = min(BALLOT_MAX_PICKS, candidate_count)`.
- [ ] Add My picks and Withdraw buttons.
- [ ] Save the review message ID through the API.
- [ ] Show an ephemeral confirmation with the current picks and latest-wins note.
- [ ] Check the curator role on every select and button interaction.
- [ ] Edit the review message after ballots change, with debounce and minimum interval.
- [ ] Re-register the view by message ID in `setup_hook`.
- [ ] Refresh counts on startup.
- [ ] Add tests for role denial, exact payloads, live count edits, and restart recovery.

References: [09 review UX](../.scratch/weekly-post-pipeline/issues/09-bot-candidate-review-ux.md), [05 selection API](../.scratch/weekly-post-pipeline/issues/05-backend-selection-and-api.md), [01 Discord constraints](../.scratch/weekly-post-pipeline/issues/01-research-discord-constraints.md).

Done when:

- Curators can vote, change, view, and withdraw.
- Counts update without message spam.
- A bot restart keeps the view usable.
- Clicks during downtime are clearly reported after restart.

## Phase D4: Preview, approve, and publish

Depends on backend body and publish endpoints.

- [ ] Call `POST /posts/{id}/body` after a successful close.
- [ ] Post the preview to the admin channel.
- [ ] Render the custom body plus one embed per item.
- [ ] Add role-gated Approve, Regenerate, and Cancel buttons.
- [ ] Approve publishes to the publish channel.
- [ ] Use `AllowedMentions.none()` and no mentions.
- [ ] Use a normal channel with replies, per current v1.
- [ ] Store message ID and channel ID through `POST /posts/{id}/publish`.
- [ ] Retry publish API failures.
- [ ] Add `/post recover publish <post_id> <message_id>` for the crash window.
- [ ] Report publish errors to the admin channel.
- [ ] Add tests for approve, regenerate, cancel, retry, and recovery.

References: [10 final post](../.scratch/weekly-post-pipeline/issues/10-bot-final-post-and-recovery.md), [06 body](../.scratch/weekly-post-pipeline/issues/06-backend-body-generation.md).

Done when:

- A preview can be approved and published once.
- Regenerate replaces the preview without publishing.
- A crash between Discord send and API call has a clear manual recovery path.
- The final post has one to five item embeds.

## Phase D5: Commands, deadlines, and reminders

Depends on backend ballot and deadline fields.

- [ ] Add `/post status`.
- [ ] Add `/post shortlist`.
- [ ] Add `/post close`.
- [ ] Add `/post extend`.
- [ ] Add `/post cancel`.
- [ ] Add `/post publish`.
- [ ] Add `/post recover publish <post_id> <message_id>`.
- [ ] Add `/post recover body <post_id>`.
- [ ] Check curator or admin role before choosing the token.
- [ ] Add a background deadline task every `BALLOT_DEADLINE_CHECK_SECONDS`.
- [ ] Implement `BALLOT_DEADLINE_QUORUM_ACTION`: `notify` or `close`.
- [ ] Implement `BALLOT_DEADLINE_NO_QUORUM_ACTION`: `extend`, `wait`, or `cancel`.
- [ ] Implement `BALLOT_MAX_EXTENSIONS_ACTION`: `wait` or `cancel`.
- [ ] Send one reminder at `deadline - BALLOT_REMINDER_HOURS`.
- [ ] Ping curators when the review opens and on the reminder.
- [ ] Store `reminder_sent_at` and `deadline_action_at` through the API.
- [ ] On startup, run the deadline policy once if the deadline passed.
- [ ] Test every env combination and restart idempotency.

References: [11 scheduling](../.scratch/weekly-post-pipeline/issues/11-bot-scheduling-and-operations.md), [05 selection API](../.scratch/weekly-post-pipeline/issues/05-backend-selection-and-api.md), [08 runtime](../.scratch/weekly-post-pipeline/issues/08-bot-runtime-and-deployment.md).

Done when:

- All commands work with the right role.
- Deadline actions are configurable without a code change.
- A restart does not repeat a reminder or extension.
- A missed review is posted on startup.

## Phase D6: Container, tests, and end-to-end

- [ ] Add the bot Dockerfile and non-root user.
- [ ] Add `restart: unless-stopped` and the heartbeat healthcheck.
- [ ] Add the bot service to the host production Compose file.
- [ ] Join the backend Docker network and use `http://api:8000`.
- [ ] Run bot unit tests.
- [ ] Run the full flow in a private test guild: seed, shortlist, review, vote, close, body, approve, publish.
- [ ] Test restart during review.
- [ ] Test restart between Discord send and API publish.
- [ ] Test no-quorum behavior.
- [ ] Test one to five item final posts.
- [ ] Verify no mentions and no raw URLs.
- [ ] Deploy after the backend is live.

References: [08 runtime](../.scratch/weekly-post-pipeline/issues/08-bot-runtime-and-deployment.md), [09 review UX](../.scratch/weekly-post-pipeline/issues/09-bot-candidate-review-ux.md), [10 final post](../.scratch/weekly-post-pipeline/issues/10-bot-final-post-and-recovery.md), [11 scheduling](../.scratch/weekly-post-pipeline/issues/11-bot-scheduling-and-operations.md).

Done when:

- The bot runs as a container on the same VPS as the API.
- The private guild flow passes.
- The first manual weekly cycle can run without a scheduler.

## Out of scope

- Database migrations and queries.
- AI ranking, dedupe, body generation, and prompts.
- The external weekly scheduler.
- CI/CD.
- Retention and analytics.
- Changing the final post layout, channel behavior, or mention policy without the team.

## First three actions

1. Create the Discord application, roles, channels, and bot token.
2. Review and sign off on the API contract.
3. Scaffold `discord_bot/bot/` and build the review message against mock candidates.
