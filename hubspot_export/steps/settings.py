"""Account settings that belong with the marketing data: email subscription types.

Account and security data (account details, users, teams, roles, login/security
activity, audit logs) is deliberately not exported.
"""
from __future__ import annotations

from .base import Context, JsonStep, Step


def build_steps(ctx: Context) -> list[Step]:
    return [
        JsonStep("settings.subscription_types", "/communication-preferences/v3/definitions",
                 "settings/subscription_types.json"),
    ]
