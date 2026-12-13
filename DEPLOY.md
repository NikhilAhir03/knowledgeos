# Deploying KnowledgeOS

This describes one honest, small deployment: a single Linux machine running everything in
Docker, with HTTPS. It suits a demo, a pilot, or a small team. The last section says what to
change before depending on it for more than that.

CI starts this exact stack on every push, with HTTPS, and runs the whole browser journey
against it. What CI cannot cover is a real domain: there the certificate comes from Let's
Encrypt instead of being self-issued for `localhost`. Treat the first deployment to a public
name as a test.

## What you need

- A machine with Docker and the Compose plugin, 2 CPUs and 4 GB of memory or more.
- A domain name with an A record pointing at the machine, and ports 80 and 443 open.
- An API key for an OpenAI-compatible model provider, for real answers.

## Steps

1. Copy the repository to the machine.
2. Create `.env` from `.env.example` and set at least:

   ```bash
   JWT_SECRET=<python3 -c "import secrets; print(secrets.token_urlsafe(48))">
   POSTGRES_PASSWORD=<a long random string; letters and digits only, it goes in a URL>
   SITE_ADDRESS=knowledge.example.com
   CONNECTOR_ENCRYPTION_KEY=<python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())">

   EMBEDDING_PROVIDER=openai
   EMBEDDING_MODEL=<a model that returns 1536-dimensional vectors>
   EMBEDDING_API_KEY=<key>
   LLM_PROVIDER=openai
   LLM_MODEL=<model>
   LLM_API_KEY=<key>
   ```

3. Start it:

   ```bash
   docker compose -f docker-compose.prod.yml up -d --build
   ```

   The `migrate` container applies database migrations and exits; the API and worker start
   after it succeeds. Caddy obtains a certificate on the first request, which takes a few
   seconds.

4. Open `https://<your domain>` and create your organization. To load sample documents
   instead: `docker compose -f docker-compose.prod.yml exec api python -m app.demo`.

## Operating it

| Task | Command |
|---|---|
| Logs (JSON lines) | `docker compose -f docker-compose.prod.yml logs -f api worker` |
| Upgrade | `git pull`, then the same `up -d --build` |
| More ingestion capacity | `... up -d --scale worker=3` |
| Quality report | `... exec api python -m evals` |
| Database backup | `... exec db pg_dump -U knowledgeos knowledgeos \| gzip > backup.sql.gz` |

Back up two things: the database, and the `uploads` volume (the original files). Chunks and
embeddings can be rebuilt from those with "reprocess"; the originals cannot be rebuilt from
anything.

Metrics are served at `http://api:8000/metrics` inside the Compose network only. To scrape
them, run Prometheus in the same network, or set `METRICS_TOKEN` and add a route for it.

## What is exposed

Only Caddy publishes ports. The browser talks to the web app; the web app talks to the API
over the internal network. The API, `/metrics`, Postgres and Redis are not reachable from
outside the machine.

## Before relying on it

- **Use a managed Postgres** with pgvector (and point `DATABASE_URL` at it). A database in a
  container on the same disk as everything else is a single point of failure.
- **Move uploads to object storage.** Files are on a local volume; `app/storage.py` defines
  the interface an S3 implementation would fill.
- **Run more than one machine** only after the two points above, since both volumes are local.
- **Put secrets in a secret manager**, not a file on disk.
- **Add alerting.** The metrics exist; nothing watches them yet. Start with the failed-jobs
  gauge, the 5xx rate, and answer latency.
