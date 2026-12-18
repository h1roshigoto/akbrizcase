"""DN-09 PostgreSQL 16 security & concurrency acceptance for grounded GigaChat."""

import json
import secrets
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any
from urllib.request import Request
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.pool import QueuePool
from test_catalog_applicability import Corpus, corpus
from test_chat_modes import edition
from test_chat_sessions import ORIGIN, create

from app.core.csrf import StaffSecurity
from app.core.db import Database
from app.main import app
from app.modules.catalog.models import CatalogItem
from app.modules.chat.commercial_reply import CARD_GUIDANCE, POLITE_HANDOFF
from app.modules.chat.diagnosis import HANDOFF_TEXT
from app.modules.chat.grounded_chat import prepare_grounded_context
from app.modules.chat.models import ChatMessage, ChatSession
from app.modules.kb.access import PUBLIC_VIEWER
from app.modules.kb.models import DocumentVersion
from app.modules.kb.read_service import KnowledgeReadService
from app.modules.llm import (
    GigaChatClient,
    GroundedAnswer,
    GroundedRequest,
    InMemoryBudgetLedger,
    LLMError,
    LLMSettings,
    TokenUsage,
)
from app.schemas.chat import ChatMessageCreate
from app.schemas.sources import SourceRef

pytestmark = pytest.mark.integration
URL = "/api/v1/chat/messages"


@pytest.fixture
def llm_db(databases: tuple[Database, Database]) -> Iterator[Database]:
    try:
        yield databases[0]
    finally:
        app.state.llm_client = None
        with databases[0].unit_of_work() as session:
            session.execute(delete(ChatSession))


@pytest.fixture
def llm_client_browser(llm_db: Database) -> Iterator[TestClient]:
    with TestClient(app, client=("192.0.2.1", 50000), base_url=ORIGIN) as client:
        app.state.database = llm_db
        app.state.staff_security = StaffSecurity(
            frozenset({ORIGIN}), secrets.token_hex(32)
        )
        yield client


def _headers(token: str) -> dict[str, str]:
    return {"X-Chat-Token": token}


def _post_text(
    client: TestClient,
    session_id: str,
    token: str,
    text_value: str,
    expected_version: int,
    request_id: UUID | None = None,
) -> Any:
    return client.post(
        URL,
        json={
            "session_id": session_id,
            "request_id": str(request_id or uuid4()),
            "expected_version": expected_version,
            "input": {"type": "text", "value": text_value},
        },
        headers=_headers(token),
    )


def _select_mode(
    client: TestClient, session_id: str, token: str, mode: str, expected_version: int
) -> Any:
    return client.post(
        URL,
        json={
            "session_id": session_id,
            "request_id": str(uuid4()),
            "expected_version": expected_version,
            "input": {"type": "select_mode", "mode": mode},
        },
        headers=_headers(token),
    )


def _make_stub_llm(fn: Any, model: str = "GigaChat-2") -> Any:
    return SimpleNamespace(
        settings=SimpleNamespace(model=model),
        generate_grounded=fn,
    )


def _failing_llm(
    code: str,
) -> Callable[[GroundedRequest], tuple[GroundedAnswer, TokenUsage]]:
    def _fail(_req: GroundedRequest) -> tuple[GroundedAnswer, TokenUsage]:
        raise LLMError(code)

    return _fail


def _search_term() -> str:
    # Opaque token-shaped strings intentionally stay local.
    return "synthetic" + uuid4().hex[:14].translate(
        str.maketrans("0123456789", "ghijklmnop")
    )


def _seed_corpus(db: Database) -> tuple[Corpus, SourceRef, str, str]:
    needle = _search_term()
    with db.unit_of_work() as session:
        c = corpus(session, sku=_search_term().upper())
        src = edition(
            session,
            c.actor,
            content=f"{needle}: тестовый фрагмент по датчику.",
        )
        item = session.get(CatalogItem, c.item)
        assert item is not None
        sku = item.sku
    return c, src, needle, sku


