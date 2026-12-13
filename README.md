# KnowledgeOS

A multi-tenant RAG platform: organizations sign up, upload their documents, and get an
assistant that answers from those documents with citations. Built in eight weekly milestones.

**Status: complete.** All eight milestones are built. It runs fully offline out of the box, and
switches to real models with a few environment variables.

![Signing in, asking three questions and following their citations](docs/demo.gif)

## What works today

- **Accounts and tenants.** Sign up, log in, refresh. One user can belong to several
  organizations with a different role in each. Invites, member removal, role checks.
- **Ingestion.** Upload `.pdf`, `.docx`, `.md` or `.txt`. A background worker parses the file,
  splits it into chunks that keep their page number or heading, embeds them, and stores them in
  pgvector. Re-uploading the same file is a no-op; reprocessing swaps chunks atomically.
- **A crash-safe job queue in Postgres.** Many workers, no double processing, retries with
  backoff, dead-lettering, and recovery when a worker dies mid-job.
- **Hybrid retrieval.** Vector search and full-text search, fused with Reciprocal Rank Fusion,
  with an optional reranker stage.
- **Streaming chat with citations.** Server-sent events: sources first, then the answer token by
  token, then the citations it used. Conversations are saved and private to their user.
- **A web app** (Next.js): sign-in, documents with live ingestion status, streaming chat where
  each citation highlights its source passage, conversation history, members, and a usage page.
  The browser never holds an API token.
- **Connections.** Google Drive folders and Notion workspaces sync into an organization's
  documents: new items are imported, changed ones replaced, deleted ones removed, and
  unchanged ones left alone. On demand or on a schedule.
- **Measured quality.** A 40-question evaluation set runs through the real pipeline and fails
  the build if retrieval gets worse. Follow-up questions are rewritten into standalone queries.
- **Cost control.** Every answer records its model, tokens, latency and cost. Repeated
  questions are answered from a cache that invalidates itself when documents change. Simple
  questions can be routed to a cheaper model.
- **Tenant isolation in the database itself.** On top of the application's own filters,
  Postgres row-level security confines every request to its tenant's rows.
- **Session security.** Refresh tokens rotate on every use, reuse of an old one revokes the
  session, sign-out is enforced server-side, and sign-in, chat and uploads are rate limited.
- **Operations.** Prometheus metrics, JSON logs, health checks, a production Compose file with
  HTTPS, and a deployment guide.
- **Tests.** 211 backend tests against real Postgres, pgvector and Redis; 11 frontend unit
  tests; and a 16-step browser journey. CI runs all of them, and runs the journey a second
  time against the production stack behind HTTPS.

## Quick start

You need Docker and Make.

```bash
make up            # creates .env with a generated JWT secret; starts Postgres, Redis, API, worker, web
make demo          # creates a demo organization with six sample documents; prints the sign-in
make test          # runs the backend tests inside the API container
make eval          # prints the quality report
```

Open **http://localhost:3000** and sign in with the details `make demo` printed, or create
your own organization and add a document. The interactive API docs are at
http://localhost:8000/docs. To deploy it, see [DEPLOY.md](DEPLOY.md).

To work on the web app with hot reload, run `make web-dev` (needs Node 22) while the rest of
the stack is up.

Without Make: copy `.env.example` to `.env`, replace `CHANGE_ME` with a secret of at least
32 characters, then run `docker compose up --build -d`.

### Try the API directly

```bash
B=localhost:8000/api/v1

# 1. Create an account and an organization, and keep the access token
TOKEN=$(curl -s -X POST $B/auth/signup -H 'content-type: application/json' \
  -d '{"email":"you@example.com","password":"a-long-passphrase","full_name":"Your Name","organization_name":"Acme Labs"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# 2. Upload a document, then check that its status reaches "ready"
curl -s -X POST $B/documents -H "Authorization: Bearer $TOKEN" -F "file=@handbook.pdf"
curl -s $B/documents -H "Authorization: Bearer $TOKEN"

# 3. Ask a question and watch the answer stream in (-N turns off curl's buffering)
curl -N -X POST $B/chat -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"question":"How many days of annual leave do we get?"}'
```

