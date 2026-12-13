"""DynamoDB conversation/memory store and fire-and-forget SQS telemetry.

Graceful degradation (Week 12): every call has a short timeout and a
fallback. If DynamoDB is slow or down, chat keeps working without history
(the request still has the messages the client sent) instead of failing.
"""
import asyncio
import json
import os
import time
from typing import List, Optional, Set

import boto3
from botocore.config import Config

CONVERSATIONS_TABLE = os.environ.get("CONVERSATIONS_TABLE", "")
TELEMETRY_QUEUE_URL = os.environ.get("TELEMETRY_QUEUE_URL", "")

_BOTO_CONFIG = Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 2, "mode": "standard"})


def log(**fields):
    fields["component"] = "gateway.storage"
    fields["ts"] = round(time.time(), 3)
    print(json.dumps(fields), flush=True)


def trim_history(messages: List[dict], max_chars: int = 12000) -> List[dict]:
    """Keep the newest turns that fit the character budget (one reverse pass)."""
    kept, total = [], 0
    for msg in reversed(messages):
        cost = len(str(msg.get("content", "")))
        if total + cost > max_chars and kept:
            break
        kept.append(msg)
        total += cost
    kept.reverse()
    # A conversation sent to the model must start with a user turn.
    while kept and kept[0].get("role") != "user":
        kept.pop(0)
    return kept


class ConversationStore:
    def __init__(self, table_name: str = CONVERSATIONS_TABLE, queue_url: str = TELEMETRY_QUEUE_URL):
        self.table_name = table_name
        self.queue_url = queue_url
        self._table = None
        self._sqs = None
        self.errors = 0
        self._tasks: Set[asyncio.Task] = set()
        try:
            if table_name:
                self._table = boto3.resource("dynamodb", config=_BOTO_CONFIG).Table(table_name)
            if queue_url:
                self._sqs = boto3.client("sqs", config=_BOTO_CONFIG)
        except Exception as exc:  # noqa: BLE001 - missing region/credentials locally
            log(event="storage_disabled", error=repr(exc))
            self._table = self._sqs = None

    @property
    def enabled(self) -> bool:
        return self._table is not None

    async def _run(self, op: str, fn, default):
        if self._table is None:
            return default
        try:
            return await asyncio.wait_for(asyncio.to_thread(fn), timeout=6.0)
        except Exception as exc:  # noqa: BLE001 - degrade, never fail the request
            self.errors += 1
            log(event="storage_error", op=op, error=type(exc).__name__, detail=str(exc)[:200])
            return default

    async def load_history(self, user_id: str, conversation_id: str) -> List[dict]:
        if not conversation_id:
            return []

        def _get():
            item = self._table.get_item(Key={"pk": user_id, "sk": "conv#" + conversation_id}).get("Item") or {}
            return [{"role": m.get("role"), "content": str(m.get("content", ""))}
                    for m in item.get("messages", []) if m.get("role") in ("user", "assistant")]

        return trim_history(await self._run("load_history", _get, []))

    async def save_turn(self, user_id: str, conversation_id: str, user_content: str, assistant_content: str) -> None:
        if not conversation_id:
            return

        def _put():
            key = {"pk": user_id, "sk": "conv#" + conversation_id}
            item = self._table.get_item(Key=key).get("Item") or {}
            msgs = list(item.get("messages", []))
            msgs.append({"role": "user", "content": user_content})
            msgs.append({"role": "assistant", "content": assistant_content})
            msgs = trim_history(msgs, max_chars=24000)
            title = item.get("title") or (user_content.strip().splitlines() or ["New chat"])[0][:60]
            self._table.put_item(Item={**key, "title": title, "messages": msgs,
                                       "created_at": int(item.get("created_at", time.time())),
                                       "updated_at": int(time.time())})

        await self._run("save_turn", _put, None)

    async def save_conversation(self, user_id: str, conversation_id: str, messages: List[dict]) -> None:
        """Replace the stored conversation with the client's copy (client_history
        mode: the client edits, stops and regenerates, so its copy is the truth).
        One UpdateItem: the title and creation time of an existing item stay."""
        if not conversation_id:
            return
        msgs = trim_history([{"role": m["role"], "content": str(m.get("content", ""))} for m in messages
                             if m.get("role") in ("user", "assistant")], max_chars=24000)
        first_user = next((str(m.get("content", "")) for m in messages if m.get("role") == "user"), "")
        title = ((first_user.strip().splitlines() or [""])[0][:60]).strip() or "New chat"
        now_s = int(time.time())

        def _update():
            self._table.update_item(
                Key={"pk": user_id, "sk": "conv#" + conversation_id},
                UpdateExpression="SET #m = :m, #u = :u, #t = if_not_exists(#t, :t), #c = if_not_exists(#c, :u)",
                ExpressionAttributeNames={"#m": "messages", "#u": "updated_at", "#t": "title", "#c": "created_at"},
                ExpressionAttributeValues={":m": msgs, ":u": now_s, ":t": title},
            )

        await self._run("save_conversation", _update, None)

    async def list_conversations(self, user_id: str) -> List[dict]:
        def _query():
            from boto3.dynamodb.conditions import Key
            resp = self._table.query(
                KeyConditionExpression=Key("pk").eq(user_id) & Key("sk").begins_with("conv#"),
                ProjectionExpression="sk, title, updated_at", Limit=200)
            items = sorted(resp.get("Items", []), key=lambda x: x.get("updated_at", 0), reverse=True)
            return [{"conversation_id": it["sk"][5:], "title": it.get("title", "Chat"),
                     "updated_at": int(it.get("updated_at", 0))} for it in items]

        return await self._run("list_conversations", _query, [])

    async def delete_conversation(self, user_id: str, conversation_id: str) -> bool:
        def _del():
            self._table.delete_item(Key={"pk": user_id, "sk": "conv#" + conversation_id})
            return True

        return await self._run("delete_conversation", _del, False)

    async def get_memory(self, user_id: str) -> str:
        def _get():
            item = self._table.get_item(Key={"pk": user_id, "sk": "memory#profile"}).get("Item") or {}
            return str(item.get("notes", ""))

        return await self._run("get_memory", _get, "")

    async def set_memory(self, user_id: str, notes: str) -> bool:
        def _put():
            self._table.put_item(Item={"pk": user_id, "sk": "memory#profile", "notes": notes[:2000],
                                       "updated_at": int(time.time())})
            return True

        return await self._run("set_memory", _put, False)

    def emit_event(self, event_type: str, payload: dict) -> None:
        """Fire-and-forget SQS event: telemetry never blocks or fails a chat."""
        if self._sqs is None:
            return

        def _send():
            try:
                self._sqs.send_message(QueueUrl=self.queue_url, MessageBody=json.dumps(
                    {"event": event_type, "ts": time.time(), **payload}, default=str))
            except Exception as exc:  # noqa: BLE001
                self.errors += 1
                log(event="telemetry_error", error=type(exc).__name__)

        task = asyncio.get_running_loop().create_task(asyncio.to_thread(_send))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
