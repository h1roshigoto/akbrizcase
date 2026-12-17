"""ACL-before-rank/count/page, exact saved excerpts and revalidated sources."""

from functools import lru_cache
from typing import Any
from uuid import UUID

from sqlalchemy import Select, bindparam, case, func, select, true
from sqlalchemy.orm import Session

from app.modules.kb.access import PUBLIC_VIEWER, Viewer, accessible_version
from app.modules.kb.models import Document, DocumentSection, DocumentVersion
from app.schemas.documents import DocumentPage, DocumentQuery, PublishedDocument
from app.schemas.sources import KnowledgeHit, KnowledgePage, KnowledgeQuery, SourceRef

EXCERPT_CHARACTERS = 600
PREVIOUS_EDITION = " (предыдущая редакция)"


@lru_cache(maxsize=1)
def _public_sources_statement() -> Select[Any]:
    # SQL shape only: every execution rechecks all predicates in its own snapshot.
    return _sources_statement(PUBLIC_VIEWER)


def _sources_statement(viewer: Viewer) -> Select[Any]:
    return (
        select(
            DocumentSection.id.label("section_id"),
            Document.id.label("document_id"),
            DocumentVersion.id.label("document_version_id"),
            case(
                (
                    DocumentVersion.status == "retired",
                    func.substr(Document.title, 1, 200 - len(PREVIOUS_EDITION))
                    + PREVIOUS_EDITION,
                ),
                else_=Document.title,
            ).label("title"),
            DocumentSection.title.label("section"),
            DocumentSection.page_from,
            DocumentSection.page_to,
        )
        .select_from(DocumentSection)
        .join(
            DocumentVersion, DocumentVersion.id == DocumentSection.document_version_id
        )
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentSection.id.in_(bindparam("source_ids", expanding=True)),
            DocumentSection.assistant_allowed.is_(True),
            accessible_version(viewer, exact=True),
        )
    )


class SourceNotFound(Exception):
    pass


def file_url(document_id: UUID, version_id: UUID) -> str:
    return f"/api/v1/documents/{document_id}/versions/{version_id}/file"


def source_ref(
    document: Document, version: DocumentVersion, section: DocumentSection
) -> SourceRef:
    title = document.title
    if version.status == "retired":
        title = title[: 200 - len(PREVIOUS_EDITION)] + PREVIOUS_EDITION
    return SourceRef(
        section_id=section.id,
        document_id=document.id,
        document_version_id=version.id,
        title=title,
        section=section.title,
        page_from=section.page_from,
        page_to=section.page_to,
        url=file_url(document.id, version.id),
    )


