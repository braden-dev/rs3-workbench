"""Characters, their unlocks, and groups.

Principals look after the characters they have been given. Adding and removing characters and
deciding who is in a group are for administrators, because group membership is what lets one
person see another's shared list and skills.
"""

from typing import Any, Self

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field, StrictBool, model_validator

from rs3_workbench.api.deps import AdminOnly, ManagedAccountDep, PrincipalDep
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.core.accounts import Account, UnlockChange
from rs3_workbench.core.policy import AccountMode, Group, GroupMode

router = APIRouter(tags=["accounts"])


class AccountDraft(BaseModel):
    rsn: str
    account_mode: AccountMode
    is_members: bool
    group_id: str | None = None


class AccountChanges(BaseModel):
    """Only the fields that are present change; ``group_id: null`` leaves the group."""

    account_mode: AccountMode | None = None
    is_members: bool | None = None
    group_id: str | None = None
    preferences: dict[str, Any] | None = None


class GroupDraft(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    mode: GroupMode


class UnlockUpdate(BaseModel):
    """``null`` is "unknown", in both."""

    updates: dict[str, StrictBool | None]
    # To change only what is still as it was left, as undoing something should.
    expected: dict[str, StrictBool | None] | None = None

    @model_validator(mode="after")
    def _expects_all(self) -> Self:
        if self.expected is not None and self.expected.keys() != self.updates.keys():
            raise ValueError("expected needs the same keys as updates")
        return self


@router.get("/accounts")
def list_accounts(services: ServicesDep, principal: PrincipalDep) -> list[Account]:
    return [account for account in services.accounts.all() if principal.may_use(account)]


@router.post("/accounts", status_code=201, dependencies=[AdminOnly])
def create_account(services: ServicesDep, draft: AccountDraft) -> Account:
    return services.accounts.create(**draft.model_dump())


@router.patch("/accounts/{account_id}")
def update_account(
    services: ServicesDep,
    principal: PrincipalDep,
    account: ManagedAccountDep,
    changes: AccountChanges,
) -> Account:
    present = changes.model_dump(exclude_unset=True)
    # null means "leave the group", but has no meaning for the other fields.
    wanted = {k: v for k, v in present.items() if v is not None or k == "group_id"}
    # Anyone may take their own character out of a group; only an administrator lets one in.
    return services.accounts.update(account.id, wanted, may_join_groups=principal.is_admin)


@router.delete("/accounts/{account_id}", status_code=204, dependencies=[AdminOnly])
def delete_account(services: ServicesDep, account_id: str) -> Response:
    services.accounts.delete(account_id)
    return Response(status_code=204)


@router.put("/accounts/{account_id}/unlocks")
def set_unlocks(
    services: ServicesDep, account: ManagedAccountDep, unlocks: dict[str, StrictBool | None]
) -> Account:
    """Record manual unlocks; ``null`` puts one back to "unknown"."""
    return services.accounts.set_unlocks(account.id, unlocks)


@router.post("/accounts/{account_id}/unlocks/bulk")
def change_unlocks(
    services: ServicesDep, account: ManagedAccountDep, change: UnlockUpdate
) -> UnlockChange:
    """Record many at once, and learn what that replaced. With ``expected``, only those that are
    still as it says."""
    return services.accounts.change_unlocks(account.id, change.updates, change.expected)


@router.post("/accounts/{account_id}/sync")
async def sync_account(services: ServicesDep, account: ManagedAccountDep) -> Account:
    """Read skills and quests from Jagex. On failure the previous sync is kept."""
    player = await services.jagex.fetch_player(account.rsn)
    return services.accounts.store_sync(account.id, player, services.clock())


@router.get("/groups")
def list_groups(services: ServicesDep, principal: PrincipalDep) -> list[Group]:
    groups = services.accounts.list_groups()
    if principal.is_admin:
        return groups
    joined = {a.group_id for a in services.accounts.all() if principal.may_use(a)}
    return [group for group in groups if group.id in joined]


@router.post("/groups", status_code=201, dependencies=[AdminOnly])
def create_group(services: ServicesDep, draft: GroupDraft) -> Group:
    return services.accounts.create_group(name=draft.name, mode=draft.mode)
