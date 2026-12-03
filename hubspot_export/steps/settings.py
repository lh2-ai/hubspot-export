"""Account settings: users, teams, roles, account details, subscription types."""
from __future__ import annotations

from .base import Context, JsonStep, PagedListStep, Step


def build_steps(ctx: Context) -> list[Step]:
    return [
        PagedListStep("settings.users", ["/settings/v3/users", "/settings/users/v3"], "settings/users", limit=100),
        JsonStep("settings.teams", "/settings/v3/users/teams", "settings/teams.json"),
        JsonStep("settings.roles", "/settings/v3/users/roles", "settings/roles.json"),
        JsonStep("settings.account", "/account-info/v3/details", "settings/account_details.json"),
        JsonStep("settings.subscription_types", "/communication-preferences/v3/definitions",
                 "settings/subscription_types.json"),
    ]