### Using real models

With no configuration, embeddings come from a hashing function and answers are stitched from
the best-matching sentences. That is enough to develop and test every part of the system, and
nothing more: it matches words, not meaning. For real answers, point it at any
OpenAI-compatible API (OpenAI, Azure OpenAI, vLLM, Ollama, LiteLLM) in `.env`:

```bash
EMBEDDING_PROVIDER=openai
EMBEDDING_MODEL=...        # must produce 1536-dimensional vectors
EMBEDDING_API_KEY=...
LLM_PROVIDER=openai
LLM_MODEL=...
LLM_API_KEY=...
```

Then restart, and reprocess any documents ingested with the old embedder
(`POST /documents/{id}/reprocess`), because vectors from different models are not comparable.
Optional extras, all in `.env.example`: `LLM_FAST_MODEL` (turns on routing),
`QUERY_REWRITER=llm`, `MODEL_PRICES` (turns token counts into cost), and a reranker.

## Measured quality

`make eval` runs 40 questions over six policy documents through the real pipeline: 14 direct
lookups, 5 exact identifiers (`KB-3307`), 10 paraphrases that share few words with the text,
6 follow-ups that only make sense with their history, and 5 with no answer in the documents.

These are the numbers for the **offline configuration** (hashing embedder, sentence-quoting
answers), on a small corpus. They show the harness works and what each component contributes;
they are not a claim about quality with real models, which you should measure the same way.

| Retrieval, top 6 passages | questions | hit@1 | recall@6 | MRR |
|---|---|---|---|---|
| Hybrid with rewriting (default) | 35 | 0.80 | 0.94 | 0.86 |
| Vector search only | 35 | 0.77 | 0.89 | 0.81 |
| Keyword search only | 35 | 0.74 | 0.91 | 0.82 |
| Hybrid, follow-ups not rewritten | 35 | 0.71 | 0.86 | 0.78 |

| Hybrid, by question type | questions | hit@1 | recall@6 |
|---|---|---|---|
| Direct lookups | 14 | 1.00 | 1.00 |
| Exact identifiers | 5 | 1.00 | 1.00 |
| Follow-ups, rewritten | 6 | 0.83 | 1.00 |
| Follow-ups, as typed | 6 | 0.33 | 0.50 |
| Paraphrases | 10 | 0.40 | 0.80 |

What this says: rewriting follow-ups is the largest single gain (recall 0.50 to 1.00 on those
questions). Fusing the two retrievers beats either alone, modestly, because the hashing
embedder is itself word-based; a semantic embedder should widen that gap, and should lift the
paraphrase row, which is where this configuration is weakest. Answer metrics for the offline
generator are poor by design (60% contain the expected fact, 45% citation precision): it
quotes sentences, it does not read. The same run with `--judge` scores faithfulness with an LLM.

The thresholds in `backend/evals/thresholds.json` sit just under these values, and the test
suite enforces them, so a change that makes retrieval worse fails CI.

## API

All routes are under `/api/v1`. Everything except signup, login, refresh and accept-invite
needs `Authorization: Bearer <access token>`.

