"""Public catalog HTTP adapters with separate publication checks for images."""

import hashlib
import os
from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import ConfigDict
from sqlalchemy import bindparam, select
from sqlalchemy.orm import Session

from app.core.api_errors import error_response
from app.core.db import Database
from app.core.observability import emit, safe_file_reason
from app.modules.catalog.images.pipeline import ImagePipeline, valid_key
from app.modules.catalog.models import CatalogItem as ItemRecord
from app.modules.catalog.repository import CatalogRepository
from app.modules.catalog.service import CatalogNotFound, CatalogService
from app.modules.kb.files.process import FileRejected
from app.schemas.catalog import (
    CatalogItem,
    CatalogPage,
    CatalogQuery,
    EquipmentModelsPage,
)
from app.schemas.common import ErrorEnvelope, Pagination, UUIDValue


class CatalogParameters(CatalogQuery):
    # HTTP query values are strings. Reuse the DTO constraints while letting
    # Pydantic parse transport integers; the strict response DTOs are unchanged.
    model_config = ConfigDict(strict=False)


class PageParameters(Pagination):
    model_config = ConfigDict(strict=False)


router = APIRouter(
    prefix="/api/v1",
    tags=["catalog"],
    responses={422: {"model": ErrorEnvelope}, 503: {"model": ErrorEnvelope}},
)


# Use Core columns for this scalar lookup to avoid ORM result processing.
# Share the statement only. Each check binds its own pair in a fresh UoW.
_ITEM_TABLE = ItemRecord.__table__
_CURRENT_IMAGE = select(_ITEM_TABLE.c.id).where(
    _ITEM_TABLE.c.id == bindparam("check_id"),
    _ITEM_TABLE.c.status == "published",
    _ITEM_TABLE.c.image_key == bindparam("check_key"),
)


def catalog_session(request: Request) -> Iterator[Session]:
    database: Database | None = request.app.state.database
    if database is None:
        raise HTTPException(status_code=503)
    with database.unit_of_work() as session:
        yield session


# Finish the UoW (including a possible commit failure) before sending HTTP 200.
CatalogSession = Annotated[Session, Depends(catalog_session, scope="function")]


@router.get("/equipment-models", response_model=EquipmentModelsPage)
def equipment_models(
    page: Annotated[PageParameters, Query()], session: CatalogSession
) -> EquipmentModelsPage:
    return CatalogService(CatalogRepository(session)).equipment_models(page)


@router.get("/catalog/items", response_model=CatalogPage)
def catalog_items(
    query: Annotated[CatalogParameters, Query()], session: CatalogSession
) -> CatalogPage:
    return CatalogService(CatalogRepository(session)).items(query)


@router.get(
    "/catalog/items/{id}",
    response_model=CatalogItem,
    responses={404: {"model": ErrorEnvelope}},
)
def catalog_item(
    id: UUIDValue,
    session: CatalogSession,
    model_id: UUIDValue | None = None,
) -> CatalogItem:
    try:
        return CatalogService(CatalogRepository(session)).item(id, model_id)
    except CatalogNotFound:
        raise HTTPException(status_code=404) from None


def image_pipeline() -> ImagePipeline:
    return ImagePipeline.from_environment()


def _if_none_match_matches(values: list[str], etag: str) -> bool:
    """Evaluate RFC 9110 §13.1.2 If-None-Match tags within a bounded header budget."""
    if not values or sum(len(value) for value in values) > 1024:
        return False
    for header_value in values:
        idx = 0
        length = len(header_value)
        while idx < length:
            while idx < length and header_value[idx] in " \t,":
                idx += 1
            if idx >= length:
                break
            if header_value[idx] == "*":
                end = idx + 1
                while end < length and header_value[end] in " \t":
                    end += 1
                if end == length or header_value[end] == ",":
                    return True
                while end < length and header_value[end] != ",":
                    end += 1
                idx = end
                continue
            if header_value.startswith("W/", idx):
                idx += 2
            if idx >= length or header_value[idx] != '"':
                while idx < length and header_value[idx] != ",":
                    idx += 1
                continue
            close = header_value.find('"', idx + 1)
            if close == -1:
                break
            candidate = header_value[idx : close + 1]
            idx = close + 1
            while idx < length and header_value[idx] in " \t":
                idx += 1
            if (idx == length or header_value[idx] == ",") and candidate == etag:
                return True
            while idx < length and header_value[idx] != ",":
                idx += 1
    return False


