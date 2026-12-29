"""Domain errors as JSON: ``{"error": {"code", "message", "details"}}``."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from rs3_workbench.errors import WorkbenchError


def _safe_text(value: object) -> str:
    return str(value).encode("utf-8", "replace").decode("utf-8")


def _safe_json(value: Any) -> Any:
    if isinstance(value, str):
        return _safe_text(value)
    if isinstance(value, dict):
        return {_safe_text(k): _safe_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_json(item) for item in value]
    return value


def error_response(
    status: int, code: str, message: str, details: dict[str, Any] | None = None
) -> JSONResponse:
    return JSONResponse(
        {
            "error": {
                "code": _safe_text(code),
                "message": _safe_text(message),
                "details": _safe_json(details or {}),
            }
        },
        status_code=status,
    )


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(WorkbenchError)
    async def on_domain_error(_: Request, exc: WorkbenchError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def on_request_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Omit raw `input` so oversized uploads or lone UTF-16 surrogates never break encoding.
        items = [
            {
                "type": _safe_text(err.get("type", "value_error")),
                "loc": [
                    part if isinstance(part, int) else _safe_text(part)
                    for part in err.get("loc", ())
                ],
                "msg": _safe_text(err.get("msg", "Invalid input")),
            }
            for err in exc.errors()
        ]
        return JSONResponse({"detail": items}, status_code=422)

    @app.exception_handler(ValidationError)
    async def on_payload_error(_: Request, exc: ValidationError) -> JSONResponse:
        # Raised for proposal payloads, which FastAPI can't validate up front.
        return error_response(422, "validation_failed", f"Invalid payload: {exc.error_count()}")
