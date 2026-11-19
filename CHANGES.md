# Changes in this version

This version fixes the problems found during the review. It also adds a zero-downtime GitHub Actions deployment.
Full test suite: **457 passed, 0 failed** (Postgres 16 + Redis 7). That includes 8 new tests for the fixes below.

> **Before you go live: rotate every secret.** The old code had real tokens written into the source files: the Django secret key, the Smartflo API token, the lead-agent and send-SMS webhook tokens, and the inbound webhook token. Anyone who ever had the old repo has them. Generate new values, ask Tata/Smartflo and kwik.trade for new tokens, and put them **only** in `/opt/ktcrm/.env` on the server.
> Because those secrets are still in the old git history, start this as a **fresh repository** (or rewrite the history) instead of pushing on top of the old one.

---

## 1. Security

| # | Problem | Fix | File(s) |
|---|---|---|---|
| S1 | Secrets (secret key, Smartflo token, webhook tokens) were hard-coded in the source | All read from environment variables; empty by default | `config/settings.py`, `config/settings_ktcrm.py`, `config/settings_zdcrm.py`, `deploy/server/.env.example` |
| S2 | `DEBUG` defaulted to on | Defaults to **off**. Production refuses to start without `DJANGO_SECRET_KEY` (local dev uses `DJANGO_DEBUG=1`) | `config/settings.py` |
| S3 | Behind Cloudflare/nginx, Django did not know requests were HTTPS | `SECURE_PROXY_SSL_HEADER`, secure session and CSRF cookies when not in debug | `config/settings.py` |
| S4 | Inbound webhooks accepted a well-known default token | No default: with `WEBHOOK_TOKEN` empty, **every** webhook is rejected. Optional per-source tokens `WEBHOOK_TOKEN_<SOURCE>` | `config/settings.py` |
| S5 | Audio proxy allowed any URL that merely *contained* the Tata host name (e.g. `cloudphone.tatateleservices.com.evil.com`) | Exact host-name match against a list | `apps/leads/views.py`, `config/settings.py` |
| S6 | `seed_initial_data` creates demo users whose password is their email, and could be run on production | Refuses unless `DEBUG` is on or you pass `--allow-production` | `apps/main/management/commands/seed_initial_data.py` |
| S7 | Container ran as root | Runs as user `app` (uid 1000) | `Dockerfile` |
| S8 | Traefik port reachable from the internet | Bound to `127.0.0.1` only; only CloudPanel nginx can reach it | `deploy/server/docker-compose.infra.yml` |

## 2. Bugs fixed (these existed before the review; tests were failing)

| # | Bug | Fix |
|---|---|---|
| B1 | **Auditor's first comment on a call caused a server error (500).** A function's `def` line had been deleted, so its body was glued onto the previous function. | Restored `create_call_audit_review_notification(...)` in `apps/notifications/services/notification_service.py` |
| B2 | Dashboard test expected a staff user **without a role** to see all leads | The app is right (it shows nothing to a role-less user; that is safer). The test now uses a superuser and checks that the role-less user sees 0 | `apps/dashboard/tests/test_dashboard_scenarios.py` |

## 3. Webhook reliability

| # | Problem | Fix |
|---|---|---|
| W1 | An FTD / login event that arrives **before** the signup event failed permanently ("Lead not found") and the data was lost | New `LeadNotFoundError`. The Celery task retries after 1, 2, 4, 8 min, then every 10 min (30 tries, about 4½ hours in total). If it still fails, the event is marked FAILED with the reason | `services/base_handler.py`, `handlers/web_handler.py`, `services/processing.py`, `tasks.py` |
| W2 | If Redis/Celery was down when a webhook arrived, the event was saved but never processed | If queuing fails, the event is processed immediately in the request instead | `apps/integrations/views.py` |
| W3 | No way to re-run failed events | Admin → Webhook events → select → **"Reprocess selected events"** (skips ones that already succeeded) | `apps/integrations/admin.py` |

## 4. Lead data behaviour changes ⚠️ (please confirm these match how your team works)

