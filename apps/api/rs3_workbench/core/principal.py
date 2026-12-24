"""Who is making a request, and which characters they may act as.

A *principal* is a person (or script) that has been authenticated. An *account* is a
RuneScape character. Naming an account in a request says which character is on screen; it
never grants anything by itself.
"""

from dataclasses import dataclass

from rs3_workbench.core.accounts import Account
from rs3_workbench.errors import ForbiddenError, NotFoundError


@dataclass(frozen=True)
class Principal:
    principal_id: str
    is_admin: bool = False
    # Account ids or character names. Ignored for administrators, who may use every character.
    permitted_accounts: frozenset[str] = frozenset()

    def may_use(self, account: Account) -> bool:
        if self.is_admin:
            return True
        return account.id in self.permitted_accounts or (
            # Names are unique regardless of case, and are what a person would write down.
            account.rsn.casefold() in {name.casefold() for name in self.permitted_accounts}
        )

    def require_account(self, account: Account) -> None:
        """Someone else's character is reported exactly like one that doesn't exist."""
        if not self.may_use(account):
            raise NotFoundError("Unknown account", account_id=account.id)

    def require_admin(self) -> None:
        if not self.is_admin:
            raise ForbiddenError("Only an administrator of this workbench can do that")


# The one person using a workbench that only their own machine can reach.
LOCAL_ADMIN = Principal("local", is_admin=True)
