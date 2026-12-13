"""Measure retrieval and answer quality on a fixed question set.

The point is to make "did that change help?" a number instead of an opinion. Run it
before and after touching chunking, retrieval, prompts or models:

    python -m evals            # print the report
    python -m evals --check    # also exit non-zero if a threshold is missed (CI)

It runs the real pipeline (parse, chunk, embed, store, search, generate) against a
throwaway organization in the configured database, then deletes it.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Collection, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.chat.citations import cited_numbers
from app.chat.generator import AnswerGenerator
from app.chat.rewrite import HeuristicRewriter, NoRewriter, QueryRewriter
from app.core.config import get_settings
from app.models import Document, Membership, Role, Tenant, User
from app.retrieval.rerank import NoopReranker
from app.retrieval.search import RetrievedChunk, Retriever
from app.retrieval.service import retrieve
from app.services import documents
from app.services.identity import AuthContext
from app.worker import run_once

EVALS_DIR = Path(__file__).parent
CORPUS_DIR = EVALS_DIR / "corpus"
DATASET = EVALS_DIR / "dataset.jsonl"
THRESHOLDS = EVALS_DIR / "thresholds.json"


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    type: str  # lookup | identifier | paraphrase | followup | unanswerable
    question: str
    source: tuple[str, str] | None  # (file name, section heading); None = unanswerable
    facts: tuple[str, ...]  # strings a correct answer must contain
    history: tuple[tuple[str, str], ...] = ()

    @property
    def answerable(self) -> bool:
        return self.source is not None

    def is_gold(self, chunk: RetrievedChunk) -> bool:
        if self.source is None:
            return False
        filename, heading = self.source
        return chunk.filename == filename and (chunk.heading or "").endswith(heading)


def load_cases(path: Path = DATASET) -> list[Case]:
    cases = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        cases.append(
            Case(
                id=row["id"],
                type=row["type"],
                question=row["question"],
                source=tuple(row["source"]) if row["source"] else None,
                facts=tuple(row["facts"]),
                history=tuple((role, text) for role, text in row.get("history", [])),
            )
        )
    return cases


@dataclass(slots=True)
class RetrievalScore:
    """Averages over answerable questions. ``k`` is the number of passages retrieved."""

    questions: int = 0
    hit_at_1: float = 0.0  # the right passage came first
    recall_at_3: float = 0.0
    recall_at_k: float = 0.0  # the right passage was retrieved at all
    mrr: float = 0.0  # mean of 1/rank; rewards putting it near the top

    @classmethod
    def from_ranks(cls, ranks: Sequence[int | None]) -> RetrievalScore:
        if not ranks:
            return cls()
        n = len(ranks)
        return cls(
            questions=n,
            hit_at_1=sum(rank == 1 for rank in ranks) / n,
            recall_at_3=sum(rank is not None and rank <= 3 for rank in ranks) / n,
            recall_at_k=sum(rank is not None for rank in ranks) / n,
            mrr=sum(1 / rank for rank in ranks if rank is not None) / n,
        )


@dataclass(slots=True)
class AnswerScore:
    answerable: int = 0
    fact_recall: float = 0.0  # answers containing every expected fact
    citation_precision: float = 0.0  # of the passages cited, how many were the right one
    false_abstention: float = 0.0  # answerable questions the system declined
    unanswerable: int = 0
    abstention: float = 0.0  # unanswerable questions the system correctly declined
    faithfulness: float | None = None  # from the optional LLM judge


@dataclass(slots=True)
class Report:
    k: int
    embedder: str
    generator: str
    retrieval: dict[str, dict[str, RetrievalScore]] = field(default_factory=dict)
    answers: AnswerScore = field(default_factory=AnswerScore)
    misses: list[str] = field(default_factory=list)  # production config, gold not retrieved

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# name -> (retrievers, rewrite follow-ups?)
CONFIGURATIONS: dict[str, tuple[tuple[Retriever, ...], bool]] = {
    "hybrid": (("vector", "keyword"), True),  # what production runs
    "vector only": (("vector",), True),
    "keyword only": (("keyword",), True),
    "hybrid, no rewrite": (("vector", "keyword"), False),
}


async def create_eval_tenant(sessions: async_sessionmaker[AsyncSession]) -> AuthContext:
    """A throwaway organization holding the eval corpus, fully ingested."""
    tag = uuid.uuid4().hex[:10]
    async with sessions() as db:
        tenant = Tenant(name="Eval corpus", slug=f"eval-{tag}")
        user = User(email=f"eval-{tag}@eval.invalid", full_name="Eval", password_hash="!")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(user_id=user.id, tenant_id=tenant.id, role=Role.OWNER))
        await db.commit()
        auth = AuthContext(user=user, tenant=tenant, role=Role.OWNER)
        for path in sorted(CORPUS_DIR.glob("*.md")):
            await documents.create_document(
                db, auth=auth, filename=path.name, data=path.read_bytes()
            )
    while await run_once(f"eval-{tag}"):
        pass
    async with sessions() as db:
        unready = await db.scalar(
            select(Document.filename).where(
                Document.tenant_id == auth.tenant.id, Document.status != "ready"
            )
        )
    if unready is not None:
        raise RuntimeError(f"eval corpus failed to ingest: {unready}")
    return auth


async def delete_eval_tenant(sessions: async_sessionmaker[AsyncSession], auth: AuthContext) -> None:
    async with sessions() as db:
        rows = await db.scalars(select(Document.id).where(Document.tenant_id == auth.tenant.id))
        for document_id in list(rows):
            await documents.delete_document(db, auth=auth, document_id=document_id)
        await db.execute(delete(Tenant).where(Tenant.id == auth.tenant.id))
        await db.execute(delete(User).where(User.id == auth.user.id))
        await db.commit()


async def _retrieve(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    case: Case,
    *,
    retrievers: Collection[Retriever],
    rewriter: QueryRewriter,
    k: int,
) -> list[RetrievedChunk]:
    query = await rewriter.rewrite(case.question, case.history)
    return await retrieve(
        db,
        tenant_id=tenant_id,
        query=query,
        top_k=k,
        retrievers=retrievers,
        reranker=NoopReranker(),
    )


def _rank(case: Case, chunks: Sequence[RetrievedChunk]) -> int | None:
    return next((n for n, chunk in enumerate(chunks, start=1) if case.is_gold(chunk)), None)


def _by_type(cases: Sequence[Case], ranks: dict[str, int | None]) -> dict[str, RetrievalScore]:
    types = sorted({case.type for case in cases})
    scores = {
        kind: RetrievalScore.from_ranks([ranks[c.id] for c in cases if c.type == kind])
        for kind in types
    }
    scores["all"] = RetrievalScore.from_ranks([ranks[c.id] for c in cases])
    return scores


async def run_evaluation(
    sessions: async_sessionmaker[AsyncSession],
    auth: AuthContext,
    *,
    generator: AnswerGenerator,
    judge: Any | None = None,
    cases: Sequence[Case] | None = None,
) -> Report:
    settings = get_settings()
    k = settings.retrieval_top_k
    cases = list(cases or load_cases())
    answerable = [case for case in cases if case.answerable]
    report = Report(k=k, embedder=settings.embedding_provider, generator=generator.name)

    async with sessions() as db:
        for name, (retrievers, rewrite) in CONFIGURATIONS.items():
            rewriter: QueryRewriter = HeuristicRewriter() if rewrite else NoRewriter()
            ranks = {
                case.id: _rank(
                    case,
                    await _retrieve(
                        db, auth.tenant.id, case, retrievers=retrievers, rewriter=rewriter, k=k
                    ),
                )
                for case in answerable
            }
            report.retrieval[name] = _by_type(answerable, ranks)
            if name == "hybrid":
                report.misses = [case.id for case in answerable if ranks[case.id] is None]

        # Answers, with the production retrieval configuration.
        facts = precision = declined = abstained = 0.0
        judged: list[float] = []
        for case in cases:
            sources = await _retrieve(
                db,
                auth.tenant.id,
                case,
                retrievers=("vector", "keyword"),
                rewriter=HeuristicRewriter(),
                k=k,
            )
            answer = "".join(
                [
                    fragment
                    async for fragment in generator.stream(
                        question=case.question, sources=sources, history=case.history
                    )
                ]
            )
            cited = [sources[n - 1] for n in cited_numbers(answer, len(sources))]
            if not case.answerable:
                abstained += not cited
                continue
            declined += not cited
            facts += all(fact.lower() in answer.lower() for fact in case.facts)
            precision += sum(case.is_gold(c) for c in cited) / len(cited) if cited else 0.0
            if judge is not None and cited:
                judged.append(await judge.faithfulness(case.question, answer, cited))

    unanswerable = len(cases) - len(answerable)
    report.answers = AnswerScore(
        answerable=len(answerable),
        fact_recall=facts / len(answerable),
        citation_precision=precision / len(answerable),
        false_abstention=declined / len(answerable),
        unanswerable=unanswerable,
        abstention=abstained / unanswerable if unanswerable else 0.0,
        faithfulness=sum(judged) / len(judged) if judged else None,
    )
    return report


def format_report(report: Report) -> str:
    lines = [
        f"Retrieval (top {report.k} passages, embedder: {report.embedder})",
        "",
        "| configuration | type | n | hit@1 | recall@3 | recall@k | MRR |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, by_type in report.retrieval.items():
        for kind, score in by_type.items():
            if name != "hybrid" and kind not in ("all", "followup"):
                continue  # full breakdown for production; headline rows for the rest
            lines.append(
                f"| {name} | {kind} | {score.questions} | {score.hit_at_1:.2f} | "
                f"{score.recall_at_3:.2f} | {score.recall_at_k:.2f} | {score.mrr:.2f} |"
            )
    a = report.answers
    lines += [
        "",
        f"Answers (generator: {report.generator})",
        "",
        f"- contains the expected facts: {a.fact_recall:.2f} of {a.answerable} answerable",
        f"- citation precision: {a.citation_precision:.2f}",
        f"- wrongly declined: {a.false_abstention:.2f}",
        f"- correctly declined: {a.abstention:.2f} of {a.unanswerable} unanswerable",
    ]
    if a.faithfulness is not None:
        lines.append(f"- faithfulness (LLM judge): {a.faithfulness:.2f}")
    if report.misses:
        lines += ["", f"Not retrieved by hybrid: {', '.join(report.misses)}"]
    return "\n".join(lines)


def check_thresholds(report: Report, thresholds: dict[str, Any] | None = None) -> list[str]:
    """Return one message per missed threshold. Empty means the gate passes."""
    if thresholds is None:
        thresholds = json.loads(THRESHOLDS.read_text())
    failures = []
    for path, minimum in thresholds["minimums"].items():
        section, *rest = path.split(".")
        value: Any = report.answers if section == "answers" else report.retrieval
        for key in rest:
            value = value[key] if isinstance(value, dict) else getattr(value, key)
        if value + 1e-9 < minimum:
            failures.append(f"{path} = {value:.3f}, below the minimum of {minimum:.3f}")
    return failures