| # | Before | Now | How to revert |
|---|---|---|---|
| L1 | **Every** incoming web update set `is_assignable=True`, re-opening leads a manager had deliberately closed | A routine update leaves `is_assignable` alone. The "account opened" path still re-opens the lead as before | In `apps/leads/services/lead_mutations.py` → `create_or_update_lead`, restore the `lead.is_assignable = True` line (a comment marks the spot) |
| L2 | A lead without a source stayed without one even when a webhook said where it came from | It takes the incoming source | same function |
| L3 | A source "change" from X to the same X was logged every time (history spam) | Only logged when the source really changes | same function |

## 5. Deployment

- **New production files** in `deploy/` (see `deploy/README.md`):
  - `server/docker-compose.infra.yml`: Traefik v3.7, Postgres 16, Redis 7 with append-only persistence, health checks.
  - `server/docker-compose.app.yml`: 4 web replicas, a Celery worker and Celery beat, all on one image tag. Includes a drain-aware health check for zero downtime.
  - `server/.env.example`: the full list of settings and secrets.
  - `server/docker-daemon.json`: log rotation.
  - `cloudpanel/vhost.conf`: the corrected nginx site. It passes the real visitor IP from Cloudflare, supports websockets and allows 25 MB uploads.
- **Removed** the old `docker-compose.prod.infra.yml`, `docker-compose.prod.web.yml` and `.gitea/` (they contained secrets and are replaced by the files above).
- `config/health.py`: `/healthz` now checks the database **and** Redis.
- `docker/entrypoint.sh`: migrations run only when `DJANGO_MIGRATE_ON_START=1` (the dev compose sets it). In production the deploy runs migrations once, before the switch, so 4 replicas don't race each other.
- `Dockerfile`: `collectstatic` at build time, so containers start faster.
- `.gitignore`: server `.env`, backups and logs can't be committed by accident.

### GitHub Actions (`.github/workflows/`)
- `ci.yml`: on every pull request and on every push except to `main`. Runs Django checks, the missing-migrations check, collectstatic, the full test suite and a Docker build.
- `deploy.yml`: on push to `main`:
  1. CI;
  2. build the image and push it to GHCR;
  3. wait for your approval (the `production` environment);
  4. on the server:
     - back up the database;
     - migrate;
     - **rolling update** of web;
     - restart worker and beat;
     - health checks;
     - **automatic rollback** if anything fails.

  To roll back by hand: Actions → Deploy → Run workflow → enter an older image tag.

### Zero-downtime rollout: what was tested
The rollout command and health check were tested in a scaled copy of the production layout: Traefik plus 4 web replicas, with 20 clients sending requests non-stop.

| Scenario | Requests | Failed |
|---|---|---|
| Normal release (all 4 replicas replaced) | 57,297 | **0** |
| Broken release (new containers never healthy) → old version kept serving, rollout exits with error | 28,604 | **0** |
| Rollback (the step the workflow runs after a failure) | 26,637 | **0** |

Not testable here: the real CRM image (Docker Hub is unreachable from the build sandbox) and your real server. **Test on a staging server or a quiet hour first.**

Note: Docker Engine 29+ rejects Traefik older than v3.6. Keep Traefik at v3.7 (as pinned).

### Rule for future code changes
With rolling updates, old and new code run side by side for about a minute, using the **same database**. Migrations must therefore be backward compatible ("expand, then contract"):
- **Add** a column as nullable or with a default, and ship the code that uses it in the same release.
- **Remove or rename** a column in two releases. First stop using it in code; then drop it in the next release.

## 6. Not changed: business decisions for you

These look unintentional, but they change how leads flow, so they were left as they are:

1. **`reset_daily_lead_acceptance` is commented out** in the Celery beat schedule. Daily acceptance counters never reset.
2. **`apply_lifecycle_rules` is not scheduled** at all. Lifecycle rules never run automatically.
3. **Lead "age" for rollover is measured two different ways** in different places (creation time vs. last assignment). They can disagree.
4. **Instant assignment is disabled.** New leads wait for the periodic assignment run.

## 7. Tests added
`apps/integrations/tests/test_hardening_fixes.py` (8 tests):
- an FTD that arrives before signup → retries → succeeds;
- a routine update keeps an unassignable lead unassignable;
- a lead without a source takes the incoming one;
- an empty token rejects everything;
- wrong vs right token;
- the audio proxy rejects look-alike hosts and accepts the exact host;
- the seed command refuses on production.

`apps/leads/tests/customer_login_tests.py` now sets its own test token (there is no default anymore).
