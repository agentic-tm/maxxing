# Bot: Runtime and deployment topology

Type: grilling
Status: resolved. Contract update: 2026-12-04 (see the end of this file).
Blocked by: none
Area: bot

## Question

Choose the bot's runtime, framework, and deployment shape.

Decide:

- Framework: `discord.py`, `interactions.py`, or a minimal raw-gateway client. Consider current maintenance status, persistent components, and Python 3.12 compatibility.
- Deployment: separate Docker service on the same host, with its own restart policy, logging, and healthcheck.
- Connection mode: gateway vs HTTP interactions endpoint. Proposed: gateway, because reactions/components need persistent event handling.
- Required gateway intents:
  - guilds;
  - guild messages;
  - reactions;
  - members (privileged);
  - message content (privileged) if needed.
- Configuration and secrets: `DISCORD_TOKEN`, guild/channel/role IDs, `API_BASE_URL`, `API_TOKEN`.
- Data access: bot talks only to the backend HTTP API, never directly to PostgreSQL. Confirm.
- Permissions and invite scope: which channels, which curator role, and least-privilege bot permissions.
- Shutdown behavior: in-flight interactions, pending selections, reconnect.
- Observability: logs, health endpoint, and alerting on disconnect/publish failure.

## Answer

### Runtime

- Python 3.12.
- `discord.py>=2.7.1,<3`.
- Gateway connection, not an HTTP interactions endpoint.
- Guild-scoped slash commands.
- No privileged intents. Use `Intents(guilds=True)`.
- One guild and one bot process. No sharding in v1.

### Deployment

- Separate Docker service on the same VPS as the API.
- The bot joins the backend Docker network and calls `http://api:8000` by default.
- `API_BASE_URL` stays env-backed so local development and a future separate host still work.
- The production Compose file is host-specific and not checked in. Add a `bot` service there.
- The bot never connects to PostgreSQL directly.

### Repo layout

Create `discord_bot/bot/` as its own Python project:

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
    config.py
  tests/
```

Pin dependencies with `uv`. Add a Dockerfile based on Python 3.12 slim, run as a non-root user, and use `restart: unless-stopped`.

### Configuration

| Env variable | Purpose |
|---|---|
| `DISCORD_TOKEN` | Bot token. |
| `DISCORD_GUILD_ID` | Guild for command sync and role checks. |
| `DISCORD_REVIEW_CHANNEL_ID` | Channel for the weekly review message. |
| `DISCORD_PUBLISH_CHANNEL_ID` | Channel for the final post. |
| `DISCORD_ADMIN_CHANNEL_ID` | Preview, alarms, and recovery notices. |
| `DISCORD_CURATOR_ROLE_ID` | Role allowed to vote and close. |
| `DISCORD_ADMIN_ROLE_ID` | Role allowed to cancel, shortlist, and recover. |
| `API_BASE_URL` | Default `http://api:8000`. |
| `BOT_TOKEN` | Backend bot token. |
| `ADMIN_TOKEN` | Backend admin token, used only after the admin-role check. |

Secrets live in the bot container env. Never log tokens or full authorization headers.

### Intents and permissions

- `Intents(guilds=True)`.
- Do not request `GUILD_MEMBERS`, `GUILD_PRESENCES`, or `MESSAGE_CONTENT`.
- `interaction.member` carries roles without the members intent.
- Invite scopes: `bot` and `applications.commands`.
- Minimum channel permissions: View Channels, Send Messages, Embed Links, Read Message History.
- Do not request Manage Messages, Manage Roles, or Administrator.

### Startup and downtime recovery

On `setup_hook`:

1. Sync guild commands.
2. Fetch the current Post from the API.
3. If the Post is in `review`, re-register the persistent review view with its message ID.
4. If the deadline passed while the bot was down, run the deadline policy once. The policy may close, extend, notify, wait, or cancel.
5. If the bot restarted during review, post a short notice that clicks made while it was offline were not recorded and curators should resubmit.

Downtime behavior:

- The review message and components stay visible on Discord.
- A click while the bot is offline fails and is not recorded.
- Existing ballots in PostgreSQL remain valid.
- There is no way to recover a lost click. The curator must submit again.
- The API does not auto-close. The Post stays in `review` until a curator or admin acts.

### Healthcheck

- A background task updates a heartbeat file every `BOT_HEARTBEAT_SECONDS`.
- Docker healthcheck checks that the file is newer than `BOT_HEARTBEAT_MAX_AGE_SECONDS`.
- Defaults: 30 seconds and 90 seconds.
- Combine with `restart: unless-stopped`.

### API client

- Use `httpx.AsyncClient` with timeouts from env.
- Send `BOT_TOKEN` for curator actions and `ADMIN_TOKEN` after the admin-role check.
- Send `Idempotency-Key` derived from the Discord interaction ID.
- Retry network failures and 5xx responses with a small backoff.
- Treat 4xx responses as user-visible errors, not retries.

### Environment settings

| Env variable | Default | Meaning |
|---|---|---|
| `BOT_HEARTBEAT_SECONDS` | `30` | Heartbeat write interval. |
| `BOT_HEARTBEAT_MAX_AGE_SECONDS` | `90` | Stale heartbeat threshold. |
| `BOT_HEARTBEAT_PATH` | `/tmp/bot-heartbeat` | Heartbeat file. |
| `BOT_API_TIMEOUT_SECONDS` | `15` | API request timeout. |
| `BOT_API_MAX_ATTEMPTS` | `3` | Retry attempts. |

### Observability

- Log to stdout with the bot name, event, guild ID, user ID, and Post ID.
- Log command names and outcomes, not token values.
- Add a startup log line with the bot version, guild ID, and API base URL.

### Consequences

- The bot is always on during review.
- A dead bot is detected and restarted.
- Lost clicks are a known limitation, not a silent data loss. Curators are told to retry.
- The bot code, dependencies, and deployment are separate from the API.

## Contract update (2026-12-04)

- `GET /posts/current` returns the review Post first, then the collecting Post. `GET /posts/collecting` returns the next collecting Post.
- A review Post with `shortlist_message_id=null` means the review message was never posted. The bot posts it on startup instead of re-registering a view.
- The deadline policy is env-backed and may close, extend, notify, wait, or cancel. See issue 11 and the bot plan.
- Send `X-Interaction-Id` and `X-Actor-Id` on mutations. `Idempotency-Key` is optional but recommended.
- Link: [weekly-post-api.md](../../../docs/weekly-post-api.md).
