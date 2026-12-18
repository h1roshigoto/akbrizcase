"""Unit tests for grounded LLM envelope, citation bounds, and tamper projection."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import Request

from app.core.db import Database
from app.modules.chat.commercial_reply import (
    CARD_GUIDANCE,
    POLITE_HANDOFF,
    public_answer,
)
from app.modules.chat.diagnosis import HANDOFF_TEXT, DiagnosisState
from app.modules.chat.grounded_chat import (
    PreparedGroundedContext,
    _query_tokens,
    _sanitize_answer_text,
    run_grounded_llm,
)
from app.modules.chat.message_state import (
    GroundedMeta,
    ResponseEnvelope,
    StateAfter,
    grounded_digest,
)
from app.modules.chat.projection import ChatReplyProjector
from app.modules.chat.router import resolve_llm_client
from app.modules.llm import (
    GroundedAnswer,
    LLMError,
    LLMSettings,
    PostgresBudgetLedger,
    TokenUsage,
)
from app.modules.llm.schemas import GroundedCatalogItem, GroundedFragment
from app.schemas.chat import ChatReply
from app.schemas.sources import SourceRef


def test_chat_binds_provider_to_shared_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("RELEASE_CONFIG_FILE", raising=False)
    monkeypatch.setattr(
        LLMSettings, "from_environment", lambda: LLMSettings(auth_key="synthetic-key")
    )
    database = MagicMock(spec=Database)
    request = Request({"type": "http", "app": SimpleNamespace(state=SimpleNamespace())})
    client = resolve_llm_client(request, database)
    assert client is not None
    assert isinstance(client.ledger, PostgresBudgetLedger)
    assert client.ledger.database is database
    assert resolve_llm_client(request, database) is client


@pytest.mark.parametrize("profile", ["test", "staging"])
def test_synthetic_profile_blocks_environment_provider(
    monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    monkeypatch.setenv("APP_ENV", profile)
    monkeypatch.setenv("LLM_ENABLED", "true")

    def unexpected_settings() -> None:
        pytest.fail("Synthetic profile must not load provider credentials")

    monkeypatch.setattr(LLMSettings, "from_environment", unexpected_settings)
    request = Request({"type": "http", "app": SimpleNamespace(state=SimpleNamespace())})
    assert resolve_llm_client(request, MagicMock(spec=Database)) is None


def _fake_client(answer: GroundedAnswer | Exception, model: str = "GigaChat-2") -> Any:
    def generate(req: object) -> tuple[GroundedAnswer, TokenUsage]:
        if isinstance(answer, Exception):
            raise answer
        return answer, TokenUsage(
            prompt_tokens=10, completion_tokens=5, total_tokens=15
        )

    return SimpleNamespace(
        settings=SimpleNamespace(model=model),
        generate_grounded=generate,
    )


def test_grounded_digest_and_run_grounded_llm_bounds() -> None:
    sec_id = uuid4()
    item_id = uuid4()
    other_id = uuid4()
    ctx = PreparedGroundedContext(
        mode="knowledge",
        question="Как подключить датчик?",
        fragments=[GroundedFragment(section_id=sec_id, title="Doc", text="Текст")],
        items=[
            GroundedCatalogItem(
                item_id=item_id,
                sku="SKU-1",
                name="Датчик",
                price_label="4500.00 RUB",
            )
        ],
        allowed_section_ids=frozenset({sec_id}),
        allowed_item_ids=frozenset({item_id}),
    )

    # 1. Valid grounded response preserves answer & cited IDs
    ok = run_grounded_llm(
        _fake_client(
            GroundedAnswer(
                answer="Подключите по инструкции.",
                cited_section_ids=[sec_id],
                cited_item_ids=[],
                needs_handoff=False,
            )
        ),
        ctx,
    )
    assert ok is not None
    assert ok.answer == "Подключите по инструкции."
    assert ok.cited_section_ids == [sec_id]

    # 1b. Purely conversational reply without citations is allowed
    greeting = run_grounded_llm(
        _fake_client(
            GroundedAnswer(
                answer="Здравствуйте! Чем помочь по МТД-КА?",
                cited_section_ids=[],
                cited_item_ids=[],
                needs_handoff=False,
            )
        ),
        ctx,
    )
    assert greeting is not None
    assert greeting.answer == "Здравствуйте! Чем помочь по МТД-КА?"
    assert greeting.cited_section_ids == []
    assert greeting.needs_handoff is False

    # 2. Provider LLMError falls back to None
    assert run_grounded_llm(_fake_client(LLMError("LLM_TIMEOUT")), ctx) is None

    # 3. Model handoff passes through polite answer
    handoff = run_grounded_llm(
        _fake_client(
            GroundedAnswer(
                answer="По этому вопросу лучше подключить инженера.",
                cited_section_ids=[],
                cited_item_ids=[],
                needs_handoff=True,
            )
        ),
        ctx,
    )
    assert handoff is not None
    assert handoff.needs_handoff is True
    assert handoff.answer == "По этому вопросу лучше подключить инженера."

    # 4. Invented section_id / item_id / excessive citations rejected
    for bad_answer in (
        GroundedAnswer(
            answer="Поддельный источник",
            cited_section_ids=[other_id],
            cited_item_ids=[],
            needs_handoff=False,
        ),
        GroundedAnswer(
            answer="Поддельный товар",
            cited_section_ids=[sec_id],
            cited_item_ids=[other_id],
            needs_handoff=False,
        ),
    ):
        assert run_grounded_llm(_fake_client(bad_answer), ctx) is None


def test_projector_rejects_tampered_grounded_envelope() -> None:
    sec_id = uuid4()
    doc_id = uuid4()
    ver_id = uuid4()
    src = SourceRef(
        section_id=sec_id,
        document_id=doc_id,
        document_version_id=ver_id,
        title="РЭ",
        section="Раздел 1",
        page_from=1,
        page_to=2,
        url=f"/api/v1/documents/{doc_id}/versions/{ver_id}/file",
    )
    orig_text = "Проверенный ответ"
    digest = grounded_digest("knowledge", orig_text, [sec_id], [])
    tampered_reply = ChatReply(
        mode="knowledge",
        text="Подменённый текст",
        buttons=[],
        sources=[src],
        items=[],
        actions=[],
        resolution="results",
    )
    state = DiagnosisState(mode="knowledge")
    envelope = ResponseEnvelope(
        format_version=1,
        reply=tampered_reply,
        state_after=StateAfter(
            mode=state.mode,
            tree_id=None,
            current_node_key=None,
            outcome=None,
            transitions=0,
            state_version=1,
        ),
        llm_grounded=GroundedMeta(model="GigaChat-2", content_digest=digest),
    )

    session = MagicMock()
    projector = ChatReplyProjector(session)
    projected = projector.project(envelope)
    assert projected.resolution == "handoff"
    assert projected.text == HANDOFF_TEXT


def test_projector_rebuilds_grounded_handoff_and_blocks_sources_on_handoff() -> None:
    sec_id = uuid4()
    doc_id = uuid4()
    ver_id = uuid4()
    src = SourceRef(
        section_id=sec_id,
        document_id=doc_id,
        document_version_id=ver_id,
        title="РЭ",
        section="Раздел 1",
        page_from=1,
        page_to=2,
        url=f"/api/v1/documents/{doc_id}/versions/{ver_id}/file",
    )
    state = DiagnosisState(mode="knowledge")
    polite = "В документации МТД-КА нет данных по этому вопросу, передаю специалисту."
    valid_handoff = ResponseEnvelope(
        format_version=1,
        reply=ChatReply(
            mode="knowledge",
            text=polite,
            buttons=[],
            sources=[],
            items=[],
            actions=[],
            resolution="handoff",
        ),
        state_after=StateAfter(
            mode=state.mode,
            tree_id=None,
            current_node_key=None,
            outcome=None,
            transitions=0,
            state_version=1,
        ),
        llm_grounded=GroundedMeta(
            model="GigaChat-2",
            content_digest=grounded_digest("knowledge", polite, [], []),
        ),
    )
    projector = ChatReplyProjector(MagicMock())
    projected = projector.project(valid_handoff)
    assert projected.resolution == "handoff"
    assert projected.text == POLITE_HANDOFF
    assert projected.text != polite
    assert projected.actions and projected.actions[0].type == "contact_specialist"

    poisoned_handoff = ResponseEnvelope(
        format_version=1,
        reply=ChatReply(
            mode="knowledge",
            text=polite,
            buttons=[],
            sources=[src],
            items=[],
            actions=[],
            resolution="handoff",
        ),
        state_after=valid_handoff.state_after,
        llm_grounded=GroundedMeta(
            model="GigaChat-2",
            content_digest=grounded_digest("knowledge", polite, [sec_id], []),
        ),
    )
    rejected = projector.project(poisoned_handoff)
    assert rejected.resolution == "handoff"
    assert rejected.text == HANDOFF_TEXT


def test_sanitize_answer_text_and_query_tokens() -> None:
    uid1 = "dc36596b-1b4c-43e1-99c3-290897742600"
    uid2 = "4688e4c5-1f94-408e-9625-e77d1bddae8d"
    raw = (
        f"1. **Кабель D-SUB** ({uid1} — 13000.00 RUB).\n"
        f'Цитируемые фрагменты: ["{uid1}", "{uid2}"]\n'
        f"2. Выезд специалиста 7000.00 RUB ({uid2}).\n"
        f"3. Плата [{uid1}]\n\n"
        "Использованные фрагменты документов:\n"
        "Источники документов: [1]"
    )
    cleaned = _sanitize_answer_text(raw)
    assert cleaned == (
        "1. Кабель D-SUB (13000.00 RUB).\n2. Выезд специалиста 7000.00 RUB.\n3. Плата"
    )
    assert uid1 not in cleaned and uid2 not in cleaned

    sec_id = uuid4()
    ctx = PreparedGroundedContext(
        mode="knowledge",
        question="Какие запчасти есть?",
        fragments=[GroundedFragment(section_id=sec_id, title="Doc", text="Текст")],
        items=[],
        allowed_section_ids=frozenset({sec_id}),
        allowed_item_ids=frozenset(),
    )
    cand = run_grounded_llm(
        _fake_client(
            GroundedAnswer(
                answer=f"Подойдёт плата ({sec_id}).",
                cited_section_ids=[sec_id],
                cited_item_ids=[],
                needs_handoff=False,
            )
        ),
        ctx,
    )
    assert cand is not None
    assert cand.answer == "Подойдёт плата."
    assert (
        run_grounded_llm(
            _fake_client(
                GroundedAnswer(
                    answer=str(sec_id),
                    cited_section_ids=[sec_id],
                    cited_item_ids=[],
                    needs_handoff=False,
                )
            ),
            ctx,
        )
        is None
    )

    tokens = _query_tokens("не работают лампочки на мтдка01")
    assert "мтд-ка-01" in tokens
    assert "индикатор" in tokens


def test_commercial_claims_cannot_override_cards_or_survive_without_them() -> None:
    for claim in (
        "Стоимость 100 руб.",
        "Есть в наличии.",
        "Подходит для всех моделей.",
        "Артикул SKU-123.",
        "Совместимо с МТД-КА.",
        "Предлагаю за 123₽.",
        "Отправим завтра за 5000",
        "Этот модуль работает со всеми моделями",
        "Осталось три штуки",
    ):
        assert public_answer("knowledge", claim, excerpts=[], has_items=False) is None
        assert (
            public_answer("knowledge", claim, excerpts=[], has_items=True)
            == CARD_GUIDANCE
        )
        assert (
            public_answer("commerce", claim, excerpts=[], has_items=True)
            == CARD_GUIDANCE
        )
    assert (
        public_answer("commerce", "Любая позиция", excerpts=[], has_items=False) is None
    )
    excerpt = "Стоит проверить кабель. Центральная зона."
    text = public_answer(
        "knowledge", "Отправим завтра за 5000", excerpts=[excerpt], has_items=False
    )
    assert text and excerpt in text and "5000" not in text
