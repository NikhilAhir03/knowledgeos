"""Small request helpers shared by the test modules."""

from httpx import AsyncClient

PASSWORD = "correct-horse-battery"


def bearer(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


async def signup(
    client: AsyncClient,
    email: str = "asha@acme.test",
    organization_name: str = "Acme",
    password: str = PASSWORD,
) -> dict:
    """Create an account + organization and return the token pair."""
    response = await client.post(
        "/api/v1/auth/signup",
        json={
            "email": email,
            "password": password,
            "full_name": email.split("@")[0].title(),
            "organization_name": organization_name,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def invite(client: AsyncClient, access_token: str, email: str, role: str = "member") -> str:
    """Create an invite as the given caller and return the raw invite token."""
    response = await client.post(
        "/api/v1/tenants/current/invites",
        json={"email": email, "role": role},
        headers=bearer(access_token),
    )
    assert response.status_code == 201, response.text
    return response.json()["invite_token"]


async def join(
    client: AsyncClient, invite_token: str, full_name: str | None = "New Person"
) -> dict:
    """Accept an invite and return the token pair for the new membership."""
    body = {"token": invite_token, "password": PASSWORD}
    if full_name:
        body["full_name"] = full_name
    response = await client.post("/api/v1/auth/accept-invite", json=body)
    assert response.status_code == 200, response.text
    return response.json()


# --- Documents and ingestion --------------------------------------------------

HANDBOOK = """\
# Acme Handbook

## Leave policy

Employees receive 24 days of paid annual leave each year. Unused leave carries over,
up to a maximum of 5 days.

## Expenses

Submit expense claims within 30 days through the finance portal. Meals are reimbursed
up to 1500 rupees per day when travelling.

## Security

Passwords must be rotated every 90 days. Report any incident to the security desk
quoting code ERR-4012.
"""


def make_pdf(pages: list[str]) -> bytes:
    """A minimal valid PDF with one text block per page. No library needed."""
    count = len(pages)
    page_ids = [4 + 2 * index for index in range(count)]
    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for page_id, text in zip(page_ids, pages, strict=True):
        operators = ["BT /F1 12 Tf 72 720 Td 14 TL"]
        for line in text.split("\n"):
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            operators.append(f"({escaped}) Tj T*")
        operators.append("ET")
        stream = "\n".join(operators).encode("latin-1")
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {page_id + 1} 0 R >>"
            ).encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_offset = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
    ).encode()
    return bytes(out)


async def upload(
    client: AsyncClient,
    access_token: str,
    filename: str = "handbook.md",
    content: bytes | str = HANDBOOK,
    expected_status: int = 201,
) -> dict:
    data = content.encode() if isinstance(content, str) else content
    response = await client.post(
        "/api/v1/documents",
        files={"file": (filename, data)},
        headers=bearer(access_token),
    )
    assert response.status_code == expected_status, response.text
    return response.json()


async def drain(**kwargs: object) -> int:
    """Run the worker until the queue has nothing due. Returns jobs processed."""
    from app.worker import run_once

    processed = 0
    while await run_once("test-worker", **kwargs):
        processed += 1
        assert processed < 100, "worker is looping"
    return processed


async def upload_and_ingest(
    client: AsyncClient,
    access_token: str,
    filename: str = "handbook.md",
    content: bytes | str = HANDBOOK,
) -> dict:
    document = await upload(client, access_token, filename, content)
    await drain()
    response = await client.get(f"/api/v1/documents/{document['id']}", headers=bearer(access_token))
    assert response.json()["status"] == "ready", response.text
    return response.json()


def parse_sse(body: str) -> list[tuple[str, dict]]:
    """Split a server-sent event stream into ``(event, data)`` pairs."""
    import json

    events = []
    for frame in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in frame.split("\n"))
        events.append((lines["event"], json.loads(lines["data"])))
    return events
