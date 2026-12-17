"""Three-phase grounded LLM chat orchestration without holding DB locks."""

import hashlib
import re
from dataclasses import dataclass, field
from typing import cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_types import utc_now
from app.core.rate_limits import RateLimited, check_limit
from app.modules.catalog.repository import CatalogRepository
from app.modules.catalog.service import CatalogNotFound, CatalogService
from app.modules.chat.access import ChatExpired, ChatNotFound, require_owner
from app.modules.chat.actions import ActionRejected, ActionValidator
from app.modules.chat.diagnosis import HANDOFF_TEXT, DiagnosisState
from app.modules.chat.handoff import support_handoff
from app.modules.chat.message_request import minimized_input
from app.modules.chat.message_state import GroundedMeta, grounded_digest
from app.modules.chat.mode_router import (
    ModeRouter,
    RouterResult,
    catalog_card,
    mode_buttons,
)
from app.modules.chat.models import ChatMessage
from app.modules.kb.access import PUBLIC_VIEWER
from app.modules.kb.read_service import KnowledgeReadService, SourceNotFound
from app.modules.llm import (
    ConversationTurn,
    GigaChatClient,
    GroundedCatalogItem,
    GroundedFragment,
    GroundedRequest,
    LLMError,
)
from app.modules.orders.service import OrderRejected, collection_gate
from app.schemas.catalog import CatalogCard, CatalogQuery
from app.schemas.chat import (
    ChatAction,
    ChatMessageCreate,
    ChatMode,
    ChatReply,
    CommercialFormPayload,
    OpenDocumentAction,
    OpenItemAction,
    OpenItemPayload,
    OpenRequestFormAction,
    SuggestedItem,
    TextInput,
)
from app.schemas.sources import KnowledgeQuery, SourceRef


@dataclass(frozen=True)
class PreparedGroundedContext:
    mode: ChatMode
    question: str
    fragments: list[GroundedFragment]
    items: list[GroundedCatalogItem]
    allowed_section_ids: frozenset[UUID]
    allowed_item_ids: frozenset[UUID]
    history: list[ConversationTurn] = field(default_factory=list)


_UUID_HEX = (
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
    r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_UUID_BRACKETED_RE = re.compile(rf"\s*[\(\[]\s*{_UUID_HEX}\s*[\)\]]")
_UUID_OPENING_RE = re.compile(rf"([\(\[])\s*{_UUID_HEX}\s*(?:[-—:,]\s*)?")
_UUID_BARE_RE = re.compile(rf"(?:\s*[-—:,])?\s*\b{_UUID_HEX}\b")
_EMPTY_PARENS_RE = re.compile(r"\(\s*\)|\[\s*\]")
_CITED_FRAGMENT_LINE_RE = re.compile(
    r"^\s*(?:Цитируем(?:ый|ые)\s+фрагмент(?:ы)?"
    r"|Использованн(?:ый|ые)\s+(?:фрагмент(?:ы)?|источник(?:и)?)"
    r"(?:\s+документов)?"
    r"|Источники(?:\s+документов)?)"
    r"\s*:.*$",
    re.IGNORECASE,
)
_MULTISPACE_RE = re.compile(r"[ \t]{2,}")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,!?;:])")

_TOKEN_RE = re.compile(r"[а-яёa-z0-9-]{3,}")
_STOPWORDS = frozenset(
    {
        "как",
        "что",
        "это",
        "при",
        "для",
        "или",
        "если",
        "где",
        "чем",
        "кто",
        "подскажите",
        "скажите",
        "объясни",
        "объясните",
        "почему",
        "можно",
        "нужно",
        "нужен",
        "нужна",
        "нужны",
        "привет",
        "здравствуйте",
        "помоги",
        "помогите",
        "какие",
        "какой",
        "какая",
        "может",
        "могут",
        "есть",
        "бывает",
        "делать",
        "делаешь",
        "дела",
        "наш",
        "наша",
        "наши",
        "нас",
        "вам",
        "нам",
        "перестал",
        "постоянно",
        "подробнее",
        "расскажи",
        "расскажите",
        "спасибо",
        "понятно",
    }
)


