"""Request-scoped dependencies shared with the activity modules."""

from typing import Annotated

from fastapi import Depends, Path, Query, Request

from rs3_workbench.core.accounts import Account, AccountContext, AccountStore
from rs3_workbench.core.principal import Principal


def get_principal(request: Request) -> Principal:
    """Applied to the whole API, so a route can't be left open by forgetting it."""
    return request.app.state.authenticator.authenticate(request)


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def get_admin(principal: PrincipalDep) -> Principal:
    principal.require_admin()
    return principal


# For ``dependencies=[AdminOnly]`` on routes that affect everyone.
AdminOnly = Depends(get_admin)


def get_account_context(
    request: Request,
    principal: PrincipalDep,
    account_id: Annotated[str, Query(description="The character this client is showing")],
) -> AccountContext:
    """Every client names its character on every request; the server keeps no "current" one."""
    accounts: AccountStore = request.app.state.services.accounts
    ctx = accounts.context(account_id)
    principal.require_account(ctx.account)
    return ctx


AccountDep = Annotated[AccountContext, Depends(get_account_context)]


def get_managed_account(
    request: Request, principal: PrincipalDep, account_id: Annotated[str, Path()]
) -> Account:
    accounts: AccountStore = request.app.state.services.accounts
    account = accounts.context(account_id).account
    principal.require_account(account)
    return account


# The character named in the path, once this principal is known to be allowed to change it.
ManagedAccountDep = Annotated[Account, Depends(get_managed_account)]
