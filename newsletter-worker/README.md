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

This starts a local HTTP server and reloads when the Worker changes. `npm run
deploy` is available for later; the Worker is not deployed yet.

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
2. Start the API from the repository root:
   ```bash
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
Worker logs. It is not deployed yet.
