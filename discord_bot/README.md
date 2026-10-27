# Discord Bot Backend

Timișoara tech events and newsletter processing.

The app uses a PostgreSQL database. The schema is managed by Alembic and
migrated automatically when the API or CLI starts.

The app currently provides two pipelines:

```
Inbound email
  → Cloudflare Worker (newsletter-worker)
  → POST /api/v1/ingest/emails (raw MIME + metadata)
  → PostgreSQL queue
  → MIME parsing + link extraction
  → OpenAI-compatible summarization
  → stored digest with validated links

Luma calendars / profiles
  → app/services/events
  → normalize + filter future Timișoara events
  → PostgreSQL events table
  → API / CLI for the future bot
```

The Discord bot is deferred. Digests and events are available through the API and
CLI for the future bot to consume.

## Local quick start

```bash
cp .env.example .env
docker compose up -d postgres
uv sync
uv run alembic upgrade head

# Send a fixture through the full pipeline using the mock AI client.
uv run python -m app.cli ingest newsletter-worker/test-email.eml

# Inspect the result.
uv run python -m app.cli latest
uv run python -m app.cli list
uv run python -m app.cli status 1

# Fetch upcoming Luma events into PostgreSQL.
uv run python -m app.cli events-sync
uv run python -m app.cli events-list
```

The CLI and the API run `alembic upgrade head` on startup, so the explicit
migration command is optional once the database is reachable.

The mock AI mode is deterministic and makes no network calls. It exists so the
pipeline can be tested locally without API credentials.

### Real AI

Set these in `.env`:

```dotenv
AI_MODE=live
AI_BASE_URL=https://api.openai.com/v1
AI_API_KEY=sk-...
AI_MODEL=your-model
```

Any OpenAI-compatible `/chat/completions` endpoint works. The client first asks
for structured JSON output, then falls back to JSON mode, then to plain prompting
for providers that do not support `response_format`.

## API

Run the service after PostgreSQL is reachable (start the Compose database or
point `DATABASE_URL` at another instance); startup runs the migrations:

```bash
uv run uvicorn app.main:app --reload
```

Interactive docs: <http://127.0.0.1:8000/docs>. All `/api/v1` routes require the
bearer token from `INGEST_TOKEN`.

```bash
curl -X POST http://127.0.0.1:8000/api/v1/ingest/emails \
  -H 'Authorization: Bearer dev-ingest-token' \
  -H 'Content-Type: application/json' \
  -d '{
    "emails": [{
      "message_id": "<example@local>",
      "envelope_from": "newsletter@example.com",
      "envelope_to": "news@local.test",
      "subject": "Example newsletter",
      "raw_mime_b64": "..."
    }]
  }'

curl -H 'Authorization: Bearer dev-ingest-token' \
  http://127.0.0.1:8000/api/v1/digests
```

Useful routes:

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/v1/ingest/emails` | Accept one or more raw MIME emails |
| `GET` | `/api/v1/digests` | List recent digests |
| `GET` | `/api/v1/digests/{id}` | Digest overview, items, links |
| `GET` | `/api/v1/emails/{id}` | Processing status and error |
| `POST` | `/api/v1/emails/{id}/reprocess` | Requeue an email and replace its digest |
| `POST` | `/api/v1/events/sync` | Fetch and upsert upcoming Luma events |
| `GET` | `/api/v1/events` | List events; supports `source`, `include_past`, `unposted` |
| `GET` | `/api/v1/events/{id}` | Fetch one event |
| `POST` | `/api/v1/events/{id}/posted` | Mark an event as posted by the bot |
| `GET` | `/api/v1/events/sync/runs` | Recent sync runs |
| `GET` | `/healthz` | Health, build version, and queue counts |

Ingest is idempotent on `Message-ID`; duplicates are reported but not reprocessed.
Each email produces its own digest, even when several are posted in one request.
The Worker sends one email per request because Cloudflare invokes it once per
message.

## Worker local testing

The Worker is not deployed yet. It can be exercised with `wrangler dev`:

```bash
cd newsletter-worker
npm install
cp .env.example .env.uv
uv sync
cp .dev.vars.example .dev.vars
npm run dev
```

Then simulate an inbound email:

```bash
curl --request POST \
  'http://localhost:8787/cdn-cgi/local/email?from=newsletter@example.com&to=news@local.test' \
  --data-binary @test-email.eml
```

The API must be running at `http://127.0.0.1:8000` (the URL in `.dev.vars`). If
workerd cannot reach the host loopback, point `INGEST_URL` at the machine's LAN
address.

## Containerized local run

`compose.yaml` is the development Compose file. It starts PostgreSQL, builds the
API image, publishes the API on `127.0.0.1:8000`, and keeps the development
database in a named volume. The API waits for PostgreSQL and runs migrations on
startup.

```bash
cp .env.example .env
docker compose up --build
```

