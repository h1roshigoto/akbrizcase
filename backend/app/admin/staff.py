"""Narrow staff UI over the existing commands and middleware-owned UoW."""

from collections.abc import Callable
from typing import cast

from fastapi import Request
from sqladmin import expose
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, RedirectResponse, Response

from app.admin.forms import bounded_body, unique_fields
from app.admin.security import error_response, request_identity
from app.admin.sqladmin import StaffBaseView
from app.core.audit import StaffAction, record_staff_event
from app.core.auth import StaffRole
from app.core.csrf import SESSION_COOKIE
from app.core.staff import StaffOutcome, create_staff_as_actor, disable_staff_as_actor
from app.core.staff_models import StaffUser
from app.schemas.common import parse_uuid

STAFF_LIMIT = 100
FORM_BYTES = 16384


def within_savepoint[T](session: Session, operation: Callable[[], T]) -> T:
    # Catch DB failures in this adapter before SQLAdmin starts an error response.
    # The middleware still owns the outer transaction and staff lock.
    with session.begin_nested():
        return operation()


def unavailable(request: Request) -> Response:
    return error_response(
        request, 503, "SERVICE_UNAVAILABLE", "Staff operation unavailable"
    )


async def staff_fields(request: Request, allowed: set[str]) -> dict[str, str]:
    if (
        request.query_params
        or request.headers.get("content-type", "").split(";")[0]
        != "application/x-www-form-urlencoded"
    ):
        raise ValueError("Invalid form")
    await bounded_body(request, FORM_BYTES)
    # URL encoding can triple the wire size of a valid 1024-byte password.
    # Bound the wire body here; unique_fields limits decoded UTF-8 values.
    async with request.form(
        max_files=0, max_fields=6, max_part_size=FORM_BYTES
    ) as form:
        return unique_fields(form, allowed | {"csrf_token"})


async def invalid_form(
    request: Request, action: StaffAction, status: int = 422
) -> Response:
    actor = request_identity(request)
    assert actor is not None

    def record() -> None:
        record_staff_event(
            request.state.staff_db,
            actor_id=actor.user.id,
            action=action,
            result="invalid_input",
        )

    try:
        await run_in_threadpool(within_savepoint, request.state.staff_db, record)
    except SQLAlchemyError:
        return unavailable(request)
    return error_response(request, status, "INVALID_REQUEST", "Invalid staff fields")


def rejected(request: Request, outcome: StaffOutcome) -> Response:
    status = {
        "authentication_denied": 401,
        "forbidden": 403,
        "not_found": 404,
        "login_exists": 409,
    }.get(outcome.result, 422)
    return error_response(
        request, status, outcome.result.upper(), "Staff action rejected"
    )


