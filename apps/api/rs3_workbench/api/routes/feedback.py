"""Player feedback and the administrator's inbox."""

import base64
from typing import Literal

from fastapi import APIRouter, Response

from rs3_workbench.api.deps import AdminOnly, PrincipalDep
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.core.feedback import (
    FeedbackInbox,
    FeedbackReport,
    Kind,
    ReportDraft,
    ReportStatus,
    ReportUpdate,
)
from rs3_workbench.core.view import View

router = APIRouter(prefix="/feedback", tags=["feedback"])


class Screenshot(View):
    data_url: str
    mime_type: str


@router.post("", status_code=201)
def submit(services: ServicesDep, principal: PrincipalDep, body: ReportDraft) -> FeedbackReport:
    return services.feedback.submit(principal, body)


@router.get("")
def inbox(
    services: ServicesDep,
    principal: PrincipalDep,
    status: ReportStatus | None = None,
    kind: Kind | None = None,
) -> FeedbackInbox:
    return services.feedback.inbox(principal, status, kind)


@router.get("/{report_id}/screenshot", response_model=Screenshot)
def screenshot(
    services: ServicesDep,
    principal: PrincipalDep,
    report_id: str,
    response: Response,
    format: Literal["raw", "data_url"] = "raw",
) -> Screenshot | Response:
    mime, raw = services.feedback.screenshot(principal, report_id)
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}
    if format == "raw":
        return Response(raw, media_type=mime, headers=headers)
    response.headers.update(headers)
    encoded = base64.b64encode(raw).decode("ascii")
    return Screenshot(data_url=f"data:{mime};base64,{encoded}", mime_type=mime)


@router.patch("/{report_id}", dependencies=[AdminOnly])
def update(
    services: ServicesDep, principal: PrincipalDep, report_id: str, body: ReportUpdate
) -> FeedbackReport:
    return services.feedback.update(principal, report_id, body)