The API is at `http://127.0.0.1:8000` (`/healthz`). If 8000 is already in use,
set `API_PORT=8001` for the Compose command and use that port instead. The
development database is published on `127.0.0.1:5433`; set `POSTGRES_PORT` if
that port is also busy. `docker compose down` stops it; `docker compose down -v`
also removes the development database.

## Production

The production Compose file is host-specific and is not checked in. It should
reference the image built from this repo, the host's env file, and the host's
reverse proxy network and labels. PostgreSQL is an external service on the
host; do not start a database container inside the app's Compose project.
Set `pull_policy: never` in that Compose file: the image is loaded from a local
archive, not pulled from a registry.

The service is intentionally single-instance: the in-process email processor
assumes one worker. PostgreSQL can accept multiple clients, but do not add
`--workers` or scale the API.

### Build and ship

Build a commit-tagged image on the build machine:

```bash
SHA=$(git rev-parse --short HEAD)
docker build \
  --platform=linux/amd64 \
  --build-arg GIT_SHA="$SHA" \
  -t discord-bot-backend:"$SHA" \
  -t discord-bot-backend:latest .
```

Ship it by file transfer; the production image name is a local tag, not a
registry push:

```bash
TARBALL=/tmp/discord-bot-backend-"$SHA".tar.gz
docker save discord-bot-backend:"$SHA" discord-bot-backend:latest | gzip > "$TARBALL"
scp "$TARBALL" user@host:"$TARBALL"
ssh user@host "gunzip -c '$TARBALL' | docker load && rm -f '$TARBALL'"
```

The host Compose file must use the same image name with the `:latest` tag.
`GIT_SHA` is baked into the image and returned by `/healthz` as `version`, so
the deploy can verify which commit is running.

### Host prerequisites

- Docker Engine with Compose v2
- a production Compose file on the host (not in this repo)
- a TLS-terminating reverse proxy
- the host's shared PostgreSQL instance, with a database and role dedicated to
  this service
- an env file on the host with `DATABASE_URL`, `INGEST_TOKEN`, `AI_*`, and
  `ALLOWED_SENDERS`; `.env.production.example` is a template
- on the build machine: Docker, `uv` for tests, and SSH access to the host

### Database

Create the database and role once on the shared PostgreSQL instance:

```sql
CREATE ROLE discord_bot LOGIN PASSWORD '...';
CREATE DATABASE discord_bot OWNER discord_bot;
```

Then point the host env file at it:

```dotenv
DATABASE_URL=postgresql://discord_bot:...@postgres-host:5432/discord_bot
```

The API runs `alembic upgrade head` at startup. There is no database file or
`/data` volume in the application container.

### Expected endpoints

- public: `https://in.agentic.tm` (`/healthz` includes the build version; API
  under `/api/v1`)
- Worker ingest URL: `https://in.agentic.tm/api/v1/ingest/emails`

FastAPI also exposes `/docs` and `/openapi.json` publicly. Block them at the
proxy if the schema should not be discoverable.

### Boot persistence

The unit is host-specific, so it is not checked in. Install it as
`/etc/systemd/system/docker-compose-discord-bot-backend.service`, point
`WorkingDirectory` at the directory containing the production Compose file, and
enable it:

```ini
[Unit]
Description=Discord Bot Backend (Docker Compose)
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/srv/discord-bot-backend
ExecStart=/usr/bin/docker compose up -d
ExecStop=/usr/bin/docker compose down
TimeoutStartSec=120
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

### Updating

Build and ship a new image as described above, then, from the directory
containing the production Compose file:

```bash
docker compose up -d --no-deps --force-recreate --pull never api
```

Wait for `https://in.agentic.tm/healthz` to report the new `version`. The
previous `:<sha>` image remains on the host.

Migrations run when the API starts. For a controlled upgrade, run them in a
one-off container before recreating the API:

```bash
docker compose run --rm api alembic upgrade head
docker compose up -d --no-deps --force-recreate --pull never api
```

Rollback by retagging an older image:

```bash
ssh user@host "docker tag discord-bot-backend:<previous-sha> discord-bot-backend:latest && cd /srv/discord-bot-backend && docker compose up -d --no-deps --force-recreate --pull never api"
```

Backups are not configured yet. Add a scheduled `pg_dump` for the dedicated
`discord_bot` database before treating the data as disposable. Do not copy a
running PostgreSQL data directory.

## CI/CD

CI/CD is not configured yet. Deploys are manual. The staged plan is in
[docs/ci-cd-plan.md](docs/ci-cd-plan.md).

## Events

The event pipeline fetches the configured Luma calendars and the Banat IT hosted
profile, then keeps future events located in Timișoara.

```bash
uv run python -m app.cli events-sync
uv run python -m app.cli events-sync --dry-run --json
uv run python -m app.cli events-sync --source "Indie TM"

uv run python -m app.cli events-list
uv run python -m app.cli events-list --unposted --json
```

