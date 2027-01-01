# fh3-selfhost-stack

The self-hosted stack I actually run. Cleaned up, sanitized, and broken into category-stacks that share a single Docker network. Real configs, real defaults, no toys.

This is a public mirror of the pieces I run day to day. Things specific to my workflow or under active development stay private.

## Layout

```
stacks/
├── infra/          traefik, cloudflared, portainer, watchtower
├── databases/      postgres, redis
├── n8n/            workflow automation
├── workflow/       temporal (+ schema setup) + temporal-ui
├── tools/          it-tools, excalidraw, uptime-kuma, code-server, stirling-pdf
├── monitoring/     dozzle
├── knowledge/      affine, paperless-ngx (+ gotenberg, tika)
├── analytics/      umami, shlink
├── kimai/          kimai + its mariadb
└── sites/          rackula, lpm

services/           per-service config + Dockerfiles
scripts/            ops scripts (postgres backup)
tests/              checks for every stack, and the version watch
```

Every stack joins the `traefik_net` network that `stacks/infra/` creates. Apps connect to shared services by container name (`postgres`, `redis`, etc).

## Routing model

Cloudflare Tunnel terminates TLS at the Cloudflare edge and forwards plain HTTP to Traefik inside the network. Traefik routes by Host header to the right container. No Let's Encrypt to manage, no port 443 exposed on the host.

If you'd rather skip the tunnel and expose Traefik directly to the internet, uncomment the `websecure` entrypoint and `letsencrypt` resolver block in `stacks/infra/docker-compose.yml`.

## Quick start

```bash
cp .env.example .env
# fill in DOMAIN_NAME, POSTGRES_PASSWORD, CODE_SERVER_PASSWORD, etc

# Compose reads .env from the folder of the compose file, not from here.
# Link it into every stack once.
for d in stacks/*/; do ln -sf ../../.env "$d.env"; done

# code-server runs as uid 1000 and opens this folder.
mkdir -p workspace

# Infra first. This creates the traefik_net network everything else joins.
docker compose -f stacks/infra/docker-compose.yml up -d

# Then shared backing stores.
docker compose -f stacks/databases/docker-compose.yml up -d

# Then any app stacks you want.
docker compose -f stacks/knowledge/docker-compose.yml up -d
docker compose -f stacks/n8n/docker-compose.yml up -d
docker compose -f stacks/tools/docker-compose.yml up -d
# ...etc
```

## What's in each stack

| Stack | Services | Notes |
|---|---|---|
| `infra/` | Traefik, Cloudflared, Portainer, Watchtower | Reverse proxy, Cloudflare tunnel, Docker GUI, label-driven auto-updates. |
| `databases/` | Postgres 16, Redis 7 | Shared by everything that needs a backing store. `services/postgres/init-dbs.sh` creates per-service databases on first boot. |
| `n8n/` | n8n | Custom Dockerfile adds `git`, `gh`, `rsync`, and `openssh-client` for workflows that need to clone, ship release artifacts, or rsync. |
| `workflow/` | Temporal, Temporal UI | Durable jobs and schedules. Memory-hungry; skip on small VPS instances. |
| `tools/` | IT-Tools, Excalidraw, Uptime Kuma, code-server, Stirling-PDF | Utility apps you set up once and reuse forever. |
| `monitoring/` | Dozzle | Live container logs in the browser. README has a note on multi-host setup. |
| `knowledge/` | AFFiNE (+ its Postgres), Paperless-ngx (+ Gotenberg, Tika) | Notes + OCR'd document archive. Both need Redis from `databases/`; Paperless also uses its Postgres. AFFiNE needs the pgvector extension, so it has its own. |
| `analytics/` | Umami, Shlink | First-party site analytics and self-hosted URL shortener. |
| `kimai/` | Kimai, MariaDB | Self-hosted time tracking. MariaDB lives in this stack since Kimai is the only thing that needs it. |
| `sites/` | Rackula, LPM | Rackula: equipment rack visualizer. LPM: my production-management web app for regional theatre operations, currently in development. |

## Cloudflare tunnel

The `cloudflared` container in `infra/` mounts `services/cloudflared/` read-only. Put your `cert.pem`, `<tunnel-id>.json`, and `config.yml` there. See `services/cloudflared/README.md` for the minimal config.

That directory is `.gitignored`. Nothing in it should ever be committed.

## AFFiNE invites without SMTP

