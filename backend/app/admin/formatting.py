"""Russian admin formatting helpers and Moscow timezone display."""

from datetime import UTC, date, datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3), name="МСК")

_ORDER_STATUS_LABELS: dict[str, str] = {
    "new": "Новая",
    "in_progress": "В работе",
    "closed": "Закрыта",
    "cancelled": "Отменена",
}

_ORDER_KIND_LABELS: dict[str, str] = {
    "commercial": "Коммерческая",
    "support": "Поддержка",
}

_ORDER_SOURCE_LABELS: dict[str, str] = {
    "site": "Сайт",
    "chat": "Помощник",
}

_DELIVERY_STATUS_LABELS: dict[str, str] = {
    "not_required": "Не требуется",
    "pending_quote": "Требует расчёта",
}

_CATALOG_KIND_LABELS: dict[str, str] = {
    "product": "Товар",
    "service": "Услуга",
}

_PRICE_MODE_LABELS: dict[str, str] = {
    "fixed": "Фиксированная",
    "on_request": "По запросу",
}

_STATUS_LABELS: dict[str, str] = {
    "draft": "Черновик",
    "published": "Опубликовано",
    "archived": "В архиве",
    "active": "Действует",
    "retired": "Снято с публикации",
    "revoked": "Отозвано",
    "new": "Новая",
    "in_progress": "В работе",
    "closed": "Закрыта",
    "cancelled": "Отменена",
}

_VISIBILITY_LABELS: dict[str, str] = {
    "public": "Публичный",
    "internal": "Внутренний",
    "private": "Закрытый",
}

_STAFF_ROLE_LABELS: dict[str, str] = {
    "admin": "Администратор",
    "manager": "Менеджер",
}

_CHANNEL_LABELS: dict[str, str] = {
    "request_form": "Форма заявки на сайте",
}


def format_msk_datetime(value: datetime | None) -> str:
    """Format a datetime in Moscow time (UTC+3) as DD.MM.YYYY, HH:MM:SS МСК."""
    if value is None:
        return "—"
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value
    return aware.astimezone(MSK).strftime("%d.%m.%Y, %H:%M:%S МСК")


def format_msk_date(value: date | None) -> str:
    """Format a calendar date as DD.MM.YYYY."""
    if value is None:
        return "—"
    return value.strftime("%d.%m.%Y")


def ru_order_status(value: str | None) -> str:
    if value is None:
        return "—"
    return _ORDER_STATUS_LABELS.get(value, value)


def ru_order_kind(value: str | None) -> str:
    if value is None:
        return "—"
    return _ORDER_KIND_LABELS.get(value, value)


def ru_order_source(value: str | None) -> str:
    if value is None:
        return "—"
    return _ORDER_SOURCE_LABELS.get(value, value)


def ru_delivery_status(value: str | None) -> str:
    if value is None:
        return "—"
    return _DELIVERY_STATUS_LABELS.get(value, value)


def ru_catalog_kind(value: str | None) -> str:
    if value is None:
        return "—"
    return _CATALOG_KIND_LABELS.get(value, value)


def ru_price_mode(value: str | None) -> str:
    if value is None:
        return "—"
    return _PRICE_MODE_LABELS.get(value, value)


def ru_status(value: str | None) -> str:
    if value is None:
        return "—"
    return _STATUS_LABELS.get(value, value)


def ru_visibility(value: str | None) -> str:
    if value is None:
        return "—"
    return _VISIBILITY_LABELS.get(value, value)


def ru_staff_role(value: str | None) -> str:
    if value is None:
        return "—"
    return _STAFF_ROLE_LABELS.get(value, value)


def ru_channel(value: str | None) -> str:
    if value is None:
        return "—"
    return _CHANNEL_LABELS.get(value, value)


def ru_bool(value: object) -> str:
    return "Да" if bool(value) else "Нет"