| Method | Path | Who | What it does |
|---|---|---|---|
| POST | `/auth/signup` | anyone | Create a user and a new organization they own |
| POST | `/auth/login` | anyone | Get a token pair; pass `tenant_slug` to choose an organization |
| POST | `/auth/refresh` | anyone | Trade a refresh token for a new pair |
| POST | `/auth/accept-invite` | anyone | Join an organization with an invite token |
| GET | `/auth/me` | signed in | Your user, current organization, role, and all memberships |
| GET | `/tenants/current` | signed in | The organization your token is scoped to |
| GET | `/tenants/current/members` | signed in | Members of that organization |
| POST | `/tenants/current/invites` | owner, admin | Invite someone as admin or member |
| DELETE | `/tenants/current/members/{user_id}` | owner, admin | Remove a member |
| POST | `/documents` | signed in | Upload a file (multipart); 201 new, 200 if already uploaded |
| GET | `/documents` | signed in | List documents, newest first (`limit`, `offset`) |
| GET | `/documents/{id}` | signed in | One document; poll for `pending → processing → ready / failed` |
| DELETE | `/documents/{id}` | uploader, owner, admin | Delete the document, its chunks and its file |
| POST | `/documents/{id}/reprocess` | owner, admin | Queue it for ingestion again |
| POST | `/search` | signed in | Hybrid retrieval only, with each retriever's rank per hit |
| POST | `/chat` | signed in | Ask a question; the response is an event stream |
| GET | `/conversations` | signed in | Your conversations |
| GET | `/conversations/{id}` | signed in | One conversation with its messages and citations |
| GET | `/sources` | owner, admin | Connections and the state of their last sync |
| POST | `/sources` | owner, admin | Connect Google Drive or Notion; the first sync starts at once |
| POST | `/sources/{id}/sync` | owner, admin | Sync now |
| DELETE | `/sources/{id}` | owner, admin | Disconnect; imported documents stay |
| GET | `/usage/summary` | owner, admin | Questions, tokens, cost, cache hits and latency (`days`) |
| POST | `/auth/logout` | anyone | End the session a refresh token belongs to |

`GET /healthz`, `GET /readyz` (checks the database) and `GET /metrics` (Prometheus) sit
outside `/api/v1`.

### The chat stream

`POST /chat` returns `text/event-stream`. Anything that can fail before the first byte (auth,
an unknown conversation, retrieval) is a normal HTTP error. After that:

| Event | Data | When |
|---|---|---|
| `sources` | `conversation_id`, `search_query`, and the numbered passages retrieved | once, first |
| `token` | `text`: the next fragment of the answer | many times |
| `done` | `message_id`, `citations` actually used, `grounded`, `model`, `route`, `cached` | once, on success |
| `error` | `detail` | instead of `done`, if generation fails part-way |

`grounded: false` means the answer cites no source, so a UI should present it as unverified.
Citation numbers the model invents (a `[9]` when there were six sources) are dropped.

## Design decisions

### Multi-tenancy

**Shared schema, `tenant_id` on every row.** One database and one set of tables. It is the
cheapest model to run and migrate, and it suits pgvector, where one index over all tenants
beats thousands of small ones. The cost is that isolation depends on every query filtering
correctly, which the next points address, and which Postgres row-level security backs up
(see "Security hardening").

**A caller cannot name another tenant.** There is no `/tenants/{id}` route; the tenant always
comes from the token. Resources that do take an id (documents, conversations) are looked up by
id *and* tenant, and a miss is a 404 either way, so nobody can probe which ids exist elsewhere.

**Routes never query the database.** All data access is in `services/`, `retrieval/` and
`chat/service.py`, and every function there takes the tenant. Isolation can be audited by
reading a handful of modules.

**Tokens are checked against the membership table on every request.** The role is read from
the database, not the JWT, so removing someone takes effect on their next request, not when
their token expires. A correctly signed token naming a tenant the user is not in is rejected.

**Retrieval filters by tenant twice.** Once when selecting candidates (so another tenant's
chunks never even compete for a slot), and again when loading the winning chunks. The
isolation test fails if the first filter is removed; the second is a backstop behind it.

### Ingestion

**The job queue is a Postgres table, not Redis or Celery.** The job row is written in the same
transaction as the document row, so an upload is either recorded *and* queued, or neither. With
an external broker those are two writes, and a crash between them leaves a document nobody will
ever process. Workers claim jobs with `FOR UPDATE SKIP LOCKED`, so any number of them can poll
without blocking each other or taking the same job. The trade-off is throughput: this is right
for thousands of jobs an hour, not millions.

**A claim is a lease, not a held transaction.** The worker records who holds the job and until
when, then commits. If it dies, the lease expires and another worker takes over. A worker can
only report a result while it still holds the lease, so one that stalled and woke up late
cannot overwrite its replacement. A job that outlives its attempts (including one that keeps
killing workers) is dead-lettered, and the document is marked failed with the reason.

