"""Session-authenticated API for project documents."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, Response
from starlette.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from app import web_document_dto as dto
from app.db import get_session
from app.services import document_exports
from app.services import web_documents as service
from app.web_security import WebPrincipal, require_web_session

router = APIRouter(prefix="/v2", tags=["documents"])
DB = Annotated[AsyncSession, Depends(get_session)]
Principal = Annotated[WebPrincipal, Depends(require_web_session)]
Limit = Annotated[int, Query(ge=1, le=50)]
IdempotencyKey = Annotated[UUID, Header(alias="Idempotency-Key")]
VersionPath = Annotated[int, Path(ge=1, le=2**53 - 1)]


@router.get("/projects/{project_id}/documents")
async def list_documents(project_id: UUID, db: DB, principal: Principal, limit: Limit = 20,
                         cursor: Annotated[str | None, Query(max_length=512, pattern=r"^[A-Za-z0-9_-]+$")] = None,
                         title: Annotated[str | None, Query(max_length=200)] = None) -> dto.DocumentList:
    result = await service.list_documents(db, principal.user_id, project_id, limit, cursor, title)
    await db.commit()
    return result


@router.post("/projects/{project_id}/documents", status_code=201, responses={200: {"model": dto.Document}})
async def create_document(project_id: UUID, body: dto.DocumentCreate, idempotency_key: IdempotencyKey,
                          response: Response, db: DB, principal: Principal) -> dto.Document:
    result, created = await service.create(db, principal.user_id, project_id, body, idempotency_key)
    await db.commit()
    response.status_code = 201 if created else 200
    return result


@router.get("/documents/{document_id}")
async def get_document(document_id: UUID, db: DB, principal: Principal) -> dto.Document:
    result = await service.detail(db, *await service.read(db, principal.user_id, document_id))
    await db.commit()
    return result


@router.put("/documents/{document_id}")
async def save_document(document_id: UUID, body: dto.DocumentSave, db: DB, principal: Principal) -> dto.Document:
    result = await service.save(db, principal.user_id, document_id, body)
    await db.commit()
    return result


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(document_id: UUID, expected_version: Annotated[int, Query(ge=1, le=2**53 - 1)], db: DB, principal: Principal) -> Response:
    await service.remove(db, principal.user_id, document_id, expected_version)
    await db.commit()
    return Response(status_code=204)


@router.get("/documents/{document_id}/versions")
async def list_document_versions(document_id: UUID, db: DB, principal: Principal, limit: Limit = 20,
                                 before: Annotated[int | None, Query(ge=1, le=2**53 - 1)] = None) -> dto.RevisionList:
    row, _ = await service.read(db, principal.user_id, document_id)
    result = await service.list_revisions(db, row, limit, before)
    await db.commit()
    return result


@router.get("/documents/{document_id}/versions/{version}")
async def get_document_version(document_id: UUID, version: VersionPath, db: DB, principal: Principal) -> dto.Revision:
    row, _ = await service.read(db, principal.user_id, document_id)
    result = service.revision_view(await service.get_revision(db, row, version), content=True)
    await db.commit()
    return result


@router.post("/documents/{document_id}/versions/{version}/restore")
async def restore_document_version(document_id: UUID, version: VersionPath, body: dto.DocumentRestore,
                                   db: DB, principal: Principal) -> dto.Document:
    result = await service.restore(db, principal.user_id, document_id, version, body.expected_version)
    await db.commit()
    return result


@router.get("/documents/{document_id}/export", response_class=Response,
            responses={200: {"content": {
                document_exports.MEDIA_TYPES["markdown"].split(";")[0]: {"schema": {"type": "string"}},
                document_exports.MEDIA_TYPES["docx"]: {"schema": {"type": "string", "format": "binary"}},
                document_exports.MEDIA_TYPES["pdf"]: {"schema": {"type": "string", "format": "binary"}},
            }}})
async def export_document(document_id: UUID, db: DB, principal: Principal,
                          format: Literal["markdown", "docx", "pdf"] = "markdown") -> Response:
    document = await service.detail(db, *await service.read(db, principal.user_id, document_id))
    await db.commit()
    body = await run_in_threadpool(document_exports.render, document.title, document.markdown, format)
    extension = "md" if format == "markdown" else format
    return Response(body, media_type=document_exports.MEDIA_TYPES[format],
                    headers={"Content-Disposition": f'attachment; filename="brenvio-document-{document.id}.{extension}"'})