def test_grounded_knowledge_commerce_diagnose_and_zero_db_pool_held(
    llm_client_browser: TestClient,
    llm_db: Database,
) -> None:
    _, _, needle, sku_query = _seed_corpus(llm_db)
    checked_out_during_llm: list[int] = []
    llm_calls: list[str] = []

    def generate(req: GroundedRequest) -> tuple[GroundedAnswer, TokenUsage]:
        assert isinstance(llm_db.engine.pool, QueuePool)
        checked_out_during_llm.append(llm_db.engine.pool.checkedout())
        llm_calls.append(req.question)
        return (
            GroundedAnswer(
                answer=f"Ответ LLM по запросу: {req.question}",
                cited_section_ids=[f.section_id for f in req.fragments[:1]],
                cited_item_ids=[i.item_id for i in req.items[:1]],
                needs_handoff=False,
            ),
            TokenUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )

    app.state.llm_client = _make_stub_llm(generate)

    # 1. Knowledge grounded happy path + idempotency replay
    created = create(llm_client_browser, mode="knowledge")
    sid, tok = created["session_id"], created["session_token"]
    req_id = uuid4()
    resp = _post_text(llm_client_browser, sid, tok, needle, 0, request_id=req_id)
    assert resp.status_code == 200
    body = resp.json()
    assert body["reply"]["mode"] == "knowledge"
    assert body["reply"]["resolution"] == "results"
    assert body["reply"]["text"] == CARD_GUIDANCE
    assert len(body["reply"]["sources"]) == 1
    assert any(a["type"] == "open_document" for a in body["reply"]["actions"])
    assert checked_out_during_llm == [0]

    # Idempotency replay does NOT invoke LLM a second time
    replay = _post_text(llm_client_browser, sid, tok, needle, 0, request_id=req_id)
    assert replay.status_code == 200
    assert replay.json()["message_id"] == body["message_id"]
    assert len(llm_calls) == 1

    # 2. Commerce grounded happy path returns live catalog item + open_item action
    comm = create(llm_client_browser, mode="commerce")
    c_resp = _post_text(
        llm_client_browser, comm["session_id"], comm["session_token"], sku_query, 0
    )
    assert c_resp.status_code == 200
    c_body = c_resp.json()
    assert c_body["reply"]["mode"] == "commerce"
    assert c_body["reply"]["resolution"] == "results"
    assert len(c_body["reply"]["items"]) == 1
    assert any(a["type"] == "open_item" for a in c_body["reply"]["actions"])
    assert checked_out_during_llm == [0, 0]

    # 3. Diagnose mode NEVER calls LLM
    diag = create(llm_client_browser, mode="diagnose")
    d_resp = _post_text(
        llm_client_browser, diag["session_id"], diag["session_token"], needle, 0
    )
    assert d_resp.status_code == 200
    assert len(llm_calls) == 2


