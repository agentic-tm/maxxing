## Usage

This is a Python Worker, so local development goes through `pywrangler` rather
than bare `wrangler`:

```bash
npm install
cp .env.example .env.uv
uv sync
cp .dev.vars.example .dev.vars
npm run dev
```

This starts a local HTTP server and reloads when the Worker changes. See
[Production deployment](#production-deployment) for the real deploy.

### Types and autocomplete

This project also includes a pyproject.toml with some requirements which
set up autocomplete and type hints for this Python Workers project.

To get these installed you'll need `uv`, which you can install by following
https://docs.astral.sh/uv/getting-started/installation/.

Once `uv` is installed, `uv sync` creates `.venv` and installs the Worker SDK.
Point your editor's Python plugin at the `.venv` directory to get autocomplete
and type information.

## Forwarding to the local processing API

The Worker forwards each inbound email's raw MIME content to the Python API with a
bearer token.

1. Copy `.dev.vars.example` to `.dev.vars` and adjust `INGEST_URL` / `INGEST_TOKEN`.
2. Start the API from the `discord_bot/` directory:
   ```bash
   cd ..
   uv run uvicorn app.main:app --reload
   ```
3. Start the Worker:
   ```bash
   npm run dev
   ```
4. Simulate an email:
   ```bash
   curl --request POST \
     'http://localhost:8787/cdn-cgi/local/email?from=newsletter@example.com&to=news@local.test' \
     --data-binary @test-email.eml
   ```

The Worker retries the forward once, then raises so the failure is visible in the
Worker logs. Production configuration lives in `wrangler.jsonc`; see
[Production deployment](#production-deployment).

## Production deployment

The production target is `news@agentic.tm`, forwarding to
`https://in.agentic.tm/api/v1/ingest/emails`.

`wrangler.jsonc` declares:

- `vars.INGEST_URL`
- `secrets.required = ["INGEST_TOKEN"]`
- `addresses = ["news@agentic.tm"]`
- `workers_dev: false`

One-time setup:

1. `npm install`
2. `npx wrangler login` (or export `CLOUDFLARE_API_TOKEN`)
3. `npx wrangler secret put INGEST_TOKEN` — use the same value as the API's
   `.env.production`. If Wrangler offers to create the Worker, accept.
4. Confirm Email Routing is enabled for `agentic.tm`; its MX records already
   point at Cloudflare.
5. `npm run deploy:dry`
6. `npm run deploy`

Deploy reconciles the Email Routing rule from `addresses`. Watch logs and send a
test message to `news@agentic.tm`:

```bash
npm run tail
```