Syncs are idempotent by Luma `api_id`:

- new events are inserted,
- changed events update and get a new `content_hash`,
- unchanged events only refresh `last_seen_at`,
- `first_seen_at` and `posted_at` are preserved.

A failed source produces a `partial` result instead of discarding the other
sources. If every source fails, the sync is marked `failed`.

### Bot hand-off

The future bot is a separate Docker service and should read events through the API:

```text
GET /api/v1/events?unposted=true
        ↓
post to Discord
        ↓
POST /api/v1/events/{id}/posted
```

The posted endpoint is idempotent, so retries do not overwrite the original
`posted_at` or Discord message/channel IDs.

### Scheduling

Scheduling is external; do not run a cron loop inside FastAPI. For example, a
systemd timer every six hours (adjust `WorkingDirectory` to your production
Compose directory and the service name if needed):

```ini
[Service]
Type=oneshot
WorkingDirectory=/srv/discord-bot-backend
ExecStart=/usr/bin/docker compose run --rm api python -m app.cli events-sync
```

```ini
[Timer]
OnCalendar=*-*-* 00/6:00:00
Persistent=true
RandomizedDelaySec=5min
```

Alternatively, cron can call the authenticated endpoint:

```cron
17 */6 * * * curl -fsS -X POST -H "Authorization: Bearer $TOKEN" https://your-api/api/v1/events/sync
```

Use one scheduler, not both.

## Configuration

See `.env.example` for all settings. Important ones:

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql://discord_bot:discord_bot@localhost:5432/discord_bot` | PostgreSQL connection string |
| `APP_VERSION` | `dev` | Build version reported by `/healthz`; set by the image build |
| `INGEST_TOKEN` | `dev-ingest-token` | Bearer token for ingest/read routes |
| `ALLOWED_SENDERS` | `*` | Comma-separated addresses/domains; `*` allows all |
| `AI_MODE` | `mock` | `mock` or `live` |
| `AI_BASE_URL` | OpenAI | OpenAI-compatible base URL |
| `AI_MODEL` | empty | Required for live mode |
| `AI_SESSION_ID` | generated for OpenCode Go | Sent as `x-opencode-session`; keeps routing affinity |
| `AI_USER_AGENT` | `newsletter-processing/0.1` | Sent as `User-Agent`, as OpenCode Go requires |
| `AI_MAX_INPUT_CHARS` | `40000` | Chunk size for long emails |
| `AI_MAX_CHUNKS` | `4` | Maximum chunks per email |
| `MAX_ATTEMPTS` | `5` | Processing retries before leaving an email failed |
| `EVENT_SYNC_TIMEOUT_SECONDS` | `15` | Per-source Luma fetch timeout |
| `EVENT_SYNC_STALE_SECONDS` | `600` | Age after which an interrupted sync is considered stale |

For forwarded newsletters, the allowlist checks the **envelope sender** — usually
the account doing the forwarding, not the newsletter's original `From` header.

Raw MIME is retained indefinitely in PostgreSQL, as requested. There is no
retention cleanup job yet.

## Tests

```bash
uv run pytest
```

The suite starts a disposable PostgreSQL container through Testcontainers, so
Docker must be running. It uses the mock AI client and never makes live network
calls. It covers MIME parsing (including Gmail forwarding), link extraction and
canonicalization, ingest auth/idempotency, batching, reprocessing, allowlisting,
the mock digest pipeline, Luma normalization, event upserts, partial source
failures, sync overlap, and the event API.

## Manual live test

Fill `AI_BASE_URL`, `AI_API_KEY`, and `AI_MODEL` in `.env` (leave `AI_MODE=live`),
then send a real `.eml` file through the pipeline:

```bash
uv run python -m app.cli ingest newsletter-worker/newsletter.eml
uv run python -m app.cli latest
```

The CLI prints the overview and every extracted item with its validated URL. Add
`--json` to `latest` for the raw digest record.

To re-run the same email after changing prompts or configuration:

```bash
uv run python -m app.cli status 1        # find the email id
uv run python -m app.cli reprocess 1     # replaces the existing digest
```

`newsletter-worker/test-email.eml` is a small fixture; `newsletter.eml` is a real
forwarded Substack newsletter useful for checking long-email chunking and link
extraction.

## Project layout

```
app/
  main.py              FastAPI app and lifespan
  config.py            environment settings
  db.py                PostgreSQL queries and Alembic startup
  cli.py               email + event commands
  api/                 ingest, digest, email, and event routes
  ai/                  OpenAI-compatible client, schemas, prompts
  services/            email parser, link extraction, digest, processor, events
migrations/            Alembic migration scripts
alembic.ini            Alembic configuration
newsletter-worker/     Cloudflare Python Worker that forwards raw MIME
scraper/               legacy Luma event scripts (unchanged)
tests/                 pytest suite and Luma fixtures
```