class KnowledgeReadService:
    def __init__(self, session: Session, viewer: Viewer) -> None:
        self.session = session
        self.viewer = viewer

    def search(self, query: KnowledgeQuery) -> KnowledgePage:
        if not query.q.strip():
            return KnowledgePage(
                items=[], total=0, limit=query.limit, offset=query.offset
            )
        tsquery = func.websearch_to_tsquery("russian", query.q)
        # MATERIALIZED is a ranking fence: no ts_rank_cd receives a hidden row.
        # The stored vector's @@ predicate remains inside for GIN eligibility.
        allowed = (
            select(
                DocumentSection.id.label("section_id"),
                Document.id.label("document_id"),
                DocumentVersion.id.label("document_version_id"),
                Document.title.label("title"),
                DocumentSection.title.label("section"),
                DocumentSection.page_from,
                DocumentSection.page_to,
                func.substr(DocumentSection.text, 1, EXCERPT_CHARACTERS).label(
                    "excerpt"
                ),
                DocumentSection.search_vector,
            )
            .select_from(DocumentSection)
            .join(
                DocumentVersion,
                DocumentVersion.id == DocumentSection.document_version_id,
            )
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                accessible_version(self.viewer),
                # Knowledge is assistant content for both viewers. Staff file
                # and document reads may still access the full approved file.
                DocumentSection.assistant_allowed.is_(True),
                DocumentSection.search_vector.op("@@")(tsquery),
            )
            .cte("allowed_matches")
            .prefix_with("MATERIALIZED")
        )
        rank = func.ts_rank_cd(allowed.c.search_vector, tsquery).label("rank")
        page = (
            select(*[c for c in allowed.c if c.key != "search_vector"], rank)
            .order_by(rank.desc(), allowed.c.section_id)
            .limit(query.limit)
            .offset(query.offset)
            .cte("page")
        )
        total = select(func.count().label("total")).select_from(allowed).cte("total")
        # One PostgreSQL statement/snapshot even for an empty or past-end page.
        rows = (
            self.session.execute(
                select(total.c.total, page)
                .select_from(total.outerjoin(page, true()))
                .order_by(page.c.rank.desc(), page.c.section_id)
            )
            .mappings()
            .all()
        )
        items = [
            KnowledgeHit(
                excerpt=row["excerpt"],
                source=SourceRef(
                    **{key: row[key] for key in SourceRef.model_fields if key != "url"},
                    url=file_url(row["document_id"], row["document_version_id"]),
                ),
            )
            for row in rows
            if row["section_id"] is not None
        ]
        return KnowledgePage(
            items=items, total=rows[0]["total"], limit=query.limit, offset=query.offset
        )

    def documents(self, query: DocumentQuery) -> DocumentPage:
        allowed = (
            select(
                Document.id,
                Document.code,
                Document.title,
                Document.kind,
                Document.visibility,
                DocumentVersion.id.label("document_version_id"),
                DocumentVersion.version,
            )
            .join(DocumentVersion, DocumentVersion.document_id == Document.id)
            .where(accessible_version(self.viewer))
        )
        if query.kind is not None:
            allowed = allowed.where(Document.kind == query.kind)
        permitted = allowed.cte("allowed_documents").prefix_with("MATERIALIZED")
        page = (
            select(permitted)
            .order_by(permitted.c.title, permitted.c.id)
            .limit(query.limit)
            .offset(query.offset)
            .cte("page")
        )
        total = select(func.count().label("total")).select_from(permitted).cte("total")
        rows = (
            self.session.execute(
                select(total.c.total, page)
                .select_from(total.outerjoin(page, true()))
                .order_by(page.c.title, page.c.id)
            )
            .mappings()
            .all()
        )
        return DocumentPage(
            items=[
                PublishedDocument(
                    **{
                        key: row[key]
                        for key in PublishedDocument.model_fields
                        if key != "url"
                    },
                    url=file_url(row["id"], row["document_version_id"]),
                )
                for row in rows
                if row["id"] is not None
            ],
            total=rows[0]["total"],
            limit=query.limit,
            offset=query.offset,
        )

    def get_source(self, section_id: UUID) -> SourceRef:
        return source_ref(*self._source_row(section_id))

    def get_sources(self, section_ids: tuple[UUID, ...]) -> list[SourceRef]:
        """One consistent metadata/ACL read, preserving requested order.

        No ORM identities, section text, search vectors or credentials are cached.
        Missing even one dependency fails the entire technical reply closed.
        """
        if not section_ids:
            return []
        statement = (
            _public_sources_statement()
            if self.viewer == PUBLIC_VIEWER
            else _sources_statement(self.viewer)
        )
        rows = self.session.execute(statement, {"source_ids": section_ids}).mappings()
        sources = {
            row["section_id"]: SourceRef(
                **row, url=file_url(row["document_id"], row["document_version_id"])
            )
            for row in rows
        }
        if any(identifier not in sources for identifier in section_ids):
            raise SourceNotFound
        return [sources[identifier] for identifier in section_ids]

    def get_excerpt(self, section_id: UUID) -> KnowledgeHit:
        """Exact approved edition with current ACL, metadata and verbatim text.

        This is not a search; retired editions retain the exact-read contract.
        """
        row = self._source_row(section_id)
        return KnowledgeHit(
            source=source_ref(*row), excerpt=row[2].text[:EXCERPT_CHARACTERS]
        )

    def get_grounded_excerpt(self, section_id: UUID) -> KnowledgeHit:
        """Only currently published public evidence may support a grounded reply."""
        row = self._source_row(section_id, grounded=True)
        return KnowledgeHit(
            source=source_ref(*row), excerpt=row[2].text[:EXCERPT_CHARACTERS]
        )

    def _source_row(
        self, section_id: UUID, *, grounded: bool = False
    ) -> tuple[Document, DocumentVersion, DocumentSection]:
        row = self.session.execute(
            select(Document, DocumentVersion, DocumentSection)
            .select_from(DocumentSection)
            .join(
                DocumentVersion,
                DocumentVersion.id == DocumentSection.document_version_id,
            )
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                DocumentSection.id == section_id,
                DocumentSection.assistant_allowed.is_(True),
                accessible_version(PUBLIC_VIEWER)
                if grounded
                else accessible_version(self.viewer, exact=True),
            )
            .execution_options(populate_existing=True)
        ).one_or_none()
        if row is None:
            raise SourceNotFound
        return row[0], row[1], row[2]

    def exact_version(self, document_id: UUID, version_id: UUID) -> DocumentVersion:
        row = self.session.scalar(
            select(DocumentVersion)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                Document.id == document_id,
                DocumentVersion.id == version_id,
                accessible_version(self.viewer, exact=True),
            )
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise SourceNotFound
        return row

    def assistant_sections(
        self,
        *,
        section_ids: list[UUID] | None = None,
        limit: int = 12,
    ) -> list[tuple[UUID, str, str]]:
        """Read full published public section bodies for grounded LLM context."""
        if section_ids is not None and not section_ids:
            return []
        stmt = (
            select(
                DocumentSection.id.label("section_id"),
                Document.title.label("doc_title"),
                DocumentSection.title.label("section_title"),
                DocumentSection.text.label("text"),
            )
            .select_from(DocumentSection)
            .join(
                DocumentVersion,
                DocumentVersion.id == DocumentSection.document_version_id,
            )
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                accessible_version(PUBLIC_VIEWER),
                DocumentSection.assistant_allowed.is_(True),
            )
        )
        if section_ids is not None:
            stmt = stmt.where(DocumentSection.id.in_(section_ids))
            rows = {
                row["section_id"]: row
                for row in self.session.execute(stmt).mappings().all()
            }
            ordered = [rows[sid] for sid in section_ids if sid in rows][:limit]
        else:
            stmt = stmt.order_by(
                Document.title,
                DocumentSection.page_from.asc().nullslast(),
                DocumentSection.section_key,
                DocumentSection.id,
            ).limit(limit)
            ordered = list(self.session.execute(stmt).mappings().all())
        return [
            (
                row["section_id"],
                f"{row['doc_title']}: {row['section_title']}"[:300],
                str(row["text"])[:8000],
            )
            for row in ordered
            if str(row["text"]).strip()
            and f"{row['doc_title']}: {row['section_title']}".strip()
        ]