@router.get(
    "/catalog/items/{id}/image/{image_key}",
    response_class=Response,
    responses={
        200: {
            "content": {"image/jpeg": {}, "image/png": {}},
            "headers": {
                "ETag": {
                    "description": "Strong SHA-256 entity tag of verified image bytes.",
                    "schema": {"type": "string"},
                },
                "Cache-Control": {
                    "description": "Requires revalidation before cached reuse.",
                    "schema": {"type": "string", "example": "no-cache"},
                },
            },
        },
        304: {
            "description": "Verified image unchanged; access and integrity valid.",
            "headers": {
                "ETag": {
                    "description": "Strong SHA-256 entity tag of verified image bytes.",
                    "schema": {"type": "string"},
                },
                "Cache-Control": {
                    "description": "Requires revalidation before cached reuse.",
                    "schema": {"type": "string", "example": "no-cache"},
                },
            },
        },
        404: {"model": ErrorEnvelope},
        503: {
            "model": ErrorEnvelope,
            "headers": {
                "Retry-After": {
                    "description": "Retry delay after image admission expires.",
                    "schema": {"type": "integer", "example": 5},
                },
            },
        },
    },
)
def catalog_image(
    id: UUIDValue,
    image_key: str,
    request: Request,
    pipeline: Annotated[ImagePipeline, Depends(image_pipeline)],
) -> Response:
    database: Database | None = request.app.state.database
    if database is None:
        raise HTTPException(status_code=503)

    def current() -> bool:
        with database.unit_of_work() as session:
            return (
                session.scalar(
                    _CURRENT_IMAGE,
                    {"check_id": id, "check_key": image_key},
                )
                is not None
            )

    try:
        valid_key(image_key)
        if not current():
            raise FileRejected("IMAGE_NOT_FOUND")
        with pipeline.prepare(image_key) as (metadata, descriptor):
            etag = f'"{metadata.checksum_sha256}"'
            not_modified = _if_none_match_matches(
                request.headers.getlist("if-none-match"), etag
            )
            data: bytes | None
            if not_modified:
                data = None
            else:
                os.lseek(descriptor, 0, os.SEEK_SET)
                with os.fdopen(os.dup(descriptor), "rb") as snapshot:
                    data = snapshot.read(metadata.size_bytes + 1)
                if len(data) != metadata.size_bytes or (
                    hashlib.sha256(data).hexdigest() != metadata.checksum_sha256
                ):
                    raise FileRejected("FILE_CHANGED")
        # READ COMMITTED recheck after storage/integrity work, with no locks that
        # could delay removal/replacement/archive. Never return 304 for revoked items.
        if not current():
            raise FileRejected("IMAGE_NOT_FOUND")
    except (FileRejected, OSError) as exc:
        req_id = getattr(request.state, "request_id", None)
        emit(
            "FILE_ERROR",
            endpoint="catalog",
            reason=safe_file_reason(exc),
            **({"request_id": str(req_id)} if req_id is not None else {}),
        )
        if isinstance(exc, FileRejected) and exc.code == "PIPELINE_BUSY" and current():
            response = error_response(
                request, 503, "SERVICE_UNAVAILABLE", "Service temporarily unavailable"
            )
            response.headers["Retry-After"] = "5"
            response.headers["Cache-Control"] = "no-store"
            return response
        raise HTTPException(404) from None
    if data is None:
        return Response(
            status_code=304,
            headers={
                "ETag": etag,
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )
    return Response(
        data,
        media_type=metadata.mime,
        headers={
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-cache",
            "ETag": etag,
        },
    )
