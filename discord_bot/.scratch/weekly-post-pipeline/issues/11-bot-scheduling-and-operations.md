# Bot: Scheduling and operations

Type: grilling
Status: resolved. Contract update: 2026-12-04 (see the end of this file).
Blocked by: 02, 07, 08
Area: bot

## Question

Define the bot's weekly schedule, manual controls, and operational runbook.

Decide:

- Trigger ownership:
  - bot scheduler (`discord.ext.tasks` or APScheduler);
  - host cron/systemd calling the backend;
  - manual commands;
  - or a split where cron prepares and the bot only reacts.
- Week boundary and run time: Monday through Sunday `Europe/Bucharest`; exact shortlist and reminder times; DST behavior.
- Manual commands and permissions:
  - start/open a Post;
  - shortlist now;
  - status;
  - cancel;
  - regenerate body;
  - publish;
  - who can run them.
- Downtime and catch-up:
  - bot offline when shortlist is due;
  - backend prepared a Post but candidates were never posted;
  - missed curator selection;
  - resume without duplicate candidate messages.
- Curator notifications and reminders: channel pings, DM fallback, or none.
- Operational runbook: restart, token rotation, channel/role changes, failed publish, manual recovery.
- Health/status surface and alerts for gateway disconnects and failed weekly jobs.

## Answer

### Schedule

- Week runs Monday through Sunday in `Europe/Bucharest`.
- Planned shortlist run: Monday 09:00 `Europe/Bucharest`.
- Planned scheduler: a host systemd timer calls `POST /posts/{id}/shortlist` with `ADMIN_TOKEN`. It is not built in v1.
- V1 stays manual through slash commands.
- The deadline watchdog and reminders run inside the bot, because they must edit or post Discord messages.

### Deadline policy

The deadline outcome is env-backed.

| Env variable | Values | Default | Meaning |
|---|---|---|---|
| `BALLOT_DEADLINE_QUORUM_ACTION` | `notify`, `close` | `notify` | What to do when enough ballots exist. |
| `BALLOT_DEADLINE_NO_QUORUM_ACTION` | `extend`, `wait`, `cancel` | `extend` | What to do when there are too few ballots. |
| `BALLOT_MAX_EXTENSIONS_ACTION` | `wait`, `cancel` | `wait` | What to do when the extension cap is reached. |
| `BALLOT_DEADLINE_CHECK_SECONDS` | integer | `60` | Deadline check interval. |
| `BALLOT_REMINDER_ENABLED` | boolean | `true` | Send the pre-deadline reminder. |
| `BALLOT_REMINDER_HOURS` | integer | `24` | Hours before the deadline for the reminder. |

`BALLOT_EXTENSION_HOURS` and `BALLOT_MAX_EXTENSIONS` come from the selection API settings. `BALLOT_MAX_EXTENSIONS=0` means unlimited.

Behavior at the deadline:

- Quorum and `notify`: post an admin alert with Close and Extend buttons. Do not auto-close.
- Quorum and `close`: close the Post automatically. Body generation starts.
- No quorum and `extend`: add one extension, edit the review message with the new deadline, and ping curators.
- No quorum and `wait`: post an admin alert. Do not change state. Ballots after the deadline are rejected. An admin must extend or cancel.
- No quorum and `cancel`: cancel the Post and post a notice.
- Extension cap reached and `wait`: alert admins and leave the Post in review.
- Extension cap reached and `cancel`: cancel the Post.

The reminder is sent once per deadline at `deadline - BALLOT_REMINDER_HOURS`. Extending the deadline schedules a new reminder.

Idempotency:

- Store `reminder_sent_at` and `deadline_action_at` through `POST /posts/{id}/bot-state`.
- Write a `post_events` row for every deadline action.
- A bot restart must not repeat a reminder or an extension.

### Manual commands

| Command | Role | Purpose |
|---|---|---|
| `/post status` | curator or admin | Show the active Post, deadline, ballot count, and quorum. |
| `/post shortlist` | admin | Generate the shortlist now. |
| `/post close` | curator or admin | Close ballots and compute the selection. |
| `/post extend` | curator or admin | Add a deadline extension. |
| `/post cancel` | admin | Cancel the Post. |
| `/post publish` | curator or admin | Publish the approved preview. |
| `/post recover publish <post_id> <message_id>` | admin | Attach an existing Discord message after a crash. |
| `/post recover body <post_id>` | admin | Regenerate the body. |

All commands check the curator or admin role before they choose the backend token.

### Startup and catch-up

On startup:

1. Fetch the current Post with `GET /posts/current` (review first) and the next collecting Post with `GET /posts/collecting`.
2. Re-register the review view with its message ID.
3. Refresh live counts.
4. If the deadline passed, run the deadline policy once.
5. If the scheduler prepared a review while the bot was down, post it.
6. If a body is ready but the preview is missing, post the preview. Use the Post ID stored in the review or preview message.
7. If a publish is pending, alert admins. Publish recovery uses the Post ID and message ID.

### Reminders and notifications

- Review opens with a ping to the curator role.
- One reminder pings the curator role before the deadline.
- No DMs in v1.
- Alerts for deadline problems, failed publish, and recovery go to the admin channel.

### Operational runbook

- Bot restart: `docker compose restart bot`. The heartbeat and startup reconciliation handle the rest.
- Token rotation: update the bot and backend env, restart both, and verify the old token is rejected.
- Channel or role change: update the env ID, restart the bot, and re-sync guild commands.
- Missed shortlist: an admin runs `/post shortlist`.
- Failed publish: check the admin channel, then retry `/post publish` or attach the message with `/post recover publish <post_id> <message_id>`.
- Bot down during review: curators resubmit any click made while it was offline.
- Health: Docker heartbeat plus the backend `/healthz` Post counts.

### Consequences

- The team can change deadline behavior without a code deploy.
- Defaults are: notify admins when quorum exists, extend when it does not.
- V1 manual commands still work with any policy.
- The weekly shortlist scheduler remains deferred. The deadline watchdog is separate.
- Only one open decision remains in the map: the final post layout and channel behavior.

## Contract update (2026-12-04)

- Store the deadline markers through `POST /posts/{id}/bot-state`. The route sets each marker once and writes the matching `post_events` row.
- Startup uses `GET /posts/current` (review first) and `GET /posts/collecting` for the next Post.
- Recovery commands take the Post ID: `/post recover publish <post_id> <message_id>` and `/post recover body <post_id>`. The publish route is `/posts/{id}/publish`.
- The deadline policy may close. See issue 08 for the startup behavior.
- Link: [weekly-post-api.md](../../../docs/weekly-post-api.md).