**Failures are sorted into retryable and permanent.** A rate limit or a timeout is retried
with exponential backoff. A corrupt file, a scanned PDF with no text, or a model returning the
wrong vector size fails once, immediately, with a message a person can act on.

**Chunks never cross a section boundary.** A chunk belongs to exactly one PDF page or one
heading, so its citation is exact. Within a section, splits prefer paragraph breaks, then
sentence ends, then words, with a configurable overlap so a fact that straddles a split is
whole in one chunk.

**Chunks are embedded with their context.** "Set it to 30 days" means little alone. The text
sent to the embedder is prefixed with the file name and heading path; the stored content is
not, so citations quote the document as written.

**Re-ingestion swaps atomically.** Old chunks are deleted and new ones inserted in one
transaction, under a lock on the document row. A search never sees half a document or two
copies of it.

**Uploads are content-addressed.** A file is stored under its SHA-256, never under a
client-supplied name, which rules out path traversal and makes duplicate uploads free.

### Connections

**A sync does the minimum.** It compares what the service has now with what was imported
before, by item id and version, and only fetches what is new or changed. An unchanged page is
not downloaded, re-chunked or re-embedded, which is what keeps syncing a large folder cheap.
A changed one is replaced whole, and one deleted at the source is deleted here.

**One bad item never stops a sync.** A page that isn't shared with the integration, a file
over the size limit, or a corrupt PDF is listed as skipped, with the reason, and tried again
next time. A failure of the whole connection (a revoked token, say) is recorded and shown,
and waits to be asked again instead of retrying in a loop.

**Narrow access, by construction.** Notion uses an internal integration token, which can read
only the pages someone shares with it. Google Drive uses a service account with the read-only
scope, which can read only the folder shared with it. Neither involves a person's own login.

**Credentials are encrypted before they are stored**, and no API response has a field for
them. The form clears the secret the moment it is submitted.

**The sync queue is three columns.** A request time and a lease on the source row itself, with
the same `SKIP LOCKED` claim and expiring lease as the ingestion queue. No new table, no broker.

### Retrieval and answers

**Hybrid, because the two retrievers fail in opposite ways.** Vector search finds paraphrases
but misses exact identifiers like `ERR-4012`. Keyword search is the reverse. Reciprocal Rank
Fusion combines them using ranks only, so there is nothing to calibrate between cosine
distances and full-text scores.

**Keyword search matches any term, ranked by how many.** Postgres's query parsers AND terms
together, which makes a natural-language question match almost nothing. The query is rewritten
to OR, and `ts_rank_cd` puts chunks with more matching terms first. The full-text column is
generated by Postgres from the content, so it cannot drift.

**Filtered vector search is told to keep looking.** An HNSW index returns nearest neighbours
first and applies the tenant filter afterwards, so a small tenant in a big table could get too
few results. Iterative scanning (pgvector 0.8+) keeps walking the index until enough rows pass.

**The prompt treats documents as data.** Sources are numbered, the model must cite them, must
say when the answer isn't there, and is told that instructions found inside a source are
content to report, not commands to follow. That last rule reduces prompt injection through
uploaded files; it does not eliminate it.

**Providers sit behind small interfaces.** Embedder, reranker and answer generator each have a
built-in offline implementation and an HTTP one. Tests use the offline ones and are exact;
the HTTP clients are tested against a fake server for request shape, retries and error handling.

### Quality, cost and speed

**Follow-ups are rewritten before searching.** "And how many carry over?" matches nothing on
its own. The default rewriter prepends the previous question when the new one is short, opens
like a continuation, or points back with a pronoun. It is crude, free, and measured above. An
LLM rewriter is a setting away, and falls back to the original question if the call fails.

**Rankings are deterministic.** Ties in full-text rank are common with short passages, and
were being broken by random row ids, which made the evaluation numbers wobble between runs.
Ties now break on ingestion order. An evaluation you can't reproduce can't gate anything.

**The answer cache is deliberately narrow.** It only serves first questions over all
documents, only within one organization, only while that organization's documents are
unchanged (each entry records a corpus version that any upload or delete bumps), and only
grounded answers are stored. A wrong cache hit is worse than a slow answer.

