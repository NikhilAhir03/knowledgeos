import uuid

from fastapi import APIRouter, status

from app.api.deps import AdminAuth, DbSession
from app.schemas import SourceCreate, SourceOut
from app.services import sources

router = APIRouter(prefix="/sources", tags=["connections"])


@router.get("", response_model=list[SourceOut])
async def list_sources(auth: AdminAuth, db: DbSession) -> list[SourceOut]:
    rows = await sources.list_sources(db, tenant_id=auth.tenant.id)
    return [SourceOut.model_validate(row) for row in rows]


@router.post("", response_model=SourceOut, status_code=status.HTTP_201_CREATED)
async def create_source(body: SourceCreate, auth: AdminAuth, db: DbSession) -> SourceOut:
    """Connect Google Drive or Notion. The first sync starts straight away.

    Credentials are encrypted before they are stored and are never returned.
    """
    source = await sources.create_source(
        db,
        auth=auth,
        kind=body.kind,
        name=body.name,
        config=body.config,
        credentials=body.credentials,
        sync_interval_minutes=body.sync_interval_minutes,
    )
    return SourceOut.model_validate(source)


@router.post("/{source_id}/sync", response_model=SourceOut, status_code=status.HTTP_202_ACCEPTED)
async def sync_source(source_id: uuid.UUID, auth: AdminAuth, db: DbSession) -> SourceOut:
    source = await sources.request_sync(db, tenant_id=auth.tenant.id, source_id=source_id)
    return SourceOut.model_validate(source)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_source(source_id: uuid.UUID, auth: AdminAuth, db: DbSession) -> None:
    await sources.delete_source(db, tenant_id=auth.tenant.id, source_id=source_id)
