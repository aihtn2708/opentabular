# Deploying a test instance

This page is about free hosts for trying OpenTabular. To run it for a team on your
own servers, see [SELF-HOSTING.md](SELF-HOSTING.md).

`otab serve` is one Python process with DuckDB inside. It needs a host that runs
a container or a Python process, so serverless edge platforms (Cloudflare Workers
or Pages) cannot run it as is.

Whatever the host, the server refuses to listen on a public address without
sign-in. There are two ways to provide it:

- **A shared password:** set `OTAB_PASSWORD`. Every visitor signs in as `otab`
  with that password and sees all rows. Fine for the bundled example data.
- **Personal accounts:** `otab user add <name> --role <role>`. Each person sees the
  rows their roles allow. See [People and access](SELF-HOSTING.md#people-and-access).

## Option 1: Render free web service (hosted, no cost)

1. Put this repository on GitHub (a private repository works).
2. In Render choose **New > Blueprint** and pick the repository. Render reads
   `render.yaml`, builds the `Dockerfile` and creates the service
   `opentabular-demo` on the free plan.
3. Open the service's **Environment** page and copy the generated value of
   `OTAB_PASSWORD`.
4. Open the service URL (`https://<name>.onrender.com/`) and sign in as `otab`.
   The example app is at `/apps/revenue`.

Free services sleep after 15 minutes without traffic, so the first request
afterwards takes about a minute. The example data is read-only CSV inside the
image, so nothing is lost when the service restarts.

The image starts with an empty project; `render.yaml` sets `OTAB_EXAMPLE=sales`
to fill it with the example on each start.

The free service's disk is reset on every restart and deploy. Files uploaded on the
Data page, measures edited there and dashboards built there are lost then. On this
option, treat the browser as a place to try things: add data and edit the model in
your repository (`otab add-data`, or Option 2 below, where files stay on your computer)
and push, so the next deploy carries them.

## Option 2: Cloudflare Quick Tunnel (from your computer, no cost)

```bash
pip install -e .
OTAB_PASSWORD='choose-a-password' otab serve -p examples/sales
# in a second terminal
cloudflared tunnel --url http://localhost:7979
```

`cloudflared` prints a temporary `trycloudflare.com` URL that works while both
commands run. Everything people add through the browser (data, measures,
dashboards) is written to the project folder on your computer, ready to commit. To admit only named people, add
`--allowed-mail 'you@example.com,colleague@example.com'` to the tunnel command;
visitors then confirm a one-time code sent to their email.

## Option 3: Cloudflare Containers (hosted on Cloudflare, paid plan)

Cloudflare Containers can run the same `Dockerfile`, but they are not included
in the Workers Free plan; they need the Workers Paid plan. This repository does
not include the Worker and Wrangler configuration for it yet.

## Any other container host

```bash
docker build -t opentabular .
docker run -p 10000:10000 -e OTAB_PASSWORD='choose-a-password' opentabular
```

The container listens on `$PORT` (default 10000) and answers `GET /healthz`
without sign-in for health checks.
