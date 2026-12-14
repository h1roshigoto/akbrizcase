"""HTTP infrastructure/contract checks that need no database credentials."""

import json
from uuid import UUID

from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from app.core.api_errors import install_api_errors
from app.main import app
from app.modules.catalog.router import _if_none_match_matches
from app.schemas.common import ErrorEnvelope


def test_missing_database_has_no_fixture_fallback(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.delenv("DB_PASSWORD_FILE", raising=False)
    with TestClient(app) as client:
        for path in ("/api/v1/catalog/items", "/api/v1/equipment-models"):
            response = client.get(path, headers={"X-Request-ID": "untrusted-input"})
            assert response.status_code == 503
            body = ErrorEnvelope.model_validate_json(response.content)
            assert body.error.code == "SERVICE_UNAVAILABLE"
            assert str(body.request_id) == response.headers["x-request-id"]
            assert UUID(response.headers["x-request-id"]).version == 4
            assert "untrusted-input" not in response.text
        response = client.get("/api/v1/not-implemented")
        assert response.status_code == 404
        assert (
            ErrorEnvelope.model_validate_json(response.content).error.code
            == "NOT_FOUND"
        )


def test_actual_openapi_reuses_contracts() -> None:
    with TestClient(app) as client:
        response = client.get("/openapi.json")
        assert response.status_code == 200
        schema = json.loads(response.content)
    paths = schema["paths"]
    for path, model in (
        ("/api/v1/equipment-models", "EquipmentModelsPage"),
        ("/api/v1/catalog/items", "CatalogPage"),
        ("/api/v1/catalog/items/{id}", "CatalogItem"),
    ):
        operation = paths[path]["get"]
        assert operation.get("security", []) == []
        assert operation["responses"]["200"]["content"]["application/json"][
            "schema"
        ] == {"$ref": f"#/components/schemas/{model}"}
        for status in ("422", "503"):
            assert operation["responses"][status]["content"]["application/json"][
                "schema"
            ] == {"$ref": "#/components/schemas/ErrorEnvelope"}
    parameters = {
        row["name"]: row["schema"]
        for row in paths["/api/v1/catalog/items"]["get"]["parameters"]
    }
    assert parameters["limit"]["default"] == 20
    assert parameters["limit"]["maximum"] == 100
    assert parameters["offset"]["maximum"] == 10000
    assert parameters["q"]["anyOf"][0]["maxLength"] == 1000
    price = schema["components"]["schemas"]["CatalogCard"]["properties"]["price"]
    assert {part["type"] for part in price["anyOf"]} == {"string", "null"}
    image = paths["/api/v1/catalog/items/{id}/image/{image_key}"]
    assert set(image) == {"get"}
    assert image["get"].get("security", []) == []


def test_if_none_match_rfc9110_parsing() -> None:
    etag = '"abcd1234"'
    assert _if_none_match_matches([etag], etag) is True
    assert _if_none_match_matches([f'"a,b", {etag}'], etag) is True
    assert _if_none_match_matches([f'"a,{etag}"'], etag) is False
    assert _if_none_match_matches([f'"a, {etag}"'], etag) is False
    assert _if_none_match_matches([f"W/{etag}"], etag) is True
    assert _if_none_match_matches([f"W/ {etag}"], etag) is False
    assert _if_none_match_matches([f"w/{etag}"], etag) is False
    assert _if_none_match_matches(["*"], etag) is True
    assert _if_none_match_matches(['"other", *'], etag) is True
    assert _if_none_match_matches(["*foo"], etag) is False
    assert _if_none_match_matches(["abcd1234"], etag) is False
    assert _if_none_match_matches(['"unterminated'], etag) is False
    assert _if_none_match_matches([etag, "x" * 1020], etag) is False


def test_api_errors_limits_no_cache_exception_strictly_to_catalog_images() -> None:
    isolated = FastAPI()
    install_api_errors(isolated)

    @isolated.get("/api/v1/orders")
    def orders_endpoint() -> Response:
        return Response("ok", headers={"Cache-Control": "no-cache"})

    @isolated.get("/admin/dashboard")
    def admin_endpoint() -> Response:
        return Response("ok", headers={"Cache-Control": "public, max-age=60"})

    @isolated.get("/api/v1/catalog/items/{item_id}/image/{image_key}")
    def image_endpoint(item_id: str, image_key: str) -> Response:
        return Response("ok", headers={"Cache-Control": "public, max-age=60"})

    @isolated.get("/api/v1/catalog/items/{item_id}/image/valid/{image_key}")
    def other_image_endpoint(item_id: str, image_key: str) -> Response:
        return Response("ok", headers={"Cache-Control": "no-cache"})

    @isolated.get("/api/v1/catalog/items/{item_id}/image/{image_key}/reval")
    def reval_nested(item_id: str, image_key: str) -> Response:
        return Response("ok", headers={"Cache-Control": "no-cache"})

    @isolated.get("/api/v1/catalog/items/{item_id}/image/{image_key}/ok")
    def ok_noop() -> Response:
        return Response("ok")

    valid_uuid = "11111111-1111-4111-8111-111111111111"
    valid_key = "a" * 64 + ".jpg"
    with TestClient(isolated) as client:
        assert client.get("/api/v1/orders").headers["cache-control"] == "no-store"
        assert client.get("/admin/dashboard").headers["cache-control"] == "no-store"
        assert (
            client.get(f"/api/v1/catalog/items/{valid_uuid}/image/{valid_key}").headers[
                "cache-control"
            ]
            == "no-store"
        )
        assert (
            client.get(
                f"/api/v1/catalog/items/{valid_uuid}/image/valid/{valid_key}"
            ).headers["cache-control"]
            == "no-store"
        )
        assert (
            client.get(
                f"/api/v1/catalog/items/{valid_uuid}/image/{valid_key}/reval"
            ).headers["cache-control"]
            == "no-store"
        )
