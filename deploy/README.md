# Deploying Hosted Mode

One Document host runs `freeshape serve --hosted` with Postgres and SeaweedFS (S3) beside it, behind Cloudflare
Access. `compose.yml` here defines the stack; `Dockerfile.hosted` in the repo root builds the serve image (no Qt).

Serve binds 127.0.0.1 only and publishes no port (ADR 0020). `cloudflared` and the optional `oauth2-proxy` run in
serve's network namespace (`network_mode: "service:serve"`), so only they can reach it.

## 1. The LXC (Proxmox)

1. Create a Debian 12 container: unprivileged, 4 GB RAM or more, disk for Postgres and the blobs.
2. Under Options > Features, turn on **nesting** (Docker needs it). Add `keyctl` if Docker asks for it.
3. Inside the container, install Docker Engine and the compose plugin from Docker's apt repository.
4. Clone this repo, then `cd deploy`.

## 2. Cloudflare Access

1. In Zero Trust, create a tunnel (Networks > Tunnels). Copy its token into `CLOUDFLARED_TUNNEL_TOKEN` (step 3).
2. Add a public hostname to the tunnel, for example `freeshape.example.com`, with service `http://127.0.0.1:8765`.
   This address is serve's loopback, which `cloudflared` shares.
3. Create a self-hosted Access application for that hostname, with a policy for the people who may sign in.
4. From the application, note the **Application Audience (AUD) tag**. Your team domain is
   `https://<team>.cloudflareaccess.com`.

Another identity provider is not chosen yet. To front serve with oauth2-proxy instead, start the `oauth2-proxy`
profile, set `[identity] mode = "header"` in `hosted.toml`, and point the tunnel at `http://127.0.0.1:4180`.
Header mode trusts `X-Forwarded-Email` from a loopback peer only.

## 3. Configuration

Secrets live in `deploy/.env`, which is not in git. Every variable is listed, with no value, in `.env.example`.

```
cp .env.example .env && chmod 600 .env
```

Fill in every value. Make the passwords and keys long and random, for example `openssl rand -hex 24`. For the
oauth2-proxy variables, leave them empty unless you use that profile.

The hosted config goes in `deploy/hosted.toml`, also not in git. It holds no secrets:

```toml
allow_origins = ["https://freeshape.example.com"]
admins = ["ops@example.com"]
metrics_token_env = "FS_METRICS_TOKEN"

[identity]
mode = "jwt"
jwks_url = "https://<team>.cloudflareaccess.com/cdn-cgi/access/certs"
aud = "<Application Audience tag>"
iss = "https://<team>.cloudflareaccess.com"
```

`serve --hosted` refuses to start without an `[identity]` table, and refuses an unknown key.

## 4. First start

```
docker compose --env-file .env build
docker compose --env-file .env up -d postgres seaweedfs
```

Create the bucket once (the name must match the `--blobs` URL in `compose.yml`):

```
docker run --rm --network freeshape_default \
  -e AWS_ACCESS_KEY_ID="$(sed -n 's/^FS_S3_KEY=//p' .env)" \
  -e AWS_SECRET_ACCESS_KEY="$(sed -n 's/^FS_S3_SECRET=//p' .env)" \
  amazon/aws-cli --endpoint-url http://seaweedfs:8333 s3 mb s3://freeshape
```

Then start the rest, with `--profile oauth2-proxy` if you use it:

```
docker compose --env-file .env up -d
docker compose --env-file .env logs -f serve
```

`serve --hosted` applies the pending database migrations before it listens, so there is no separate migrate step.
A database newer than the image is refused with a message. Check the stack with
`docker compose exec serve python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8765/health').read())"`,
then open the public hostname.

## 5. Import existing Documents

The import command arrives with issue I6.4 and is not in the code yet. As specified there:

```
docker compose run --rm --no-deps --entrypoint python \
  -v /path/to/documents:/import:ro serve -m freeshape hosted import /import/<folder> --owner <email>
```

- `import <folder> --owner <email> [--db --blobs]` imports one Document. `--db` and `--blobs` take the same values
  as `serve` (`PGPASSWORD`, `FS_S3_KEY` and `FS_S3_SECRET` come from the environment).
- `import --registry <documents.json> --owner <email>` imports every registered Document in one run, sources first,
  so links map.
- It prints one line per Document, `imported <name> id=<id> versions=<n> workspaces=<n>`, and exits 1 when any
  failed.

The one-off container needs the same `--db`, `--blobs` and environment as serve; pass them as arguments.

## 6. Nightly backup

Dump Postgres first, then copy the blobs. Blobs are only added, never changed, so a blob copy taken after the dump
holds every blob the dump refers to. Run it from cron on the LXC host as a user in the `docker` group.

```
#!/bin/sh
set -eu
cd /opt/freeshape/deploy
DEST=/var/backups/freeshape
STAMP=$(date +%F)
mkdir -p "$DEST/db" "$DEST/blobs"

# 1. database
docker compose --env-file .env exec -T postgres pg_dump -U freeshape -Fc freeshape > "$DEST/db/$STAMP.dump"

# 2. blobs, after the dump
docker run --rm --network freeshape_default -v "$DEST/blobs:/backup" \
  -e AWS_ACCESS_KEY_ID="$(sed -n 's/^FS_S3_KEY=//p' .env)" \
  -e AWS_SECRET_ACCESS_KEY="$(sed -n 's/^FS_S3_SECRET=//p' .env)" \
  amazon/aws-cli --endpoint-url http://seaweedfs:8333 s3 sync s3://freeshape /backup

# keep 14 days of dumps
find "$DEST/db" -name '*.dump' -mtime +14 -delete
```

Copy `$DEST` off the LXC (another host or object store). To restore: start `postgres` and `seaweedfs`, run
`pg_restore -U freeshape -d freeshape --clean --if-exists` on the dump, sync the blobs back with `aws s3 sync`, then
start `serve`.
