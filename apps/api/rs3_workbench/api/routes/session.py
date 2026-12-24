"""Who the server thinks you are, so that the client can show the right controls."""

from fastapi import APIRouter
from pydantic import BaseModel

from rs3_workbench.api.deps import PrincipalDep

router = APIRouter(tags=["session"])


class Session(BaseModel):
    principal_id: str
    # Administrators manage characters, groups, AI providers and wiki syncs.
    is_admin: bool


@router.get("/session")
def session(principal: PrincipalDep) -> Session:
    return Session(principal_id=principal.principal_id, is_admin=principal.is_admin)
