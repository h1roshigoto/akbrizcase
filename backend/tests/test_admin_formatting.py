"""Unit tests for Moscow timezone and Russian admin formatting helpers."""

from datetime import UTC, date, datetime, timedelta, timezone

from app.admin.formatting import (
    MSK,
    format_msk_date,
    format_msk_datetime,
    ru_bool,
    ru_catalog_kind,
    ru_channel,
    ru_delivery_status,
    ru_order_kind,
    ru_order_source,
    ru_order_status,
    ru_price_mode,
    ru_staff_role,
    ru_status,
    ru_visibility,
)


def test_format_msk_datetime_converts_utc_across_midnight() -> None:
    utc_dt = datetime(2026, 12, 15, 22, 15, 30, tzinfo=UTC)
    assert MSK.utcoffset(utc_dt) == timedelta(hours=3)
    assert format_msk_datetime(utc_dt) == "16.12.2026, 01:15:30 МСК"


def test_format_msk_datetime_handles_none_and_other_offsets() -> None:
    assert format_msk_datetime(None) == "—"
    offset_dt = datetime(2026, 4, 1, 10, 0, 5, tzinfo=timezone(timedelta(hours=5)))
    assert format_msk_datetime(offset_dt) == "01.04.2026, 08:00:05 МСК"
    naive_dt = datetime(2026, 4, 1, 10, 0, 5)
    assert format_msk_datetime(naive_dt) == "01.04.2026, 13:00:05 МСК"


def test_format_msk_date() -> None:
    assert format_msk_date(None) == "—"
    assert format_msk_date(date(2026, 12, 15)) == "15.12.2026"


def test_russian_label_helpers() -> None:
    assert ru_order_status("new") == "Новая"
    assert ru_order_status("in_progress") == "В работе"
    assert ru_order_status("closed") == "Закрыта"
    assert ru_order_status("cancelled") == "Отменена"
    assert ru_order_kind("commercial") == "Коммерческая"
    assert ru_order_kind("support") == "Поддержка"
    assert ru_order_source("site") == "Сайт"
    assert ru_order_source("chat") == "Помощник"
    assert ru_delivery_status("pending_quote") == "Требует расчёта"
    assert ru_delivery_status("not_required") == "Не требуется"
    assert ru_catalog_kind("product") == "Товар"
    assert ru_catalog_kind("service") == "Услуга"
    assert ru_price_mode("fixed") == "Фиксированная"
    assert ru_price_mode("on_request") == "По запросу"
    assert ru_status("published") == "Опубликовано"
    assert ru_visibility("public") == "Публичный"
    assert ru_staff_role("admin") == "Администратор"
    assert ru_staff_role("manager") == "Менеджер"
    assert ru_channel("request_form") == "Форма заявки на сайте"
    assert ru_bool(True) == "Да"
    assert ru_bool(False) == "Нет"
    assert ru_order_status(None) == "—"
    assert ru_order_status("unknown_code") == "unknown_code"