@pytest.mark.parametrize(
    "question",
    [
        "Sensor user@example.invalid +1 (202) 555-0101",
        "Sensor user@example.invalid",
        "Sensor +1 (202) 555-0101",
        "Sensor заказ №123",
        "Номер заказа: 123",
        "Статус заявки № АБ-42",
        "Меня зовут Тест Тестов, адрес: ул. Примерная, д. 1",
        "Sensor Bearer synthetic-secret",
        "Sensor 00000000-0000-0000-0000-000000000000",
        "Sensor @synthetic",
        "Sensor https://example.invalid/path",
        "Sensor " + "d" * 64,
    ],
)
def test_contact_bearing_questions_are_ineligible_for_provider_context(
    question: str,
    llm_client_browser: TestClient,
    llm_db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = create(llm_client_browser, mode="knowledge")
    body = ChatMessageCreate.model_validate_json(
        json.dumps(
            {
                "session_id": created["session_id"],
                "request_id": str(uuid4()),
                "expected_version": 0,
                "input": {
                    "type": "text",
                    "value": question,
                },
            }
        )
    )

    def unexpected_search(session: object, viewer: object) -> None:
        pytest.fail("Contact-bearing question entered the provider context")

    monkeypatch.setattr(
        "app.modules.chat.grounded_chat.KnowledgeReadService", unexpected_search
    )
    with llm_db.unit_of_work() as session:
        assert prepare_grounded_context(session, body, created["session_token"]) is None


def test_revocation_during_phase2_and_after_commit_fails_closed(
    llm_client_browser: TestClient,
    llm_db: Database,
) -> None:
    c, src_inflight, needle_inflight, _ = _seed_corpus(llm_db)
    needle_committed = _search_term()
    with llm_db.unit_of_work() as db_session:
        src_committed = edition(
            db_session,
            c.actor,
            content=f"{needle_committed}: второй тестовый фрагмент.",
        )

    created = create(llm_client_browser, mode="knowledge")
    sid, tok = created["session_id"], created["session_token"]

    # 1. Revoke cited version WHILE LLM Phase 2 is in flight -> handoff in Phase 3
    def revoke_in_flight(req: GroundedRequest) -> tuple[GroundedAnswer, TokenUsage]:
        assert req.fragments
        with llm_db.unit_of_work() as db_session:
            db_session.execute(
                update(DocumentVersion)
                .where(DocumentVersion.id == src_inflight.document_version_id)
                .values(status="revoked")
            )
        return (
            GroundedAnswer(
                answer="Устаревший текст после отзыва",
                cited_section_ids=[req.fragments[0].section_id],
                cited_item_ids=[],
                needs_handoff=False,
            ),
            TokenUsage(total_tokens=12),
        )

    app.state.llm_client = _make_stub_llm(revoke_in_flight)
    r1 = _post_text(llm_client_browser, sid, tok, needle_inflight, 0)
    assert r1.status_code == 200
    assert r1.json()["reply"]["resolution"] == "handoff"
    assert r1.json()["reply"]["text"] == HANDOFF_TEXT

    # 2. Commit succeeds, then revoke cited version -> replay & history hide prose
    def ok_generate(req: GroundedRequest) -> tuple[GroundedAnswer, TokenUsage]:
        return (
            GroundedAnswer(
                answer="Сохранённый ответ по документу",
                cited_section_ids=[req.fragments[0].section_id],
                cited_item_ids=[],
                needs_handoff=False,
            ),
            TokenUsage(total_tokens=15),
        )

    app.state.llm_client = _make_stub_llm(ok_generate)
    req_id = uuid4()
    r2 = _post_text(
        llm_client_browser, sid, tok, needle_committed, 1, request_id=req_id
    )
    assert r2.status_code == 200
    assert needle_committed in r2.json()["reply"]["text"]
    assert "Сохранённый ответ" not in r2.json()["reply"]["text"]

    with llm_db.unit_of_work() as db_session:
        db_session.execute(
            update(DocumentVersion)
            .where(DocumentVersion.id == src_committed.document_version_id)
            .values(status="revoked")
        )
    replay = _post_text(
        llm_client_browser, sid, tok, needle_committed, 1, request_id=req_id
    )
    assert replay.status_code == 200
    assert replay.json()["reply"]["resolution"] == "handoff"
    assert replay.json()["reply"]["text"] == HANDOFF_TEXT

    hist = llm_client_browser.get(f"/api/v1/chat/sessions/{sid}", headers=_headers(tok))
    assert hist.status_code == 200
    latest_msg = hist.json()["messages"][0]
    assert latest_msg["reply"]["resolution"] == "handoff"
    assert latest_msg["reply"]["text"] == HANDOFF_TEXT


def test_version_race_and_provider_error_fallback(
    llm_client_browser: TestClient,
    llm_db: Database,
) -> None:
    _, _, needle, _ = _seed_corpus(llm_db)
    created = create(llm_client_browser, mode="knowledge")
    sid, tok = created["session_id"], created["session_token"]

    # 1. Version conflict race during Phase 2 -> 409 STATE_CONFLICT
    def race_during_llm(req: GroundedRequest) -> tuple[GroundedAnswer, TokenUsage]:
        # Concurrent request bumps version from 0 -> 1 before Phase 3 commits
        with ThreadPoolExecutor(max_workers=1) as pool:
            other = pool.submit(
                _select_mode, llm_client_browser, sid, tok, "commerce", 0
            ).result(timeout=10)
            assert other.status_code == 200
        return (
            GroundedAnswer(
                answer="Запоздалый ответ",
                cited_section_ids=[req.fragments[0].section_id],
                cited_item_ids=[],
                needs_handoff=False,
            ),
            TokenUsage(total_tokens=10),
        )

    app.state.llm_client = _make_stub_llm(race_during_llm)
    raced = _post_text(llm_client_browser, sid, tok, needle, 0)
    assert raced.status_code == 409
    assert raced.json()["error"]["code"] == "STATE_CONFLICT"

    # 2. Provider errors fall back cleanly to deterministic FTS results (HTTP 200)
    sw = _select_mode(llm_client_browser, sid, tok, "knowledge", 1)
    assert sw.status_code == 200
    for code in (
        "LLM_TIMEOUT",
        "LLM_RATE_LIMITED",
        "LLM_BUDGET_EXCEEDED",
        "LLM_STORAGE_ERROR",
    ):
        app.state.llm_client = _make_stub_llm(_failing_llm(code))
        ver = llm_client_browser.get(
            f"/api/v1/chat/sessions/{sid}", headers=_headers(tok)
        ).json()["state_version"]
        fb = _post_text(llm_client_browser, sid, tok, needle, ver)
        assert fb.status_code == 200
        assert fb.json()["reply"]["resolution"] == "results"
        assert fb.json()["reply"]["text"].startswith(
            "Цитаты из опубликованных материалов"
        )


def test_follow_up_history_and_revocation_isolation(
    llm_client_browser: TestClient, llm_db: Database
) -> None:
    _, src, needle, _ = _seed_corpus(llm_db)
    calls: list[GroundedRequest] = []

    def reply_for_turn(req: GroundedRequest) -> tuple[GroundedAnswer, TokenUsage]:
        calls.append(req)
        if len(calls) == 1:
            return GroundedAnswer(
                answer="По руководству проверьте питание датчика.",
                cited_section_ids=[src.section_id],
            ), TokenUsage(total_tokens=10)
        return GroundedAnswer(
            answer="После проверки питания осмотрите кабель.",
            cited_section_ids=[src.section_id]
            if any(f.section_id == src.section_id for f in req.fragments)
            else [],
        ), TokenUsage(total_tokens=10)

    app.state.llm_client = _make_stub_llm(reply_for_turn)
    client = llm_client_browser
    owner = create(client, mode="knowledge")
    sid, token = owner["session_id"], owner["session_token"]
    first = _post_text(client, sid, token, needle, 0)
    assert first.status_code == 200
    assert needle in first.json()["reply"]["text"]
    assert _post_text(client, sid, "0" * 64, "Подробнее", 1).status_code == 404

    request_id = uuid4()
    second = _post_text(client, sid, token, "А что проверить дальше?", 1, request_id)
    assert second.status_code == 200
    assert needle in second.json()["reply"]["text"]
    assert "осмотрите кабель" not in second.json()["reply"]["text"]
    assert len(calls) == 2
    assert calls[1].question == "А что проверить дальше?"
    assert "history" not in calls[1].model_dump()
    assert "По руководству проверьте питание" not in calls[1].model_dump_json()
    assert src.section_id in {f.section_id for f in calls[1].fragments}

    with llm_db.unit_of_work() as db_session:
        db_session.execute(
            update(DocumentVersion)
            .where(DocumentVersion.id == src.document_version_id)
            .values(status="revoked")
        )
    replay = _post_text(client, sid, token, "А что проверить дальше?", 1, request_id)
    assert replay.json()["reply"]["text"] == HANDOFF_TEXT

    third = _post_text(client, sid, token, "И что с датчиком?", 2)
    assert third.status_code == 200
    assert len(calls) == 3
    assert "history" not in calls[2].model_dump()
    assert all(f.section_id != src.section_id for f in calls[2].fragments)


def _retire_published(db: Database, src: SourceRef) -> None:
    with db.unit_of_work() as session:
        retired = session.scalar(
            update(DocumentVersion)
            .where(
                DocumentVersion.id == src.document_version_id,
                DocumentVersion.status == "published",
            )
            .values(status="retired")
            .returning(DocumentVersion.id)
        )
        assert retired == src.document_version_id


@pytest.mark.parametrize("grounded", [False, True], ids=["local", "grounded"])
def test_retirement_before_follow_up_and_replay(
    llm_client_browser: TestClient, llm_db: Database, grounded: bool
) -> None:
    _, src, needle, _ = _seed_corpus(llm_db)
    calls: list[GroundedRequest] = []

    def generate(req: GroundedRequest) -> tuple[GroundedAnswer, TokenUsage]:
        calls.append(req)
        cited = (
            [src.section_id]
            if any(f.section_id == src.section_id for f in req.fragments)
            else []
        )
        return GroundedAnswer(
            answer=f"Ответ с опорой на {needle}" if cited else "Общий ответ",
            cited_section_ids=cited,
        ), TokenUsage(total_tokens=10)

    client = llm_client_browser
    owner = create(client, mode="knowledge")
    sid, token = owner["session_id"], owner["session_token"]
    request_id = uuid4()
    provider = _make_stub_llm(generate)
    app.state.llm_client = provider if grounded else None
    first = _post_text(client, sid, token, needle, 0, request_id)
    assert first.status_code == 200 and needle in first.json()["reply"]["text"]
    assert len(calls) == int(grounded)
    if grounded:
        assert any(f.section_id == src.section_id for f in calls[0].fragments)

    _retire_published(llm_db, src)
    with llm_db.unit_of_work() as session:
        exact = KnowledgeReadService(session, PUBLIC_VIEWER).get_excerpt(src.section_id)
        assert exact.source.document_version_id == src.document_version_id
        assert needle in exact.excerpt

    # A local first reply still projects its historical source. A new provider
    # request must reject that same edition independently of replay policy.
    app.state.llm_client = provider
    replay = _post_text(client, sid, token, needle, 0, request_id)
    history = client.get(f"/api/v1/chat/sessions/{sid}", headers=_headers(token))
    assert replay.status_code == history.status_code == 200
    for reply in (replay.json()["reply"], history.json()["messages"][0]["reply"]):
        if grounded:
            assert reply["resolution"] == "handoff" and reply["text"] == HANDOFF_TEXT
            assert not reply["sources"]
        else:
            assert needle in reply["text"]
            assert reply["sources"][0]["section_id"] == str(src.section_id)

    follow_up = _post_text(client, sid, token, "Подробнее", 1)
    assert follow_up.status_code == 200
    assert len(calls) == int(grounded) + 1
    assert "history" not in calls[-1].model_dump()
    assert all(f.section_id != src.section_id for f in calls[-1].fragments)
    assert needle not in follow_up.text


def test_retirement_during_provider_call_prevents_grounded_commit(
    llm_client_browser: TestClient, llm_db: Database
) -> None:
    _, src, needle, _ = _seed_corpus(llm_db)

    def retire_in_flight(req: GroundedRequest) -> tuple[GroundedAnswer, TokenUsage]:
        assert any(f.section_id == src.section_id for f in req.fragments)
        _retire_published(llm_db, src)
        return GroundedAnswer(
            answer="Synthetic", cited_section_ids=[src.section_id]
        ), TokenUsage(total_tokens=10)

    app.state.llm_client = _make_stub_llm(retire_in_flight)
    owner = create(llm_client_browser, mode="knowledge")
    sid, token = owner["session_id"], owner["session_token"]
    request_id = uuid4()
    result = _post_text(llm_client_browser, sid, token, needle, 0, request_id)
    assert result.status_code == 200
    assert result.json()["reply"]["text"] == HANDOFF_TEXT
    # Projection alone could hide a stale reply already written in phase 3.
    with llm_db.unit_of_work() as session:
        saved = session.scalar(
            select(ChatMessage.response).where(
                ChatMessage.session_id == UUID(sid),
                ChatMessage.request_id == request_id,
            )
        )
        assert saved is not None and saved["llm_grounded"] is None
        assert needle not in json.dumps(saved)


def test_grounded_commerce_refreshes_prices_during_generation_and_replay(
    llm_client_browser: TestClient, llm_db: Database
) -> None:
    corpus_row, _, _, sku = _seed_corpus(llm_db)
    calls = 0

    def change_price(value: int) -> None:
        with llm_db.unit_of_work() as db_session:
            db_session.execute(
                update(CatalogItem)
                .where(CatalogItem.id == corpus_row.item)
                .values(
                    price_mode="fixed", price=value, revision=CatalogItem.revision + 1
                )
            )

    def generate(req: GroundedRequest) -> tuple[GroundedAnswer, TokenUsage]:
        nonlocal calls
        calls += 1
        assert any(item.item_id == corpus_row.item for item in req.items)
        change_price(210)
        return GroundedAnswer(
            answer="Цена 100 ₽. Есть в наличии, подходит для всех моделей.",
            cited_item_ids=[corpus_row.item],
        ), TokenUsage(total_tokens=10)

    app.state.llm_client = _make_stub_llm(generate)
    owner = create(llm_client_browser, mode="commerce")
    sid, token = owner["session_id"], owner["session_token"]
    request_id = uuid4()
    for expected in ("210.00", "320.00"):
        if calls:
            change_price(320)
        result = _post_text(llm_client_browser, sid, token, sku, 0, request_id)
        assert result.status_code == 200
        reply = result.json()["reply"]
        assert reply["text"] == CARD_GUIDANCE
        assert reply["items"][0]["price"] == expected
        assert reply["items"][0]["applicability"] is None
    history = llm_client_browser.get(
        f"/api/v1/chat/sessions/{sid}", headers=_headers(token)
    )
    saved = history.json()["messages"][0]["reply"]
    assert saved["text"] == CARD_GUIDANCE
    assert saved["items"][0]["price"] == "320.00"
    assert calls == 1


def test_conversational_greeting_and_polite_handoff_use_local_text(
    llm_client_browser: TestClient, llm_db: Database
) -> None:
    _seed_corpus(llm_db)
    seen: list[GroundedRequest] = []

    def conversational(req: GroundedRequest) -> tuple[GroundedAnswer, TokenUsage]:
        seen.append(req)
        if "погода" in req.question.lower():
            return GroundedAnswer(
                answer=(
                    "В опубликованных руководствах МТД-КА нет ответа на этот вопрос, "
                    "могу подключить специалиста."
                ),
                cited_section_ids=[],
                cited_item_ids=[],
                needs_handoff=True,
            ), TokenUsage(total_tokens=15)
        return GroundedAnswer(
            answer="Осталось три штуки.",
            cited_section_ids=[],
            cited_item_ids=[],
            needs_handoff=False,
        ), TokenUsage(total_tokens=15)

    app.state.llm_client = _make_stub_llm(conversational)
    owner = create(llm_client_browser, mode="knowledge")
    sid, token = owner["session_id"], owner["session_token"]

    hi = _post_text(llm_client_browser, sid, token, "Привет!", 0)
    assert hi.status_code == 200
    assert hi.json()["reply"]["resolution"] == "results"
    assert (
        hi.json()["reply"]["text"]
        == "Здравствуйте! Помогу с диагностикой МТД-КА и подбором запчастей."
    )

    handoff_req = uuid4()
    offtopic = _post_text(
        llm_client_browser, sid, token, "Какая завтра погода?", 1, handoff_req
    )
    assert offtopic.status_code == 200
    reply = offtopic.json()["reply"]
    assert reply["resolution"] == "handoff"
    assert reply["text"] == POLITE_HANDOFF
    assert any(a["type"] == "contact_specialist" for a in reply["actions"])
    assert len(seen) == 2 and "history" not in seen[1].model_dump()

    replay = _post_text(
        llm_client_browser, sid, token, "Какая завтра погода?", 1, handoff_req
    )
    assert replay.status_code == 200
    assert replay.json()["reply"]["text"] == reply["text"]


def test_http_follow_up_excludes_history_and_private_input_stays_local(
    llm_client_browser: TestClient, llm_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, src, needle, _ = _seed_corpus(llm_db)
    packets: list[bytes] = []
    settings = LLMSettings(auth_key="synthetic")
    provider = GigaChatClient(
        settings,
        ledger=InMemoryBudgetLedger(
            daily_token_budget=settings.daily_token_budget,
            max_requests_per_minute=settings.max_requests_per_minute,
        ),
    )

    def intercept(req: Request, timeout: float) -> dict[str, object]:
        assert isinstance(req.data, bytes)
        packets.append(req.data)
        answer = GroundedAnswer(
            answer="untrusted-answer-canary", cited_section_ids=[src.section_id]
        )
        return {"choices": [{"message": {"content": answer.model_dump_json()}}]}

    monkeypatch.setattr(provider, "_get_token", lambda: "synthetic")
    monkeypatch.setattr(provider, "_read_json_response", intercept)
    app.state.llm_client = provider
    client = llm_client_browser
    owner = create(client, mode="knowledge")
    sid, token = owner["session_id"], owner["session_token"]
    first = _post_text(client, sid, token, needle + " previous-question-canary", 0)
    assert first.status_code == 200
    second = _post_text(client, sid, token, "Подробнее", 1)
    assert second.status_code == 200 and needle in second.json()["reply"]["text"]
    assert len(packets) == 2
    messages = json.loads(packets[1])["messages"]
    assert [m["role"] for m in messages] == ["system", "user"]
    payload = json.loads(messages[1]["content"])
    assert payload["question"] == "Подробнее"
    assert str(src.section_id) in {f["section_id"] for f in payload["fragments"]}
    for marker in ("previous-question-canary", "untrusted-answer-canary", sid, token):
        assert marker.encode() not in packets[1]
    local = _post_text(client, sid, token, "Номер заказа: 123", 2)
    assert local.status_code == 200 and len(packets) == 2