def _query_tokens(question: str) -> list[str]:
    lowered = question.lower()
    expanded: list[str] = []
    if re.search(r"мтд[\s-]?ка[\s-]?0?1\b", lowered):
        expanded.append("мтд-ка-01")
    if re.search(r"мтд[\s-]?ка[\s-]?18\b", lowered):
        expanded.append("мтд-ка-18")

    raw = list(dict.fromkeys(_TOKEN_RE.findall(lowered)))
    filtered = [tok for tok in raw if tok not in _STOPWORDS]
    tokens = list(dict.fromkeys([*expanded, *(filtered or raw)]))

    extra: list[str] = []
    for tok in tokens:
        if tok.startswith(("ламп", "огон", "светодиод", "мига", "горит")):
            extra.append("индикатор")
        if tok.startswith(("пищ", "звук", "сирен", "динамик")):
            extra.extend(("динамик", "тревога"))
        if tok.startswith(("включа", "выключа", "розет", "напряж", "питани")):
            extra.append("питание")
    return list(dict.fromkeys([*tokens, *extra]))


def _sanitize_answer_text(text: str) -> str:
    """Strip leaked UUIDs, citation-label artifacts and ** bold markers."""
    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        if _CITED_FRAGMENT_LINE_RE.match(raw_line):
            continue
        line = raw_line.replace("**", "")
        line = _UUID_BRACKETED_RE.sub("", line)
        line = _UUID_OPENING_RE.sub(r"\1", line)
        line = _UUID_BARE_RE.sub("", line)
        line = _EMPTY_PARENS_RE.sub("", line)
        line = re.sub(r"\(\s+", "(", line)
        line = re.sub(r"\s+\)", ")", line)
        line = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", line)
        line = _MULTISPACE_RE.sub(" ", line).strip()
        if line or (cleaned_lines and cleaned_lines[-1] != ""):
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines).strip()


def _recent_history(
    session: Session, session_id: UUID, knowledge: KnowledgeReadService
) -> tuple[list[ConversationTurn], list[UUID]]:
    """Load up to 3 verified text pairs and their still-valid section_ids."""
    rows = list(
        session.scalars(
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.state_version_after.desc())
            .limit(8)
        )
    )
    pairs: list[tuple[ConversationTurn, ConversationTurn, list[UUID]]] = []
    for msg in reversed(rows):
        inp = msg.input if isinstance(msg.input, dict) else None
        resp = msg.response if isinstance(msg.response, dict) else None
        if not inp or inp.get("type") != "text":
            continue
        user_val = inp.get("value")
        if not isinstance(user_val, str) or not user_val.strip():
            continue
        reply = resp.get("reply") if resp else None
        if not isinstance(reply, dict) or reply.get("resolution") not in {
            "results",
            "handoff",
        }:
            continue
        reply_text = reply.get("text")
        if (
            not isinstance(reply_text, str)
            or not reply_text.strip()
            or reply_text == HANDOFF_TEXT
        ):
            continue
        raw_sources = reply.get("sources")
        cited_ids: list[UUID] = []
        valid_sources = True
        if isinstance(raw_sources, list):
            for src in raw_sources:
                raw_sid = src.get("section_id") if isinstance(src, dict) else None
                if isinstance(raw_sid, str):
                    try:
                        cited_ids.append(UUID(raw_sid))
                    except ValueError:
                        valid_sources = False
                        break
        if not valid_sources:
            continue
        if cited_ids:
            try:
                for sid in cited_ids:
                    knowledge.get_grounded_excerpt(sid)
            except SourceNotFound:
                continue
        pairs.append(
            (
                ConversationTurn(role="user", text=user_val.strip()[:800]),
                ConversationTurn(role="assistant", text=reply_text.strip()[:800]),
                cited_ids,
            )
        )
    kept = pairs[-3:]
    turns: list[ConversationTurn] = []
    for user_turn, assistant_turn, _ in kept:
        turns.append(user_turn)
        turns.append(assistant_turn)
    history_section_ids = list(
        dict.fromkeys(sid for _, _, sids in reversed(kept) for sid in sids)
    )
    return turns, history_section_ids


@dataclass(frozen=True)
class GroundedCandidate:
    mode: ChatMode
    model: str
    answer: str
    cited_section_ids: list[UUID]
    cited_item_ids: list[UUID]
    needs_handoff: bool