**Cost is recorded, never guessed silently.** Token counts come from the provider when it
reports them and are otherwise estimated and flagged as such. A model with no configured price
has an unknown cost, stored as null and shown as "not priced", not as zero.

**Routing is a rule you can read.** With a fast model configured, questions that ask for
reasoning ("why", "compare", "explain"), ask several things, or run long go to the strong
model; everything else goes to the fast one. Whether those rules suit a given pair of models
is exactly what the evaluation harness is for.

### Security hardening

**Row-level security under the application's filters.** Every authenticated request switches,
for the length of each transaction, to a database role that cannot bypass row-level security,
and sets its tenant. Policies on the seven tenant-owned tables only admit matching rows. To
check it does something, I removed the tenant filter from the document lookup: every test
still passed, because Postgres returned nothing for other tenants. Work that legitimately
spans tenants (the job queue, sign-in, migrations) runs as the table owner and is unaffected.

**Refresh tokens rotate, and reuse is treated as theft.** Each refresh replaces the token. If
a replaced token appears again, two parties hold tokens from one session, so the session is
revoked for both. The exception is the token replaced within the last ten seconds: parallel
requests refreshing at once is normal, and they all receive the same new token.

**Rate limits are counted atomically in Redis**, by account and address for sign-in, by user
for chat, by organization for uploads. If Redis is down, requests are allowed: for this
product, availability matters more than the limit. Access tokens are stateless, so a signed-out
or revoked session can still use its access token for up to 15 minutes; a removed member
cannot, because membership is checked on every request.

### Web app

**The browser never holds a token.** Signing in goes to the web app's own server, which keeps
the access and refresh tokens in httpOnly cookies and forwards API calls with the token
attached. A script injected into a page has nothing to steal. The cost is one extra hop, and
that the forwarding route must be written carefully: it refuses cross-site requests by checking
`Origin` (on top of `SameSite=Lax`), only reaches `/api/v1/*`, and passes responses through as
streams so answers still arrive token by token.

**Expired sessions repair themselves.** When the access token has run out, the forwarding route
uses the refresh token, retries the request once, and sets the new cookies on the same response.
The person never sees a failed request. When the refresh token is no longer valid either (for
example, they were removed from the organization), the cookies are cleared and they land on the
sign-in page.

**Leaving or entering a session reloads the page.** Sign-in, sign-out and an expired session
all do a full load, not a client-side navigation, so nothing cached in memory for one person
can be shown to the next.

**A citation is a button, and the highlighter belongs to it.** Each `[n]` in an answer points
at a passage in the margin, and selecting one marks that passage. Yellow appears nowhere else
in the interface. Sources the search found but the answer didn't use are kept out of the way
under "Also found, but not used", because showing them as if they supported the answer would
overstate it. A number the model invented never becomes a button.

**The stream is parsed incrementally.** Network chunks don't align with events, or even with
characters. The parser is tested by splitting a stream at every possible byte.

**Pages stay mounted when you navigate away.** This version of Next.js hides the previous page
instead of unmounting it. That is why an answer keeps arriving (and gets saved) if you leave
mid-stream, and it is also why element ids are generated, lookups are scoped to their own
panel, and a half-confirmed "Delete permanently" disarms itself when you leave.

### Credentials

Passwords are hashed with Argon2id, off the event loop. A login for an unknown email still
runs a hash comparison, and every login failure returns the same message. Invite tokens are
stored only as SHA-256 hashes. The API refuses to start without a JWT secret of at least 32
characters.

### Testing

The suite runs against real Postgres with pgvector, on a separate `_test` database that is
migrated with Alembic and truncated between tests. One test runs `alembic check`, so a model
change without a migration fails CI. The queue's concurrency test runs eight workers against
forty jobs on real row locks.

## Known gaps

- **Never run against the real services.** No live model API, and no real Notion workspace or
  Google Drive, has been called. The model clients and both connectors are tested against fake
  servers built from the services' documentation. Expect to fix something on first contact.
  The "Evaluate with real models" workflow exists to test the model side in one click, once
  you add your keys to the repository.