class StaffView(StaffBaseView):
    name = "Сотрудники"
    required_role = "admin"

    @expose("/staff", methods=["GET"], identity="staff")
    async def page(self, request: Request) -> Response:
        if request.query_params:
            return error_response(request, 422, "INVALID_REQUEST", "Invalid parameters")

        def read() -> dict[str, object]:
            # Project only technical display fields; no ORM password/session data
            # enters the template context. Read one extra row to show truncation.
            rows = (
                request.state.staff_db.execute(
                    select(
                        StaffUser.id,
                        StaffUser.login,
                        StaffUser.role,
                        StaffUser.is_active,
                    )
                    .order_by(StaffUser.login, StaffUser.id)
                    .limit(STAFF_LIMIT + 1)
                )
                .mappings()
                .all()
            )
            return {"rows": rows[:STAFF_LIMIT], "truncated": len(rows) > STAFF_LIMIT}

        try:
            context = await run_in_threadpool(
                within_savepoint, request.state.staff_db, read
            )
        except SQLAlchemyError:
            return unavailable(request)
        return await self.templates.TemplateResponse(
            request, "staff/list.html", context
        )

    @expose("/staff/create-account", methods=["POST"], identity="staff-create")
    async def post_create(self, request: Request) -> Response:
        try:
            values = await staff_fields(
                request, {"login", "role", "password", "password_confirm"}
            )
            if (
                not {"login", "role", "password", "password_confirm"} <= values.keys()
                or values["password"] != values["password_confirm"]
            ):
                raise ValueError("Invalid confirmation")
        except (ValueError, HTTPException) as error:
            status = error.status_code if isinstance(error, HTTPException) else 422
            return await invalid_form(request, "staff.create", status)
        actor = request_identity(request)
        assert actor is not None

        def create() -> StaffOutcome:
            return create_staff_as_actor(
                request.state.staff_db,
                actor=actor,
                login=values["login"],
                password=values["password"],
                role=cast(StaffRole, values["role"]),
            )

        try:
            outcome = await run_in_threadpool(
                within_savepoint, request.state.staff_db, create
            )
        except SQLAlchemyError:
            return unavailable(request)
        if not outcome.ok:
            return rejected(request, outcome)
        return RedirectResponse(f"/admin/staff/{outcome.user_id}", status_code=303)

    @expose("/staff/{record}/disable", methods=["POST"], identity="staff-disable")
    async def post_disable(self, request: Request) -> Response:
        try:
            identifier = parse_uuid(request.path_params["record"])
            values = await staff_fields(request, {"confirm"})
            if values.get("confirm") != "disable":
                raise ValueError("Explicit confirmation required")
        except (ValueError, HTTPException) as error:
            status = error.status_code if isinstance(error, HTTPException) else 422
            return await invalid_form(request, "staff.disable", status)
        actor = request_identity(request)
        assert actor is not None

        def disable() -> StaffOutcome:
            return disable_staff_as_actor(
                request.state.staff_db, actor=actor, user_id=identifier
            )

        try:
            outcome = await run_in_threadpool(
                within_savepoint, request.state.staff_db, disable
            )
        except SQLAlchemyError:
            return unavailable(request)
        if not outcome.ok:
            return rejected(request, outcome)
        if identifier == actor.user.id:
            # The outer middleware commits before this acknowledgement is sent.
            # Do not render the authenticated layout/CSRF token after self-disable.
            response = HTMLResponse(
                '<!doctype html><html lang="ru"><title>Доступ прекращён</title>'
                "<p>Ваша учётная запись отключена. Все ваши сессии завершены.</p>"
                '<a href="/admin/login">Войти под другой активной '
                "учётной записью</a></html>"
            )
            response.delete_cookie(
                SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict"
            )
            return response
        return RedirectResponse(f"/admin/staff/{identifier}", status_code=303)

    @expose("/staff/{record}", methods=["GET"], identity="staff-detail")
    async def show(self, request: Request) -> Response:
        try:
            identifier = parse_uuid(request.path_params["record"])
            if request.query_params:
                raise ValueError("Invalid parameters")
        except ValueError:
            return error_response(request, 422, "INVALID_REQUEST", "Invalid identifier")

        def read() -> dict[str, object]:
            session = request.state.staff_db
            row = (
                session.execute(
                    select(
                        StaffUser.id,
                        StaffUser.login,
                        StaffUser.role,
                        StaffUser.is_active,
                    ).where(StaffUser.id == identifier)
                )
                .mappings()
                .one_or_none()
            )
            admins = session.scalar(
                select(func.count())
                .select_from(StaffUser)
                .where(StaffUser.role == "admin", StaffUser.is_active.is_(True))
            )
            actor = request_identity(request)
            assert actor is not None
            return {
                "row": row,
                "active_admins": admins,
                "is_self": actor.user.id == identifier,
            }

        try:
            context = await run_in_threadpool(
                within_savepoint, request.state.staff_db, read
            )
        except SQLAlchemyError:
            return unavailable(request)
        if context["row"] is None:
            return error_response(request, 404, "NOT_FOUND", "Staff not found")
        return await self.templates.TemplateResponse(
            request, "staff/detail.html", context
        )
