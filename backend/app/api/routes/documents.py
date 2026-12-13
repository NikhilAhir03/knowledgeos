import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Response, UploadFile, status

from app.api.deps import AdminAuth, CurrentAuth, DbSession
from app.core import ratelimit
from app.core.config import get_settings
from app.core.errors import PayloadTooLargeError
from app.schemas import DocumentOut
from app.services import documents

router = APIRouter(prefix="/documents", tags=["documents"])


async def _read_limited(file: UploadFile, max_mb: int) -> bytes:
    limit = max_mb * 1024 * 1024
    buffer = bytearray()
    while block := await file.read(1024 * 1024):
        buffer.extend(block)
        if len(buffer) > limit:
            raise PayloadTooLargeError(f"Files can be at most {max_mb} MB.")
    return bytes(buffer)


@router.post("", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile, auth: CurrentAuth, db: DbSession, response: Response
) -> DocumentOut:
    """Upload a .pdf, .docx, .md or .txt file. It is ingested in the background.

    Returns 201 for a new document, or 200 with the existing one if this organization
    already uploaded identical bytes.
    """
    settings = get_settings()
    await ratelimit.enforce(
        "upload",
        str(auth.tenant.id),
        limit=settings.rate_limit_upload_per_minute,
        window_seconds=60,
    )
    data = await _read_limited(file, settings.max_upload_mb)
    document, created = await documents.create_document(
        db, auth=auth, filename=file.filename, data=data
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return DocumentOut.model_validate(document)


@router.get("", response_model=list[DocumentOut])
async def list_documents(
    auth: CurrentAuth,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[DocumentOut]:
    rows = await documents.list_documents(db, tenant_id=auth.tenant.id, limit=limit, offset=offset)
    return [DocumentOut.model_validate(row) for row in rows]


@router.get("/{document_id}", response_model=DocumentOut)
async def get_document(document_id: uuid.UUID, auth: CurrentAuth, db: DbSession) -> DocumentOut:
    """Poll this to follow ingestion: pending -> processing -> ready (or failed)."""
    document = await documents.get_document(db, tenant_id=auth.tenant.id, document_id=document_id)
    return DocumentOut.model_validate(document)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: uuid.UUID, auth: CurrentAuth, db: DbSession) -> None:
    await documents.delete_document(db, auth=auth, document_id=document_id)


@router.post("/{document_id}/reprocess", response_model=DocumentOut)
async def reprocess_document(document_id: uuid.UUID, auth: AdminAuth, db: DbSession) -> DocumentOut:
    document = await documents.reprocess_document(
        db, tenant_id=auth.tenant.id, document_id=document_id
    )
    return DocumentOut.model_validate(document)
