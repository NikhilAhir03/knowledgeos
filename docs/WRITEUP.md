# KnowledgeOS: what was built, why, and what was measured

KnowledgeOS lets an organization upload its documents and ask questions about them. Answers
stream in, and every claim carries a citation that opens the exact passage it came from. Many
organizations share one deployment without being able to see each other's data.

This is the short version of the engineering story. The README has the full detail.

## The problem worth solving

A chatbot over documents is a weekend project. The parts that make it something a company
could use are the parts a demo skips:

- **Can I trust the answer?** Every answer cites passages, invented citations are discarded,
  and an answer that cites nothing is labelled as unverified.
- **Can another customer see my data?** Isolation is enforced twice: in the application, and
  again by the database.
- **What happens when things fail?** Uploads survive worker crashes, model outages are retried,
  corrupt files fail once with a useful message.
- **Is it getting better or worse?** A fixed question set runs on every change and fails the
  build if retrieval quality drops.
- **What does it cost?** Every answer records its model, tokens, latency and price.

## Architecture in one paragraph

A Next.js app is the only thing a browser talks to. It keeps API tokens in httpOnly cookies and
forwards calls to a FastAPI service. Uploads are stored by content hash and queued in a
Postgres table; workers claim jobs with `FOR UPDATE SKIP LOCKED`, then parse, chunk, embed and
store passages in pgvector. A question is rewritten if it is a follow-up, searched with vector
and full-text retrieval fused by rank, optionally reranked, and answered by a model that must
cite its sources, streamed back as server-sent events. Redis holds rate-limit counters.

## Decisions I would defend in an interview

**A Postgres job queue instead of Celery and Redis.** The job is written in the same
transaction as the document, so an upload cannot be saved without being queued. A claim is a
lease that expires if the worker dies, and only the lease holder can report a result. The
trade-off is throughput, which is the right one to make at this scale.

**Tenant isolation in two layers.** Application code filters every query by tenant. Postgres
row-level security makes the same guarantee independently. I tested the second layer by
deleting the first: with the tenant filter removed from the document lookup, the whole suite
still passed.

**The browser never holds a token.** A script injected into a page has nothing to steal. The
cost is a forwarding route that has to refuse cross-site requests, refresh expired tokens
invisibly, and pass streams through without buffering.

**Refresh-token rotation with a grace window.** Reusing a rotated token revokes the session,
which is the standard defence against token theft. The standard implementation also logs
people out at random, because two tabs refreshing at once look exactly like theft. A short
grace period, in which concurrent refreshes all receive the same new token, fixes that.

**An answer cache that refuses most questions.** It serves only first questions, only within
one organization, only while the documents are unchanged, and stores only grounded answers.
Each condition exists because the alternative is a confident wrong answer.

**An evaluation that is reproducible before it is impressive.** Rankings were nondeterministic
(ties broken by random ids), so the numbers moved between runs. I fixed that first. A metric
you cannot reproduce cannot gate a build.

## What was measured

On 40 questions over six documents, using offline stand-ins for the models (a hashing embedder
and a sentence-quoting answerer). These numbers show what each component contributes; they are
not a claim about quality with real models.

| | hit@1 | recall@6 | MRR |
|---|---|---|---|
| Hybrid retrieval with rewriting | 0.80 | 0.94 | 0.86 |
| Vector only | 0.77 | 0.89 | 0.81 |
| Keyword only | 0.74 | 0.91 | 0.82 |
| Follow-up questions, as typed | 0.33 | 0.50 | 0.42 |
| Follow-up questions, rewritten | 0.83 | 1.00 | 0.92 |

The weakest area is paraphrased questions (hit@1 0.40), which is what a real embedding model
is for, and the first thing to re-measure after switching one in.

## How it was verified

- 211 backend tests against real Postgres, pgvector and Redis, including eight concurrent
  workers competing for forty jobs on real row locks.
- 11 frontend unit tests, including a stream parser tested by splitting its input at every byte.
- A 16-step browser journey, from creating an organization to signing out, run in CI against
  both the development stack and the production stack behind HTTPS.
- Deliberate sabotage: eighteen times, a guarantee (a tenant filter, a row lock, lease
  ownership, citation validation, cache scope, token reuse, a rate limit, query rewriting) was
  broken on purpose to confirm that a test, or the database, catches it.

The browser tests earned their keep. They revealed that this version of Next.js keeps previous
pages mounted but hidden, which caused duplicate element ids and stale state, and led to a
redesign of how the chat screen holds its state.

## What I would do next

1. Run the evaluation with real embedding and chat models (there is a one-click workflow for
   it), and tune chunk size, retrieval depth and the routing rules against the numbers.
2. Connect a real Notion workspace and a real Drive folder, and fix whatever the fake servers
   didn't predict.
3. Add a reranker and measure whether it earns its latency.
4. Move uploads to object storage and Postgres to a managed service.
5. Add OCR for scanned documents, and Markdown rendering for answers.

## What has not been proven

No real outside service has been called: not a model API, not Notion, not Google Drive. Their
clients are tested against fake servers written from the services' documentation. The
production stack runs in CI behind HTTPS with the full browser journey, but on one machine
with a self-issued certificate, not on a public domain. Everything else is exercised on every
push.

## Resume lines

Pick the ones you can talk about for five minutes each.

- Built a multi-tenant RAG platform (FastAPI, Postgres + pgvector, Next.js) with streaming,
  citation-grounded answers; 200+ integration tests against real Postgres and Redis.
- Enforced tenant isolation at two layers, application filters and Postgres row-level
  security, and verified the database layer holds when the application layer is removed.
- Designed a crash-safe ingestion queue on Postgres (`SKIP LOCKED`, leases, fencing, backoff,
  dead-lettering) so uploads are never lost or processed twice.
- Built an evaluation harness that gates CI on retrieval quality; query rewriting raised
  follow-up recall from 0.50 to 1.00 on the evaluation set.
- Implemented hybrid retrieval (vector + full-text, reciprocal rank fusion), improving MRR
  from 0.81 (vector only) to 0.86 on the evaluation set.
- Built Google Drive and Notion connectors with incremental sync (only changed items are
  re-fetched and re-embedded) and encrypted credentials.
- Added per-answer cost and latency tracking, a self-invalidating answer cache, and
  fast/strong model routing.
- Hardened sessions with httpOnly-cookie tokens, refresh-token rotation with reuse detection,
  and Redis-backed rate limiting.

Quote the evaluation numbers with their context: a 40-question set, offline stand-in models.
Better still, replace them with your own numbers from real models before you use them.