def _price_label(card: CatalogCard) -> str:
    if card.price_mode == "fixed" and card.price is not None:
        return f"{card.price} {card.currency}"
    return "На заказ"


def prepare_grounded_context(
    session: Session, body: ChatMessageCreate, token: str | None
) -> PreparedGroundedContext | None:
    """Phase 1 short read: load allowed FTS fragments & catalog cards, no locks."""
    if not isinstance(body.input, TextInput):
        return None
    try:
        row = require_owner(session, body.session_id, token, exclusive=False)
    except (ChatNotFound, ChatExpired):
        return None

    if row.mode not in {"knowledge", "commerce"}:
        return None
    previous = session.scalar(
        select(ChatMessage).where(
            ChatMessage.session_id == row.id, ChatMessage.request_id == body.request_id
        )
    )
    if previous is not None:
        return None
    if body.expected_version != row.state_version or row.expires_at <= utc_now():
        return None

    try:
        collection_gate(session)
        check_limit(
            session,
            "message",
            (hashlib.sha256(row.id.bytes).hexdigest(),),
            consume=False,
        )
    except (OrderRejected, RateLimited):
        return None

    question = body.input.value
    if minimized_input(body).get("value") != question:
        return None
    knowledge = KnowledgeReadService(session, PUBLIC_VIEWER)
    catalog = CatalogService(CatalogRepository(session))
    history, history_section_ids = _recent_history(session, row.id, knowledge)
    tokens = _query_tokens(question)

    matched_ids: list[UUID] = [
        hit.source.section_id
        for hit in knowledge.search(KnowledgeQuery(q=question, limit=5)).items
    ]
    if len(matched_ids) < 6 and tokens:
        or_query = " OR ".join(tokens[:10])
        for hit in knowledge.search(KnowledgeQuery(q=or_query, limit=5)).items:
            if hit.source.section_id not in matched_ids:
                matched_ids.append(hit.source.section_id)
    for sid in history_section_ids:
        if sid not in matched_ids:
            matched_ids.append(sid)

    fragments: list[GroundedFragment] = []
    seen_sids: set[UUID] = set()
    for sid, title, body_text in knowledge.assistant_sections(
        section_ids=matched_ids[:6], limit=6
    ):
        if sid not in seen_sids and title.strip() and body_text.strip():
            seen_sids.add(sid)
            fragments.append(
                GroundedFragment(section_id=sid, title=title, text=body_text[:3500])
            )

    if len(fragments) < 12:
        for sid, title, body_text in knowledge.assistant_sections(limit=24):
            if sid not in seen_sids and title.strip() and body_text.strip():
                seen_sids.add(sid)
                fragments.append(
                    GroundedFragment(section_id=sid, title=title, text=body_text[:800])
                )
                if len(fragments) >= 12:
                    break

    cat_items: list[GroundedCatalogItem] = []
    seen_item_ids: set[UUID] = set()

    def _append_catalog(cards: list[CatalogCard]) -> None:
        for card in cards:
            if card.id in seen_item_ids or len(cat_items) >= 12:
                continue
            seen_item_ids.add(card.id)
            cat_items.append(
                GroundedCatalogItem(
                    item_id=card.id,
                    sku=card.sku,
                    name=card.name[:300],
                    price_label=_price_label(card),
                )
            )

    _append_catalog(catalog.items(CatalogQuery(q=question, limit=10)).items)
    if len(cat_items) < 12:
        for tok in tokens[:5]:
            _append_catalog(catalog.items(CatalogQuery(q=tok, limit=5)).items)
            if len(cat_items) >= 12:
                break
    if len(cat_items) < 12:
        _append_catalog(catalog.items(CatalogQuery(limit=12)).items)

    if not fragments and not cat_items:
        return None

    return PreparedGroundedContext(
        mode=cast(ChatMode, row.mode),
        question=question,
        fragments=fragments,
        items=cat_items,
        allowed_section_ids=frozenset(f.section_id for f in fragments),
        allowed_item_ids=frozenset(i.item_id for i in cat_items),
        history=history,
    )


