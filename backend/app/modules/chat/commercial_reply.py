"""Render grounded replies from live public evidence and server-owned phrases."""

from app.schemas.chat import ChatMode

CARD_GUIDANCE = (
    "Сведения о товарах и услугах приведены в карточках ниже. "
    "Совместимость с Вашим оборудованием уточните у специалиста."
)
GREETING = "Здравствуйте! Помогу с диагностикой МТД-КА и подбором запчастей."
THANKS = "Пожалуйста! Если возникнут вопросы по МТД-КА, обращайтесь."
POLITE_HANDOFF = (
    "В опубликованных материалах недостаточно информации для ответа. "
    "Могу подключить специалиста."
)


def small_talk(question: str) -> str | None:
    key = " ".join(question.casefold().split()).strip(" .!?")
    if key in {"спасибо", "благодарю", "большое спасибо"}:
        return THANKS
    if key in {
        "привет",
        "добрый день",
        "добрый вечер",
        "доброе утро",
        "здравствуйте",
        "кто вы",
        "кто ты",
        "что вы умеете",
        "что ты умеешь",
        "как дела",
    }:
        return GREETING
    return None


def public_answer(
    mode: ChatMode, text: str, *, excerpts: list[str], has_items: bool
) -> str | None:
    """Never accept arbitrary provider prose as proof, even on legacy replays."""
    if has_items:
        return CARD_GUIDANCE
    if excerpts and mode == "knowledge":
        parts = ["Цитаты из опубликованных материалов (не диагноз):"]
        parts.extend(f"[{i}] {quote}" for i, quote in enumerate(excerpts, 1))
        return "\n\n".join(parts)
    if not excerpts and text in (GREETING, THANKS):
        return text
    return None