AFFiNE's invite flow sends a verification email. If you haven't configured SMTP (the `MAILER_*` env vars), invited users land in `Pending` and stay there. Tagging and full workspace access stay blocked until the address is verified.

Two options.

**Option 1: configure SMTP.** Fill in the `MAILER_*` vars in `.env` with a real SMTP account (Gmail app password, Postmark, Resend, whatever). Restart the `affine` container. Invite emails go out and the flow works as designed.

**Option 2: create the accounts yourself.** Sign in as the admin, open `https://notes.<your domain>/admin`, and add each person there. No email is sent, so pass them their sign-in details another way.

## Before you expose it

Most of these apps sit behind the tunnel with whatever login they ship with. Dozzle, IT-Tools, Excalidraw, Rackula and the Temporal UI have none here, and Dozzle shows the logs of every container. Stirling-PDF and Umami start with a well-known default login, and in Portainer, Uptime Kuma and AFFiNE the first visitor creates the admin account. Put an access policy (Cloudflare Access, for example) in front of them, and set up those accounts before the hostname goes public.

## Updating

Every image is pinned to an exact version, so what you start is what was checked. To update, change the version in git (or pull this repo's newer one), then run `docker compose -f stacks/<name>/docker-compose.yml up -d` for that stack. n8n is built locally, so it needs `up -d --build`, and its Dockerfile also names the Alpine release inside the n8n image. Watchtower still runs, but with exact versions it only picks up rebuilds of the same version. If you would rather have it follow new releases on its own, change a tag back to a moving one such as `latest`.

Back up first. These need more than a new version number:

- **AFFiNE** migrates its database before it starts, so Watchtower skips it. Update with `docker compose -f stacks/knowledge/docker-compose.yml up -d`, which runs the migration first.
- **Temporal** has to move one minor version at a time (1.24 to 1.25, and so on), schema first. Change all three version numbers in `stacks/workflow/` together, run `up -d`, then go to the next one. If you were on the old `auto-setup:1.24` image and don't need the history, starting with empty `temporal` databases is simpler.
- **Coming from an earlier copy of this repo:** AFFiNE moved to its own database, and its config and storage volumes were mounted where the app never wrote, so export your AFFiNE data before you switch. code-server now keeps its whole home directory in a new volume, `code_server_home`. Uptime Kuma went from 1 to 2, which converts its database on first start. That can take a while, must not be interrupted, and cannot be undone without a backup.

## Checks

`tests/stackcheck.py` starts a stack from a throwaway copy, with its own names, network and volumes, and checks the things this repo relies on. For example, it sends a Word file through Paperless, Tika and Gotenberg, and restores a Postgres backup.

You can run it on a machine that already runs the stack: the test containers tell your Traefik and Watchtower to ignore them, and the test Traefik reads its routes from a file. Traefik's Docker discovery and Watchtower itself are only checked on GitHub. It needs Docker Compose 2.24 or newer, and the containers use memory next to whatever is already running.

```bash
python3 -m unittest discover tests               # fast rules, no containers
python3 tests/selftest.py breaks                 # the version watch still spots a break
python3 tests/stackcheck.py knowledge            # one stack, pinned versions
python3 tests/stackcheck.py knowledge tika=4.3.0 # the same with another version
```

Once a week a workflow looks for new versions. Each one is tried next to the pinned version and gets one issue: an update that passed, or a break. If a download fails, or the pinned version fails too, it says nothing. `tests/deps.json` lists what is watched and which majors are held back, and why. The checks start with empty data, so they don't prove that an upgrade of existing data works.

## Backups

`scripts/backup-postgres.sh` dumps every user database in the shared Postgres, and in AFFiNE's own Postgres if it is running, to `./backups/`, gzipped and timestamped, then prunes anything older than the retention window (default 14 days).

```cron
0 3 * * *  cd /path/to/fh3-selfhost-stack && ./scripts/backup-postgres.sh 14
```

## Notes

- Each subdomain in the stacks resolves through Traefik. Adding a new service is: add the container, add five labels, restart. No DNS work beyond the wildcard pointing at the tunnel.
- The Postgres init script only runs on a fresh volume. If you add a new service later, create its database manually or recreate the volume.
- LPM mounts `./services/lpm` into a Node container; provide your own checkout there. The repo is not part of this stack.
- This is the public subset of what I run. Some services live in private repos. Open an issue if there's a piece you'd want to see broken out.
