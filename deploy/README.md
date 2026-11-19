# Deploying KT CRM (CloudPanel + Docker + GitHub Actions)

```
Visitor → Cloudflare (HTTPS) → CloudPanel nginx (vhost.conf) → 127.0.0.1:8181 Traefik
        → web ×4 (Daphne)  ─┬─ Postgres 16
          celery-worker     ─┤
          celery-beat       ─┴─ Redis 7
```

Everything on the server lives in **`/opt/ktcrm`**:

| File | Comes from | Purpose |
|---|---|---|
| `docker-compose.infra.yml` | `deploy/server/` | Traefik, Postgres, Redis. Started once; rarely changes |
| `docker-compose.app.yml` | `deploy/server/` | web, worker, beat. Replaced on every release |
| `.env` | `deploy/server/.env.example` | **All secrets** plus the running image tag. `chmod 600`. Never committed |
| `backups/` | created by the deploy | A database dump taken before every release |
| `deploy-history.log` | written by the deploy | Which tag was deployed when |

The full step-by-step guide, with explanations, is the runbook doc. This page is the short version.

---

## 1. One-time server setup (as root)

```bash
# Docker log rotation (merge by hand if /etc/docker/daemon.json already exists)
cp deploy/server/docker-daemon.json /etc/docker/daemon.json && systemctl restart docker

# docker-rollout plugin (zero-downtime updates)
mkdir -p /usr/local/lib/docker/cli-plugins
curl -fsSL https://raw.githubusercontent.com/wowu/docker-rollout/main/docker-rollout \
  -o /usr/local/lib/docker/cli-plugins/docker-rollout
chmod +x /usr/local/lib/docker/cli-plugins/docker-rollout
docker rollout --help      # must print the usage

# Folder, files, secrets
mkdir -p /opt/ktcrm/backups && cd /opt/ktcrm
# copy docker-compose.infra.yml, docker-compose.app.yml and .env.example here, then:
cp .env.example .env && chmod 600 .env
# The app containers run as uid 1000 and write uploads and the beat schedule here:
mkdir -p docker-data/media docker-data/celerybeat_data
chown -R 1000:1000 docker-data/media docker-data/celerybeat_data
openssl rand -hex 32       # run once per secret; paste each value into .env
nano .env                  # fill every empty value; set IMAGE_REPO=ghcr.io/<owner>/<repo> (lowercase)

# Network + infrastructure
docker network create ktcrm-network
docker compose -f docker-compose.infra.yml up -d
docker compose -f docker-compose.infra.yml ps     # all three "healthy"
```

**CloudPanel:** paste `deploy/cloudpanel/vhost.conf` into the site's Vhost editor. Cloudflare SSL mode: **Full (strict)**.

## 2. GitHub setup

1. **Self-hosted runner.** Repo → Settings → Actions → Runners → New self-hosted runner (Linux):
   - Run the shown commands on the server as a normal user in the `docker` group, e.g. `ktcrm`.
   - Owner of `/opt/ktcrm`: `chown -R ktcrm: /opt/ktcrm`.
   - When asked for labels, add **`ktcrm-prod`**.
   - Install as a service: `sudo ./svc.sh install ktcrm && sudo ./svc.sh start`.
2. **Approval gate.** Settings → Environments → New environment **`production`** → Required reviewers → you.
3. **Branch protection on `main`.** Require a pull request, and require the CI checks "Tests" and "Docker image builds" to pass.
4. No secrets are needed in GitHub. The workflow pushes and pulls the image with the built-in `GITHUB_TOKEN`; app secrets stay in the server `.env`.

## 3. First deploy

1. Push to `main`.
2. Actions → Deploy:
   - CI runs, the image is built, and the job waits for approval;
   - approve;
   - the deploy starts everything.
3. Then create your admin user:

```bash
cd /opt/ktcrm
docker compose -f docker-compose.app.yml exec web python manage.py createsuperuser
```

(Don't run `seed_initial_data` on production. It makes demo users whose password is their email, and it refuses unless you add `--allow-production`.)

## 4. Every release after that

Merge a PR into `main`, then approve the deploy. The workflow then does the following:

1. Backs up the database to `backups/db-before-<tag>.dump` and verifies the dump.
2. Runs migrations once, using the new image.
3. **Rolling update** of web:
   - 4 new containers start;
   - once they are healthy, Traefik sends traffic to them;
   - the old ones are marked "draining", allowed 25 s to finish their requests, then stopped.
   - The site never goes down.
4. Restarts the Celery worker (it finishes its current task first, up to 120 s) and beat.
5. Checks health locally, then through Cloudflare.
6. **If any step fails, it puts the previous version back** automatically. Database migrations stay applied, which is why migrations must be backward compatible (see CHANGES.md).

**Manual rollback:** Actions → Deploy → Run workflow → `image_tag` = an older tag. The tags are listed in `deploy-history.log` and in GHCR.

## 5. Useful commands (in /opt/ktcrm)

```bash
docker compose -f docker-compose.app.yml ps                  # what's running, health
docker compose -f docker-compose.app.yml logs -f --tail 100 web
docker compose -f docker-compose.app.yml logs -f celery-worker
grep IMAGE_TAG .env                                         # version running now
tail deploy-history.log

# Manual zero-downtime update without GitHub (e.g. the runner is down):
docker login ghcr.io -u <github-user>        # password = a token with read:packages
sed -i 's/^IMAGE_TAG=.*/IMAGE_TAG=<tag>/' .env
docker compose -f docker-compose.app.yml pull
docker compose -f docker-compose.app.yml run --rm --no-deps -T -l traefik.enable=false web python manage.py migrate --noinput
docker rollout -f docker-compose.app.yml -t 180 --pre-stop-hook "touch /tmp/drain && sleep 25" web
docker compose -f docker-compose.app.yml up -d --no-deps celery-worker celery-beat

# Restore a backup (stops the app; this is downtime)
docker compose -f docker-compose.app.yml stop
docker compose -f docker-compose.infra.yml exec -T postgres pg_restore -U ktcrm -d ktcrm --clean --if-exists --no-owner < backups/<file>.dump
docker compose -f docker-compose.app.yml start
```

## 6. Local development

```bash
docker compose up --build        # uses the root docker-compose.yml: DEBUG on, migrations on start
docker compose exec web python manage.py seed_initial_data    # demo data, local only
```
