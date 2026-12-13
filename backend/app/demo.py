"""Create a demo organization with sample documents: ``python -m app.demo``.

Prints the sign-in details. The documents are queued like any upload, so a worker
must be running for them to become searchable (with Docker Compose, one is).
Safe to run twice: the second run changes nothing.
"""

from __future__ import annotations

import asyncio
import os
import secrets
from pathlib import Path

from sqlalchemy import select

from app.db.session import get_engine, get_sessionmaker
from app.models import Membership, Role, User
from app.services import documents, identity
from app.services.identity import AuthContext

SAMPLES = Path(__file__).resolve().parent.parent / "evals" / "corpus"
EMAIL = "demo@example.com"
QUESTIONS = (
    "How many days of annual leave do employees receive?",
    "And how many carry over?",
    "What does ERR-4012 mean?",
    "Who has to approve an expense above 10000 rupees?",
)


async def seed() -> None:
    async with get_sessionmaker()() as db:
        if await db.scalar(select(User.id).where(User.email == EMAIL)):
            print(f"The demo organization already exists. Sign in as {EMAIL}.")
            return

        # Random unless you choose one: a demo that might be reachable from the
        # internet should not ship with a password printed in a README.
        password = os.environ.get("DEMO_PASSWORD") or secrets.token_urlsafe(12)
        user, tenant = await identity.signup(
            db,
            email=EMAIL,
            password=password,
            full_name="Demo Owner",
            organization_name="Northwind Demo",
        )
        membership = await db.scalar(select(Membership).where(Membership.user_id == user.id))
        assert membership is not None  # noqa: S101
        auth = AuthContext(user=user, tenant=tenant, role=Role(membership.role))
        for path in sorted(SAMPLES.glob("*.md")):
            await documents.create_document(
                db, auth=auth, filename=path.name, data=path.read_bytes()
            )

    print("Demo organization created: Northwind Demo")
    print(f"  email:    {EMAIL}")
    print(f"  password: {password}")
    print(f"  documents queued: {len(list(SAMPLES.glob('*.md')))}")
    print("Things to ask:")
    for question in QUESTIONS:
        print(f"  - {question}")


async def main() -> None:
    try:
        await seed()
    finally:
        await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