def run_grounded_llm(
    client: GigaChatClient, ctx: PreparedGroundedContext
) -> GroundedCandidate | None:
    """Phase 2 outside DB UoW: invoke GigaChat and enforce citation bounds."""
    try:
        answer, _ = client.generate_grounded(
            GroundedRequest(
                question=ctx.question,
                fragments=ctx.fragments,
                items=ctx.items,
                history=ctx.history,
            )
        )
    except LLMError:
        return None

    clean_answer = _sanitize_answer_text(answer.answer)
    if not clean_answer:
        return None

    if answer.needs_handoff:
        return GroundedCandidate(
            mode=ctx.mode,
            model=client.settings.model,
            answer=clean_answer,
            cited_section_ids=[],
            cited_item_ids=[],
            needs_handoff=True,
        )

    if any(sid not in ctx.allowed_section_ids for sid in answer.cited_section_ids):
        return None
    if any(iid not in ctx.allowed_item_ids for iid in answer.cited_item_ids):
        return None
    if len(answer.cited_section_ids) > 5 or len(answer.cited_item_ids) > 10:
        return None

    return GroundedCandidate(
        mode=ctx.mode,
        model=client.settings.model,
        answer=clean_answer,
        cited_section_ids=answer.cited_section_ids,
        cited_item_ids=answer.cited_item_ids,
        needs_handoff=False,
    )


def materialize_grounded_reply(
    session: Session, state: DiagnosisState, candidate: GroundedCandidate
) -> tuple[RouterResult, GroundedMeta | None]:
    """Phase 3 inside write UoW: live ACL/catalog recheck before committing reply."""
    router = ModeRouter(session)
    if candidate.needs_handoff:
        if candidate.answer:
            reply = ChatReply(
                mode=candidate.mode,
                text=candidate.answer,
                buttons=mode_buttons(),
                sources=[],
                items=[],
                actions=[support_handoff()],
                resolution="handoff",
            )
            meta = GroundedMeta(
                model=candidate.model,
                content_digest=grounded_digest(candidate.mode, reply.text, [], []),
            )
            return RouterResult(state, reply, "llm_handoff"), meta
        return router._handoff(state, "llm_handoff"), None

    knowledge = KnowledgeReadService(session, PUBLIC_VIEWER)
    catalog = CatalogService(CatalogRepository(session))
    actions_validator = ActionValidator(session)

    try:
        sources: list[SourceRef] = []
        doc_actions: list[ChatAction] = []
        for sid in candidate.cited_section_ids:
            hit = knowledge.get_grounded_excerpt(sid)
            sources.append(hit.source)
            doc_actions.append(
                actions_validator.validate(
                    OpenDocumentAction(type="open_document", payload=hit.source)
                )
            )

        cards: list[CatalogCard] = []
        for iid in candidate.cited_item_ids:
            cards.append(catalog_card(catalog.item(iid, None)))

        selected = [SuggestedItem(item_id=c.id, qty=1) for c in cards]
        item_actions: list[ChatAction] = []
        if selected:
            proposed: list[ChatAction] = [
                OpenItemAction(
                    type="open_item", payload=OpenItemPayload(item_id=item.item_id)
                )
                for item in selected
            ]
            proposed.append(
                OpenRequestFormAction(
                    type="open_request_form",
                    payload=CommercialFormPayload(kind="commercial", items=selected),
                )
            )
            item_actions = [
                actions_validator.validate(action, model_id=None) for action in proposed
            ]
    except (SourceNotFound, CatalogNotFound, ActionRejected):
        return router._handoff(state, "source_unavailable"), None

    actions = (
        doc_actions + item_actions + [support_handoff()]
        if candidate.mode == "knowledge"
        else item_actions + doc_actions + [support_handoff()]
    )
    reply = ChatReply(
        mode=candidate.mode,
        text=candidate.answer,
        buttons=mode_buttons(),
        sources=sources,
        items=cards,
        actions=actions,
        resolution="results",
    )
    meta = GroundedMeta(
        model=candidate.model,
        content_digest=grounded_digest(
            candidate.mode,
            reply.text,
            [s.section_id for s in sources],
            [c.id for c in cards],
        ),
    )
    return RouterResult(state, reply, "ok"), meta
