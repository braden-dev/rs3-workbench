"""What an account is *allowed* to do, derived purely from its mode, membership and group.

Policy answers eligibility questions. How eligible options are then ranked is the
resolvers' business.
"""

from dataclasses import dataclass
from enum import StrEnum


class AccountMode(StrEnum):
    MAIN = "main"
    IRONMAN = "ironman"
    HARDCORE_IRONMAN = "hardcore_ironman"
    GROUP_IRONMAN = "group_ironman"
    COMPETITIVE_GIM = "competitive_gim"


class GroupMode(StrEnum):
    GROUP_IRONMAN = "group_ironman"
    COMPETITIVE_GIM = "competitive_gim"
    CLAN_PARTY = "clan_party"


class GePolicy(StrEnum):
    FULL = "full"
    IRONMAN_EXCEPTIONS_ONLY = "ironman_exceptions_only"
    NONE = "none"


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    mode: GroupMode
    allows_item_transfer: bool


# Tradeable on the Grand Exchange by every ironman variant.
IRONMAN_GE_EXCEPTIONS = frozenset({"bond"})

_GROUP_MODE_FOR_ACCOUNT = {
    AccountMode.GROUP_IRONMAN: GroupMode.GROUP_IRONMAN,
    AccountMode.COMPETITIVE_GIM: GroupMode.COMPETITIVE_GIM,
}


def can_join(account_mode: AccountMode, group_mode: GroupMode) -> bool:
    """Clan parties take anyone; ironman groups only take the matching account mode."""
    return group_mode is GroupMode.CLAN_PARTY or (
        _GROUP_MODE_FOR_ACCOUNT.get(account_mode) is group_mode
    )


@dataclass(frozen=True)
class AccountPolicy:
    account_mode: AccountMode
    is_members: bool
    ge_policy: GePolicy
    has_transfer_group: bool
    warn_dangerous: bool

    @classmethod
    def derive(
        cls, account_mode: AccountMode, is_members: bool, group: Group | None = None
    ) -> "AccountPolicy":
        return cls(
            account_mode=account_mode,
            is_members=is_members,
            ge_policy=GePolicy.FULL
            if account_mode is AccountMode.MAIN
            else GePolicy.IRONMAN_EXCEPTIONS_ONLY,
            # The mode check is repeated here so a mislinked row can never grant trading.
            has_transfer_group=group is not None
            and group.allows_item_transfer
            and _GROUP_MODE_FOR_ACCOUNT.get(account_mode) is group.mode,
            warn_dangerous=account_mode is AccountMode.HARDCORE_IRONMAN,
        )

    @property
    def is_ironman(self) -> bool:
        return self.account_mode is not AccountMode.MAIN

    def may_buy_on_ge(self, item_name: str) -> bool:
        match self.ge_policy:
            case GePolicy.FULL:
                return True
            case GePolicy.IRONMAN_EXCEPTIONS_ONLY:
                return item_name.casefold() in IRONMAN_GE_EXCEPTIONS
            case GePolicy.NONE:
                return False
