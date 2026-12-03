"""Sales tools: sequences (+ steps), sequence enrollments per contact, sales email
templates, meeting scheduling links."""
from __future__ import annotations

from ..storage import PartWriter
from .base import Context, JsonStep, PagedListStep, PerIdJsonStep, Step, ids_from_parts


async def owner_user_ids(ctx: Context) -> list[str]:
    return sorted(set(await ids_from_parts(ctx, "crm/owners/active", id_key="userId")))


class SequencesStep(Step):
    """Sequences are listed per user (the API requires userId). For each sequence the
    full definition (steps, settings) is read. Checkpoint: users already done."""

    def __init__(self) -> None:
        super().__init__("sales.sequences", deps=("crm.owners",), description="sequences and their steps")

    async def run(self, ctx: Context, state: dict) -> dict:
        done: list[str] = list(state.get("done_users", []))
        seen: set[str] = set(state.get("seen", []))
        total, part = state.get("records", 0), state.get("next_part", 0)
        for uid in await owner_user_ids(ctx):
            if uid in done:
                continue
            rows = []
            async for page, _ in ctx.client.paginate_after("/automation/v4/sequences", {"userId": uid}, limit=100):
                for s in page:
                    sid = str(s["id"])
                    if sid in seen:
                        continue
                    seen.add(sid)
                    rows.append({**(await ctx.client.get(f"/automation/v4/sequences/{sid}", {"userId": uid})),
                                 "_listedForUserId": uid})
            if rows:
                w = PartWriter(ctx.storage, "sales/sequences", 10**9, next_part=part)
                w.add(rows)
                total += await w.flush()
                part = w.next_part
            done.append(uid)
            await self.checkpoint(ctx, done_users=done, seen=sorted(seen), records=total, next_part=part)
        return {"records": total}


def build_steps(ctx: Context) -> list[Step]:
    steps: list[Step] = [
        SequencesStep(),
        JsonStep("sales.email_templates", "/automation/email-templates/2026-09", "sales/email_templates.json"),
        PagedListStep("sales.meeting_links", "/scheduler/v3/meetings/meeting-links", "sales/meeting_links", limit=100),
    ]
    if ctx.cfg.export_per_contact and "contacts" in ctx.object_types:
        async def contact_ids(c: Context) -> list[str]:
            return await ids_from_parts(c, "crm/objects/contacts/records")
        steps.append(PerIdJsonStep("sales.sequence_enrollments", "sales/sequence_enrollments", contact_ids,
                                   lambda cid: f"/automation/v4/sequences/enrollments/contact/{cid}",
                                   deps=("crm.contacts",), description="sequence enrollments per contact"))
    return steps
