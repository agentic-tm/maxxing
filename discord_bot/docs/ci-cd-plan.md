# CI/CD Plan

Status: not implemented
Last updated: 2026-10-27

CI/CD is intentionally deferred. Deployment is currently manual: build a
commit-tagged image, ship it with `docker save`/`scp`/`docker load`, and
recreate the host service. This document describes the staged path to automate
that without changing the application architecture.

## Current baseline

- GitHub repository: `agentic-tm/maxxing`
- Python app: FastAPI, `uv`, PostgreSQL, Alembic
- Tests: `uv run pytest`; Testcontainers starts `postgres:15-alpine`, so Docker
  is required
- Image: built locally with `GIT_SHA` set to the short commit; `/healthz`
  reports it as `version`
- Production: host-side Compose file, an external PostgreSQL database, and a
  reverse proxy. The application container is single-instance.
- Current image transport: local `docker save` → `scp` → `docker load`. There is
  no registry push and no Makefile.
- Worker: a separate Cloudflare Python Worker forwards `news@agentic.tm` to the
  API.

## Target pipeline

```text
pull request
  → tests + PostgreSQL migration check + image build (no push)
  → required check on main

push to main / manual release
  → same checks
  → build image tagged with the short commit and latest
  → publish image
  → deploy to production with approval
  → wait for /healthz to report the commit
  → optional Worker deploy
```

Start with pull-request CI, then image publication, then deployment. Do not
automate the Worker until the API path is stable.

## Phase 1: Pull-request CI

Create `.github/workflows/ci.yml`.

Trigger:

- `pull_request`
- `push` to `main`

Steps:

1. Check out the repository.
2. Install `uv` and run `uv sync --frozen --all-groups`.
3. Run `uv run pytest`.
4. Run `uv run alembic upgrade head` against an ephemeral PostgreSQL service, or
   rely on the Testcontainers fixture and add a separate migration smoke test.
5. Run `docker compose config`.
6. Build the image with the short commit as `GIT_SHA`; do not push it.

Notes:

- Testcontainers works on GitHub-hosted Linux runners because Docker is
  available. If the test strategy changes, add a `TEST_DATABASE_URL` mode
  instead of starting a container.
- The image build proves the Dockerfile, Alembic files, and dependencies are
  present in the runtime image.
- No deployment secrets are needed for this workflow.

Acceptance:

- Every pull request runs the test suite and image build.
- The CI check is required for merging to `main`.

## Phase 2: Publish an image

Choose an image registry before writing the deploy workflow.

### Recommended: GHCR

Use `ghcr.io/<org>/discord-bot-backend`. GitHub-hosted runners can publish it
without access to the private network. The host needs pull credentials for a
private package.

Advantages:

- No dependency on the private registry's certificate or CA.
- Standard GitHub Actions authentication with `GITHUB_TOKEN` and
  `packages: write`.
- Versioned tags are easy to inspect and roll back.

If the host pulls from GHCR, change the host Compose file from the current
`pull_policy: never` file-transfer setup to a registry pull (`pull_policy:
always`, or the default), and pull the new image during deployment.

### Alternative: private registry

Use the private registry only after its certificate/CA issue is fixed and the
host and CI can reach it. A GitHub-hosted runner may not have network access to
an internal registry; a self-hosted runner inside the network may be required.

### Keep as fallback: file transfer

The current `docker save`/`scp`/`docker load` path can remain a manual
`workflow_dispatch` fallback. It needs an SSH key and a reachable host, but no
registry.

Suggested workflow: `.github/workflows/publish.yml`

- Trigger on push to `main`, tags, or manual dispatch.
- Run the Phase 1 checks.
- Build `:<short-sha>` and `:latest`.
- Push both tags if the registry is configured.
- Record the digest and short SHA in the workflow summary.

Acceptance:

- A merge to `main` produces an image tagged with the commit.
- The image can be pulled on the host, or the file-transfer fallback is tested.

## Phase 3: Production deployment

Create `.github/workflows/deploy.yml`.

Initial shape:

- Trigger after a successful publish, or manual `workflow_dispatch` with an
  image tag.
- Use a GitHub `production` environment with required reviewers.
- Serialize with `concurrency: production` so two deploys cannot overlap.
- Deploy over SSH, or use a self-hosted runner on the Docker host.

Deploy steps:

1. Pull the requested image (`docker compose pull api`) for a registry setup, or
   load the saved archive for the file-transfer fallback.
2. Run Alembic in a one-off container:
   `docker compose run --rm api alembic upgrade head`.
3. Recreate only the API. Use `--pull never` for file-transfer images; omit it
   for registry images:
   `docker compose up -d --no-deps --force-recreate api`.
4. Wait for `https://in.agentic.tm/healthz` to report the short commit.
5. Fail the workflow if the version does not match.
6. On failure, print container logs and leave the previous image available.

Migrations:

- The API also runs migrations at startup, but the workflow should run them
  explicitly before recreating the service.
- Once backups exist, run a `pg_dump` before migrations.
- Treat migrations as forward-only for rollback purposes. Prefer
  expand/contract changes so an older image can still run during a rollback.

Rollback:

- Keep the previous `:<short-sha>` images on the host.
- Add a manual workflow input `image_tag`; retag it as `:latest`, recreate the
  API, and verify `/healthz`.
- Document that an application rollback does not undo a database migration.

Secrets and access:

- `SSH_HOST`, `SSH_USER`, `SSH_KEY` if deploying over SSH.
- A read-only registry token on the host if the image is private.
- `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` only for the Worker
  workflow.
- Keep `DATABASE_URL`, `INGEST_TOKEN`, and AI credentials in the host env file,
  not in GitHub Actions.
- Pin third-party actions to commit SHAs and grant each workflow only the
  permissions it needs.

Acceptance:

- A merge to `main` can deploy with approval.
- The public health endpoint reports the deployed commit.
- A failed health check fails the workflow.
- The previous image can be restored with the rollback workflow.

## Phase 4: Worker, migrations, and operations

Add after the API deploy is reliable:

- Cloudflare Worker deploy via Wrangler, in a separate workflow with restricted
  API token permissions.
- A migration job with a pre-migration PostgreSQL dump once backups exist.
- A scheduled backup workflow or host timer.
- Image vulnerability scanning and dependency updates.
- Log retention and an alert if `/healthz` is unhealthy.
- Staging environment only if the single production host becomes a bottleneck.

## Workflow files (future)

```text
.github/workflows/ci.yml       tests and image build for PRs and main
.github/workflows/publish.yml  build and push commit-tagged images
.github/workflows/deploy.yml   approved production deploy and health check
.github/workflows/worker.yml   Cloudflare Worker deploy (later)
```

## Open decisions

| Decision | Recommendation |
|---|---|
| Image registry | GHCR unless the private registry is repaired and reachable |
| Deploy transport | SSH with a production environment approval; self-hosted runner if SSH is not acceptable |
| Staging | Skip initially; add only when there is a second host or a rollback test requirement |
| Worker automation | Defer until the API and email path are stable |
| Database backups | Add before the first migration that changes existing data |
| Branch protection | Require the CI check and one review on `main` |
| Image signing | Defer; add cosign/SBOM after the deploy path is stable |

## Non-goals for the first iteration

- Kubernetes or autoscaling
- Multiple API replicas
- Automatic database rollback
- Blue/green deployment
- A Makefile or custom deploy wrapper; workflows call the same commands
  directly
