"""Keeping the wiki data fresh."""

import asyncio

from fastapi import APIRouter
from pydantic import BaseModel, Field

from rs3_workbench.api.deps import AdminOnly
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.db.catalogues import DOWNLOADS
from rs3_workbench.errors import ValidationFailedError
from rs3_workbench.sync.incremental import SyncReport, SyncStatus
from rs3_workbench.sync.seed import seed_golden

router = APIRouter(prefix="/sync", tags=["sync"])


class BucketRequest(BaseModel):
    # Empty means everything there is: see ``SyncStatus.buckets``.
    buckets: list[str] = Field(default_factory=list)


@router.get("/status")
def status(services: ServicesDep) -> SyncStatus:
    return services.auto_sync.status()


@router.post("/seed-fixtures", dependencies=[AdminOnly])
async def seed_fixtures(services: ServicesDep) -> dict[str, int]:
    """Load the small bundled sample of real wiki data. Never replaces a full sync."""
    return await asyncio.to_thread(seed_golden, services.knowledge, clock=services.clock)


@router.post("/incremental", dependencies=[AdminOnly])
async def incremental(services: ServicesDep) -> SyncReport:
    """Refresh what has changed on the wiki. A failed sync reports so and changes nothing."""
    return await services.sync.run_incremental()


@router.post("/buckets", status_code=202, dependencies=[AdminOnly])
async def full_buckets(services: ServicesDep, body: BucketRequest) -> dict[str, str]:
    """Download whole catalogues in the background; progress is in ``/sync/status``."""
    if unknown := set(body.buckets) - set(DOWNLOADS):
        raise ValidationFailedError(f"Unknown buckets: {', '.join(sorted(unknown))}")
    # Before promising anything: an automatic check could otherwise begin before the download does.
    slot = services.sync.reserve()
    names = body.buckets or list(DOWNLOADS)
    download = services.start_background(services.sync.sync_buckets(names, slot=slot))
    # It does this itself too, but never gets to if it is cancelled before its first step.
    download.add_done_callback(lambda _: services.sync.release(slot))
    return {"status": "started"}
