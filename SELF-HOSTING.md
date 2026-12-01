# Self-hosting OpenTabular

OpenTabular is one Python process with DuckDB inside. A project is a folder of
text files (the model, dashboards, settings) plus data files, so running it on
your own infrastructure means: run the process, keep that folder on durable
storage, and put HTTPS in front.

| Way | Best for | Files |
| --- | --- | --- |
| [Docker Compose](#docker-compose) | One server or VM; HTTPS included | `deploy/compose/` |
| [Linux service](#linux-service-systemd) | A server without containers | `deploy/systemd/` |
| [Kubernetes](#kubernetes) | Teams that already run a cluster | `deploy/kubernetes/` |

**Sizing.** 1 CPU and 1 GB of memory serve a team exploring a few million rows.
DuckDB uses more memory for large files or heavy queries; give it 2 to 4 GB for
tens of millions of rows. A local AI model (Ollama) needs its own 8 GB or more.

**One instance per project.** The project is files on one disk, and changes from
the browser are written there. Run a single instance (or one per project) and
scale it up, not out.

## Docker Compose

On a Linux server with Docker and the Compose plugin, from a checkout of the repository:

```bash
cd deploy/compose
cp .env.example .env
# edit .env: OTAB_DOMAIN (the address people will use) and OTAB_PASSWORD
docker compose up -d --build
```

This starts two containers:

- `opentabular`, the app, with the project in the `project` volume. It survives
  restarts, upgrades and `docker compose down` (but not `down -v`).
- `caddy`, which answers on ports 80 and 443 and gets a certificate for
  `OTAB_DOMAIN` from Let's Encrypt. That needs a public DNS name pointing at the
  server and ports 80 and 443 open. For an internal name, set
  `OTAB_TLS=tls internal` (Caddy issues its own certificates; install its root
  certificate, found in the `caddy-data` volume, on the clients). Behind another
  proxy that already does HTTPS, set `OTAB_DOMAIN=:80`.

Open `https://<OTAB_DOMAIN>/`, sign in as `otab` with `OTAB_PASSWORD`, and add
data on the Data page. Then give people their own accounts (see
[People and access](#people-and-access)).

`OTAB_EXAMPLE=sales` fills an empty project with the example model, to try it out.
To keep the project in a folder on the server instead of a Docker volume, set
`OTAB_PROJECT_DIR=./project` and make the folder writable by user ID 10001
(`sudo chown -R 10001:10001 project`).

Commands run inside the app container:

```bash
docker compose exec opentabular otab user add lan --role "Vietnam Sales" --editor
docker compose exec opentabular otab validate
docker compose logs -f opentabular          # one line per request
```

### Without internet access

When the server cannot reach Docker Hub or PyPI:

1. Images from your own registry: set `PYTHON_IMAGE`, `CADDY_IMAGE` (and
   `OLLAMA_IMAGE`) in `.env` to mirrored images. Any image with Python 3.10 or
   later works as the base; the build adds `git` and `tini` with `apt-get` only if
   they are missing.
2. Python packages: on a machine with internet access, run
   `sh deploy/download-wheels.sh` (add `PY=3.11` or `ARCH=aarch64` to match the
   base image). It puts every package in `deploy/wheels/`; the build installs
   from there and does not contact PyPI.
3. Or build the image elsewhere and move it: `docker save opentabular:local | gzip > otab.tgz`,
   then `docker load < otab.tgz` on the server.

## Linux service (systemd)

On Debian, Ubuntu, RHEL or similar, with Python 3.10 or later and its `venv` module:

```bash
sudo sh deploy/systemd/install.sh
```

The script creates the user `opentabular`, installs the program in
`/opt/opentabular`, keeps the project in `/srv/opentabular` and the settings in
`/etc/opentabular/opentabular.env` (with a generated shared password), and
starts the `opentabular` service. The service may write only to the project
folder. Run the script again to upgrade; the project and settings are kept.

The service listens on 127.0.0.1:7979. Put a proxy in front for HTTPS: Caddy
(`deploy/compose/Caddyfile`, with `reverse_proxy 127.0.0.1:7979`) or nginx
(`deploy/nginx/opentabular.conf`).

```bash
sudo -u opentabular otab user add lan --role "Vietnam Sales" --editor -p /srv/opentabular
journalctl -u opentabular -f
```

## Kubernetes

`deploy/kubernetes/opentabular.yaml` has a persistent volume claim, a one-replica
Deployment (non-root, read-only root filesystem, health probes), a Service and an
Ingress for ingress-nginx with cert-manager.

```bash
docker build -t registry.example.com/opentabular:0.6.0 . && docker push registry.example.com/opentabular:0.6.0
# set that image, and your host name, in opentabular.yaml
kubectl create namespace opentabular
kubectl -n opentabular create secret generic opentabular --from-literal=OTAB_PASSWORD="$(openssl rand -base64 24)"
kubectl -n opentabular apply -f deploy/kubernetes/opentabular.yaml
kubectl -n opentabular exec -it deploy/opentabular -- otab user add lan --role "Vietnam Sales" --editor
```

Version tags pushed to GitHub publish `ghcr.io/<owner>/opentabular` for amd64 and
arm64 (`.github/workflows/image.yml`), if you prefer pulling to building.

## People and access

The shared password (`OTAB_PASSWORD`, user `otab`) is for the first sign-in.
After that, give each person an account and remove the shared password:

```bash
otab user add owner --admin                               # sees every row, may change everything
otab user add lan --role "Vietnam Sales" --editor --email lan@example.com
otab user add minh --role "Vietnam Sales"                 # view and ask only
otab user list
otab user password lan                                    # new password
otab user remove minh
```

Roles come from the model (TMDL `role` objects) and decide which rows a person
sees. `--editor` lets someone add data and change measures and dashboards. A
running server picks up changes on the next request.

Accounts are stored in `users.yml` in the project, readable only by the service,
and listed in `.gitignore`: password hashes never go into the model's history.

Sign-in protections: a person's password is checked with a slow hash once, then
remembered for 10 minutes; ten failed sign-ins from one address within five
minutes block that address for five minutes. Changes sent by a browser from
another site are refused, so a page elsewhere cannot act with someone's session.
If another of your sites embeds or calls OpenTabular, allow it with
`OTAB_ALLOWED_ORIGINS=https://intranet.example.com`.

There is no single sign-on yet. If you need it, put an authenticating proxy
(oauth2-proxy, Authelia, Cloudflare Access) in front as an extra layer; people
then still sign in to OpenTabular for their roles.

## History and backups

With `OTAB_GIT_COMMIT=1` (or `git: {commit: true}` in `opentabular.yml`), every
change made in the browser becomes a git commit in the project folder, with the
person as author: "Add measure [Revenue]", "Add data from sales.csv: Sales",
"Change dashboard sales-overview". The container starts the repository on first
start. Use `git log` to see who changed what, and `git revert` to undo.

To keep a copy elsewhere, add a remote and set `OTAB_GIT_PUSH=1`: each commit is
then pushed. The server pushes with its own credentials, so give it a deploy key.
With Compose, in a `compose.override.yaml` next to `compose.yaml`:

```yaml
services:
  opentabular:
    environment:
      OTAB_GIT_PUSH: "1"
      GIT_SSH_COMMAND: ssh -i /keys/deploy -o StrictHostKeyChecking=accept-new
    volumes:
      - ./deploy-key:/keys/deploy:ro    # readable by user ID 10001
```

then `docker compose exec opentabular git -C /project remote add origin git@github.com:you/bi-model.git`. Large data files can be
left out of git with `.gitignore` (add `data/`); then back the data up separately.

A full backup is a copy of the project folder:

```bash
# Docker Compose
docker compose exec opentabular tar czf - -C /project . > opentabular-$(date +%F).tgz
# systemd
sudo tar czf opentabular-$(date +%F).tgz -C /srv/opentabular .
```

Restore by unpacking into an empty project volume or folder.

## Questions with a local AI model

Questions work without any AI. To read freer phrasing on your own hardware, start
Ollama with the app:

```bash
# in .env
OTAB_AI_BASE_URL=http://ollama:11434/v1
OTAB_AI_MODEL=llama3.1

docker compose --profile ai up -d
docker compose exec ollama ollama pull llama3.1
```

Only names and descriptions of measures and columns, and short lists of values,
are sent to the model; it runs on your server, so nothing leaves it. Any other
OpenAI-compatible endpoint inside your network works the same way.

## Your own databases

To query a PostgreSQL, Snowflake or BigQuery warehouse instead of files, set
`connection:` in `opentabular.yml` (see the Databases section of the README). The
image includes the PostgreSQL driver; for the others build with
`OTAB_EXTRAS=excel,postgres,snowflake,bigquery,mcp`. Pass credentials as
environment variables (`dsn_env`) rather than writing them into the project.

## Upgrades

- Docker Compose: `git pull && docker compose up -d --build`.
- systemd: `git pull && sudo sh deploy/systemd/install.sh`.
- Kubernetes: build and push the new image, update the tag, `kubectl apply`.

The project folder is not touched by an upgrade. Run `otab validate` afterwards
(`docker compose exec opentabular otab validate`) to check the model against the
new version.

## Monitoring

- `GET /healthz` answers `{"ok": true}` without sign-in. The image's health check,
  the Kubernetes probes and `deploy/smoke-test.sh` use it.
- The access log (on by default in the image, `--access-log` elsewhere) writes one
  line per request: time, address, user, method, path, status and duration. It
  never contains passwords.
- `OTAB_URL=https://bi.example.com OTAB_USER=owner OTAB_PASSWORD=... sh deploy/smoke-test.sh`
  checks health, sign-in and a query from outside.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `OTAB_PROJECT` | `.` (`/project` in the image) | Project folder |
| `OTAB_HOST` | `127.0.0.1` (`0.0.0.0` in the image) | Address to listen on |
| `PORT` | `7979` | Port |
| `OTAB_PASSWORD`, `OTAB_USER` | none, `otab` | Shared sign-in |
| `OTAB_ACCESS_LOG` | off (on in the image) | One log line per request |
| `OTAB_TRUST_PROXY` | off | Take the caller's address and host from `X-Forwarded-*` (only behind a proxy) |
| `OTAB_ALLOWED_ORIGINS` | none | Other sites allowed to send changes |
| `OTAB_MAX_UPLOAD_MB` | `200` | Largest file accepted on the Data page |
| `OTAB_GIT_COMMIT`, `OTAB_GIT_PUSH` | off | Commit (and push) every browser change |
| `OTAB_AI_BASE_URL`, `OTAB_AI_MODEL`, `OTAB_AI_KEY` | none | AI model for questions |
| `OTAB_EXAMPLE` | none | Image only: fill an empty project with an example |
