# fh3-selfhost-stack

The self-hosted stack I actually run. Cleaned up, sanitized, and broken into category-stacks that share a single Docker network. Real configs, real defaults, no toys.

This is a public mirror of the pieces I run day to day. Things specific to my workflow or under active development stay private.

## Layout

```
stacks/
├── infra/          traefik, cloudflared, portainer, watchtower
├── databases/      postgres, redis
├── n8n/            workflow automation
├── workflow/       temporal + temporal-ui
├── tools/          it-tools, excalidraw, uptime-kuma, code-server, stirling-pdf
├── monitoring/     dozzle
├── knowledge/      affine, paperless-ngx (+ gotenberg, tika)
├── analytics/      umami, shlink
├── kimai/          kimai + its mariadb
└── sites/          rackula, lpm

services/           per-service config + Dockerfiles
scripts/            ops scripts (postgres backup)
```

Every stack joins the `traefik_net` network that `stacks/infra/` creates. Apps connect to shared services by container name (`postgres`, `redis`, etc).

## Routing model

Cloudflare Tunnel terminates TLS at the Cloudflare edge and forwards plain HTTP to Traefik inside the network. Traefik routes by Host header to the right container. No Let's Encrypt to manage, no port 443 exposed on the host.

If you'd rather skip the tunnel and expose Traefik directly to the internet, uncomment the `websecure` entrypoint and `letsencrypt` resolver block in `stacks/infra/docker-compose.yml`.

## Quick start

```bash
cp .env.example .env
# fill in DOMAIN_NAME, POSTGRES_PASSWORD, CODE_SERVER_PASSWORD, etc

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
| `knowledge/` | AFFiNE, Paperless-ngx (+ Gotenberg, Tika) | Notes + OCR'd document archive. AFFiNE needs Postgres + Redis from `databases/`. |
| `analytics/` | Umami, Shlink | First-party site analytics and self-hosted URL shortener. |
| `kimai/` | Kimai, MariaDB | Self-hosted time tracking. MariaDB lives in this stack since Kimai is the only thing that needs it. |
| `sites/` | Rackula, LPM | Rackula: equipment rack visualizer. LPM: my production-management web app for regional theatre operations, currently in development. |

## Cloudflare tunnel

The `cloudflared` container in `infra/` mounts `services/cloudflared/` read-only. Put your `cert.pem`, `<tunnel-id>.json`, and `config.yml` there. See `services/cloudflared/README.md` for the minimal config.

That directory is `.gitignored`. Nothing in it should ever be committed.

## AFFiNE invites without SMTP

AFFiNE's invite flow sends a verification email. If you haven't configured SMTP (the `MAILER_*` env vars), invited users land in `Pending` and stay there. They can sign up, but `registered = false`, `email_verified = NULL`, and the workspace permission row sits at `Pending` instead of `Accepted`. Tagging and full workspace access stay blocked until that flips.

Two options.

**Option 1: configure SMTP.** Fill in the `MAILER_*` vars in `.env` with a real SMTP account (Gmail app password, Postmark, Resend, whatever). Restart the `affine` container. Invite emails go out and the flow works as designed.

**Option 2: approve users manually.** If you're running a single-user or small-team instance and SMTP is more friction than it's worth, you can flip the flags yourself with one SQL statement against the `affine` database. Replace `user@example.com` with the invited email:

```bash
docker compose -f stacks/databases/docker-compose.yml exec postgres \
  psql -U "$POSTGRES_USER" -d affine -c "
UPDATE workspace_user_permissions
  SET status = 'Accepted', updated_at = NOW()
  WHERE user_id = (SELECT id FROM users WHERE email = 'user@example.com');
UPDATE users
  SET registered = true, email_verified = NOW()
  WHERE email = 'user@example.com';
"
```

The invited user may need to hard-refresh the AFFiNE tab afterward.

## Backups

`scripts/backup-postgres.sh` dumps every user database in the running Postgres container to `./backups/`, gzipped and timestamped, then prunes anything older than the retention window (default 14 days).

```cron
0 3 * * *  cd /path/to/fh3-selfhost-stack && ./scripts/backup-postgres.sh 14
```

## Notes

- Each subdomain in the stacks resolves through Traefik. Adding a new service is: add the container, add five labels, restart. No DNS work beyond the wildcard pointing at the tunnel.
- The Postgres init script only runs on a fresh volume. If you add a new service later, create its database manually or recreate the volume.
- LPM mounts `./services/lpm` into a Node container; provide your own checkout there. The repo is not part of this stack.
- This is the public subset of what I run. Some services live in private repos. Open an issue if there's a piece you'd want to see broken out.