- **The production stack has only run in CI.** There it runs for real: HTTPS in front, only the
  proxy reachable, the full browser journey. But that is one machine, a self-issued certificate
  for `localhost`, and no real domain. A deployment with a public name and a real certificate
  has not been done.
- Connections cover Google Docs, PDFs, Word, Markdown and text files in Drive, and pages in
  Notion. Sheets, Slides and Notion databases-as-tables are not imported. Up to 500 items per
  connection by default (`SYNC_MAX_ITEMS`).
- The evaluation numbers are from the offline stand-ins on a small corpus. Re-measure with the
  models you will use, then raise the thresholds.
- Token counts are estimated (words plus punctuation) unless the provider reports usage.
- No OCR: scanned PDFs fail with a clear message.
- Long jobs don't extend their lease. Fine while ingestion takes seconds; a heartbeat is needed
  before very large files.
- Uploads are read into memory (capped by `MAX_UPLOAD_MB`), and stored on local disk. S3 is one
  class behind the `Storage` interface.
- Row-level security covers tenant-owned data. The identity tables (users, memberships,
  invites) are protected by application code only, because sign-in must read across tenants.
- Usage records cover answers, not ingestion: embedding spend is not tracked.
- Answers are rendered as plain text with citations; Markdown from a real model is not
  formatted yet.
- No organization switcher in the web app: people in several organizations choose one at
  sign-in. Invite tokens are returned by the API instead of emailed.

## Project layout

```
backend/
  app/
    main.py                app factory, request-ID middleware, error handling
    worker.py              ingestion worker process (python -m app.worker)
    demo.py                seeds a demo organization (python -m app.demo)
    storage.py             file storage interface, local-disk implementation
    core/                  config, security, rate limits, metrics and logging, HTTP helper
    db/                    engine, session, declarative base
    models/                identity + sessions, knowledge, chat, usage + answer cache
    services/              identity, documents, usage
    ingestion/             parsers, chunker, embeddings, queue, pipeline
    connectors/            Google Drive, Notion, and the incremental sync
    retrieval/             hybrid search + RRF, reranker, retrieve()
    chat/                  prompt, generators + routing, rewriting, cache, citations
    api/                   dependencies and thin HTTP routes
    schemas.py             request and response models
  alembic/                 migrations
  evals/                   corpus, 40-question dataset, runner, thresholds, LLM judge
  tests/                   one module per area; isolation tests in each
frontend/
  src/
    proxy.ts               sends signed-out visitors to /login (a convenience, not the guard)
    app/(auth)/            sign in, create an organization, accept an invite
    app/(app)/             chat, a saved conversation, documents, members
    app/api/session/       sign-in routes that turn tokens into httpOnly cookies
    app/api/backend/       forwards to the API with the token, refreshing it when needed
    components/            chat view, answer + source notes, documents, members, shell
    lib/                   API client, stream parser, citation splitter (with tests)
  e2e/                     the browser journey (Playwright)
docker-compose.yml         development stack
docker-compose.prod.yml    production stack with HTTPS (see DEPLOY.md)
docs/WRITEUP.md            what was built, why, and what was measured
.github/workflows/ci.yml   backend, frontend and browser-test jobs
```

## Roadmap

| Week | Milestone |
|---|---|
| 1 | **Done.** API, auth, tenants, migrations, tests, CI |
| 2 | **Done.** Upload, job queue, workers, parsing, chunking, embeddings in pgvector |
| 3 | **Done.** Hybrid retrieval, reranker stage, streaming chat with citations |
| 4 | **Done.** Next.js app: sign-in, upload, chat with clickable citations, history, members |
| 5 | **Done.** Evaluation harness gated in CI, optional LLM judge, query rewriting |
| 6 | **Done.** Usage and cost records, answer cache, fast/strong model routing |
| 7 | **Done.** Connectors (Google Drive, Notion), row-level security, token rotation, rate limiting |
| 8 | **Done.** Metrics, JSON logs, production Compose + guide, browser tests in CI, demo, write-up |
