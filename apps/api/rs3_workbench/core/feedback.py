"""Reports belong to a principal. Only administrators see other people's reports and notes."""

import base64
import binascii
import json
import sqlite3
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

from rs3_workbench.clock import Clock, iso
from rs3_workbench.core.accounts import get_account
from rs3_workbench.core.principal import Principal
from rs3_workbench.core.view import View
from rs3_workbench.db.connection import Database
from rs3_workbench.errors import NotFoundError, ValidationFailedError

Kind = Literal["bug", "feedback"]
ReportStatus = Literal["open", "resolved", "dismissed"]
MAX_IMAGE = 2 * 1024 * 1024
MAX_ENCODED = 4 * ((MAX_IMAGE + 2) // 3)
_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
_DIAGNOSTICS = {"app_version", "web_build", "mode", "tab", "viewport"}


class _ReportInput(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def validate_text(cls, body: Any) -> Any:
        # Raise a domain error before Pydantic can echo an attachment or invalid
        # Unicode back to the client. Check keys and nested diagnostics too.
        if isinstance(body, dict):
            image = body.get("screenshot_data_url")
            if isinstance(image, str) and len(image) > MAX_ENCODED + 32:
                raise ValidationFailedError("Choose a screenshot up to 2 MiB")
            try:
                for key, value in body.items():
                    key.encode("utf-8")
                    if isinstance(value, str):
                        value.encode("utf-8")
                    else:
                        json.dumps(value, ensure_ascii=False).encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ValidationFailedError("Report text must be valid UTF-8") from exc
        return body


class ReportDraft(_ReportInput):
    kind: Kind
    message: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    account_id: str | None = Field(default=None, max_length=128)
    context: dict[str, Any] = Field(default_factory=dict, max_length=32)
    screenshot_data_url: str | None = Field(default=None, max_length=MAX_ENCODED + 32)

    @field_validator("message", mode="before")
    @classmethod
    def trim_message(cls, message: Any) -> Any:
        return message.strip() if isinstance(message, str) else message

    @field_validator("context")
    @classmethod
    def diagnostics(cls, context: dict[str, Any]) -> dict[str, str]:
        if len(json.dumps(context)) > 4096:
            raise ValueError("Too much diagnostic information")
        # Only the fields shown in the form. No headers, nested objects, URLs or storage.
        return {
            key: value
            for key, value in context.items()
            if key in _DIAGNOSTICS and isinstance(value, str) and len(value) <= 128
        }


class ReportUpdate(_ReportInput):
    status: ReportStatus
    admin_note: str | None = Field(default=None, max_length=4000)


class FeedbackReport(View):
    id: str
    principal_id: str
    account_id: str | None
    rsn: str | None
    kind: Kind
    message: str
    context: dict[str, str]
    has_screenshot: bool
    status: ReportStatus
    admin_note: str | None
    created_at: str
    updated_at: str


class FeedbackInbox(View):
    reports: list[FeedbackReport]
    open_count: int


def _report(row: sqlite3.Row, principal: Principal) -> FeedbackReport:
    return FeedbackReport(
        id=row["id"],
        principal_id=row["principal_id"],
        account_id=row["account_id"],
        rsn=row["rsn"],
        kind=row["kind"],
        message=row["message"],
        context=json.loads(row["context_json"]),
        has_screenshot=bool(row["screenshot_path"]),
        status=row["status"],
        admin_note=row["admin_note"] if principal.is_admin else None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _decode(url: str) -> tuple[str, bytes]:
    header, _, encoded = url.partition(",")
    mime = header.removeprefix("data:").removesuffix(";base64")
    invalid = ValidationFailedError("Choose a PNG, JPEG or WebP screenshot up to 2 MiB")
    if mime not in _EXTENSIONS or header != f"data:{mime};base64" or len(encoded) > MAX_ENCODED:
        raise invalid
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise invalid from exc
    if len(raw) > MAX_IMAGE or not (
        (mime == "image/png" and raw.startswith(b"\x89PNG\r\n\x1a\n"))
        or (mime == "image/jpeg" and raw.startswith(b"\xff\xd8\xff"))
        or (mime == "image/webp" and raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")
    ):
        raise invalid
    return mime, raw


def _save(path: Path, raw: bytes) -> None:
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temp:
        temp.write(raw)
        temp.close()
        Path(temp.name).replace(path)


class FeedbackStore:
    def __init__(self, db: Database, directory: Path, clock: Clock) -> None:
        self._db = db
        self._directory = directory
        self._clock = clock

    def submit(self, principal: Principal, draft: ReportDraft) -> FeedbackReport:
        report_id = str(uuid4())
        now = iso(self._clock())
        path = None
        mime = None
        if draft.screenshot_data_url is not None:
            mime, raw = _decode(draft.screenshot_data_url)
            path = self._directory / f"{report_id}.{_EXTENSIONS[mime]}"
        try:
            with self._db.write() as conn:
                rsn = None
                if draft.account_id is not None:
                    account = get_account(conn, draft.account_id)
                    principal.require_account(account)
                    rsn = account.rsn
                if path:
                    _save(path, raw)
                row = conn.execute(
                    """INSERT INTO feedback_reports
                    (id, principal_id, account_id, rsn, kind, message, context_json,
                     screenshot_path, screenshot_mime, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?) RETURNING *""",
                    (
                        report_id,
                        principal.principal_id,
                        draft.account_id,
                        rsn,
                        draft.kind,
                        draft.message,
                        json.dumps(draft.context),
                        path.name if path else None,
                        mime,
                        now,
                        now,
                    ),
                ).fetchone()
                return _report(row, principal)
        except BaseException:
            if path:
                path.unlink(missing_ok=True)
            raise

    def inbox(
        self, principal: Principal, status: ReportStatus | None, kind: Kind | None
    ) -> FeedbackInbox:
        author = None if principal.is_admin else principal.principal_id
        with self._db.read() as conn:
            count = conn.execute(
                """SELECT count(*) FROM feedback_reports WHERE status='open'
                   AND (? IS NULL OR principal_id=?)""",
                (author, author),
            ).fetchone()[0]
            rows = conn.execute(
                """SELECT * FROM feedback_reports WHERE (? IS NULL OR principal_id=?)
                   AND (? IS NULL OR status=?) AND (? IS NULL OR kind=?)
                   ORDER BY created_at DESC, rowid DESC""",
                (author, author, status, status, kind, kind),
            )
            return FeedbackInbox(
                open_count=count, reports=[_report(row, principal) for row in rows]
            )

    def screenshot(self, principal: Principal, report_id: str) -> tuple[str, bytes]:
        with self._db.read() as conn:
            row = conn.execute(
                """SELECT * FROM feedback_reports WHERE id=? AND (? OR principal_id=?)""",
                (report_id, principal.is_admin, principal.principal_id),
            ).fetchone()
        missing = NotFoundError("Unknown screenshot")
        if not row or not row["screenshot_path"]:
            raise missing
        path = self._directory / row["screenshot_path"]
        if path.parent != self._directory or path.is_symlink() or not path.is_file():
            raise missing
        return row["screenshot_mime"], path.read_bytes()

    def update(self, principal: Principal, report_id: str, change: ReportUpdate) -> FeedbackReport:
        principal.require_admin()
        with self._db.write() as conn:
            row = conn.execute(
                """UPDATE feedback_reports SET status=?, admin_note=coalesce(?,admin_note),
                   updated_at=? WHERE id=? RETURNING *""",
                (change.status, change.admin_note, iso(self._clock()), report_id),
            ).fetchone()
            if not row:
                raise NotFoundError("Unknown report")
            return _report(row, principal)
