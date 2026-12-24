"""Domain errors as JSON: ``{"error": {"code", "message", "details"}}``."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from rs3_workbench.errors import WorkbenchError


def error_response(
    status: int, code: str, message: str, details: dict[str, Any] | None = None
) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message, "details": details or {}}}, status_code=status
    )


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(WorkbenchError)
    async def on_domain_error(_: Request, exc: WorkbenchError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(ValidationError)
    async def on_payload_error(_: Request, exc: ValidationError) -> JSONResponse:
        # Raised for proposal payloads, which FastAPI can't validate up front.
        return error_response(422, "validation_failed", f"Invalid payload: {exc.error_count()}")
