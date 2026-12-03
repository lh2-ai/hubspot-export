"""Conversations inbox: inboxes, channels, channel accounts, threads and all their messages."""
from __future__ import annotations

from ..http import NotFound
from ..storage import PartWriter
from .base import Context, PagedListStep, Step, gather_limited

BASE = "/conversations/v3/conversations"


class ThreadsStep(Step):
    """Threads page by page; for each page, every thread's messages are fetched in parallel.

    Threads and messages are written to separate part streams, flushed together, so one
    checkpoint (thread cursor + both part numbers) covers both.
    """

    def __init__(self, archived: bool):
        super().__init__("conversations.threads" + (".archived" if archived else ""),
                         description=f"{'archived ' if archived else ''}conversation threads + messages")
        self.archived = archived

    async def run(self, ctx: Context, state: dict) -> dict:
        sub = "archived" if self.archived else "active"
        threads_w = PartWriter(ctx.storage, f"conversations/threads/{sub}", ctx.cfg.records_per_part,
                               state.get("next_part", 0))
        msgs_w = PartWriter(ctx.storage, f"conversations/messages/{sub}", 10**12, state.get("next_msg_part", 0))
        n_threads = state.get("records", 0)
        n_msgs = state.get("messages", 0)
        params = {"archived": True} if self.archived else {}

        async def messages(thread_id: str) -> list[dict]:
            out: list[dict] = []
            try:
                async for page, _ in ctx.client.paginate_after(f"{BASE}/threads/{thread_id}/messages", {},
                                                               limit=100):
                    for m in page:
                        m.setdefault("threadId", thread_id)
                    out.extend(page)
            except NotFound:
                self.log.warning("thread %s messages not found", thread_id)
            return out

        async for page, cursor in ctx.client.paginate_after(f"{BASE}/threads", params,
                                                            start_after=state.get("cursor"), limit=500):
            per_thread = await gather_limited([messages(str(t["id"])) for t in page], 16)
            threads_w.add(page)
            for msgs in per_thread:
                msgs_w.add(msgs)
            if threads_w.full or cursor is None:
                n_threads += await threads_w.flush()
                n_msgs += await msgs_w.flush()
                await self.checkpoint(ctx, cursor=cursor, next_part=threads_w.next_part,
                                      next_msg_part=msgs_w.next_part, records=n_threads, messages=n_msgs)
                self.log.info("%s: %d threads, %d messages", self.id, n_threads, n_msgs)
        return {"records": n_threads, "messages": n_msgs}


def build_steps(ctx: Context) -> list[Step]:
    steps: list[Step] = [
        PagedListStep("conversations.inboxes", f"{BASE}/inboxes", "conversations/inboxes", limit=100),
        PagedListStep("conversations.channels", f"{BASE}/channels", "conversations/channels", limit=100),
        PagedListStep("conversations.channel_accounts", f"{BASE}/channel-accounts", "conversations/channel_accounts",
                      limit=100),
        ThreadsStep(archived=False),
    ]
    if ctx.cfg.export_archived:
        steps.append(ThreadsStep(archived=True))
    return steps
