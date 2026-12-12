"""DynamoDB conversation/memory store and non-blocking SQS telemetry emitter."""
import asyncio
import json
import os
import time
from typing import List, Optional

import boto3

CONVERSATIONS_TABLE = os.environ.get("CONVERSATIONS_TABLE", "")
TELEMETRY_QUEUE_URL = os.environ.get("TELEMETRY_QUEUE_URL", "")


def _trim_history_linear(messages: List[dict], max_chars: int = 12000) -> List[dict]:
    """O(m) reverse linear scan keeping newest turns within character/context budget."""
    kept = []
    total = 0
    for msg in reversed(messages):
        cost = len(str(msg.get("content", "")))
        if total + cost > max_chars and kept:
            break
        kept.append(msg)
        total += cost
    kept.reverse()
    return kept


class ConversationStore:
    """Optional DynamoDB persistence for sessions, user memory, and data controls."""

    def __init__(self, table_name: str = CONVERSATIONS_TABLE, queue_url: str = TELEMETRY_QUEUE_URL):
        self.table_name = table_name
        self.queue_url = queue_url
        self._ddb = boto3.resource("dynamodb") if table_name else None
        self._table = self._ddb.Table(table_name) if self._ddb else None
        self._sqs = boto3.client("sqs") if queue_url else None

    async def load_history(self, user_id: str, conversation_id: str) -> List[dict]:
        if not self._table or not conversation_id:
            return []

        def _get():
            resp = self._table.get_item(Key={"pk": user_id, "sk": f"conv#{conversation_id}"})
            return resp.get("Item", {}).get("messages", [])

        msgs = await asyncio.to_thread(_get)
        return _trim_history_linear(msgs)

    async def save_turn(
        self,
        user_id: str,
        conversation_id: str,
        user_content: str,
        assistant_content: str,
    ):
        if not self._table or not conversation_id:
            return

        def _put():
            resp = self._table.get_item(Key={"pk": user_id, "sk": f"conv#{conversation_id}"})
            item = resp.get("Item") or {"pk": user_id, "sk": f"conv#{conversation_id}", "messages": []}
            msgs = item.get("messages", [])
            msgs.append({"role": "user", "content": user_content})
            msgs.append({"role": "assistant", "content": assistant_content})
            msgs = _trim_history_linear(msgs, max_chars=24000)
            self._table.put_item(
                Item={
                    "pk": user_id,
                    "sk": f"conv#{conversation_id}",
                    "title": (msgs[0]["content"][:48] if msgs else "New chat"),
                    "messages": msgs,
                    "updated_at": int(time.time()),
                }
            )

        await asyncio.to_thread(_put)

    async def list_conversations(self, user_id: str) -> List[dict]:
        if not self._table:
            return []

        def _query():
            from boto3.dynamodb.conditions import Key

            resp = self._table.query(
                KeyConditionExpression=Key("pk").eq(user_id) & Key("sk").begins_with("conv#")
            )
            items = resp.get("Items", [])
            items.sort(key=lambda x: x.get("updated_at", 0), reverse=True)
            return [
                {
                    "conversation_id": it["sk"].replace("conv#", "", 1),
                    "title": it.get("title", "Chat"),
                    "updated_at": int(it.get("updated_at", 0)),
                    "turns": len(it.get("messages", [])) // 2,
                }
                for it in items
            ]

        return await asyncio.to_thread(_query)

    async def delete_conversation(self, user_id: str, conversation_id: str):
        if not self._table or not conversation_id:
            return

        def _del():
            self._table.delete_item(Key={"pk": user_id, "sk": f"conv#{conversation_id}"})

        await asyncio.to_thread(_del)

    async def get_memory(self, user_id: str) -> str:
        if not self._table:
            return ""

        def _get():
            resp = self._table.get_item(Key={"pk": user_id, "sk": "memory#profile"})
            return resp.get("Item", {}).get("notes", "")

        return await asyncio.to_thread(_get)

    async def set_memory(self, user_id: str, notes: str):
        if not self._table:
            return

        def _put():
            self._table.put_item(
                Item={"pk": user_id, "sk": "memory#profile", "notes": notes[:2000], "updated_at": int(time.time())}
            )

        await asyncio.to_thread(_put)

    def emit_event_async(self, event_type: str, payload: dict):
        """Fire-and-forget SQS event so telemetry never blocks inference."""
        if not self._sqs or not self.queue_url:
            return

        def _send():
            try:
                self._sqs.send_message(
                    QueueUrl=self.queue_url,
                    MessageBody=json.dumps({"event": event_type, "ts": time.time(), **payload}),
                )
            except Exception:
                pass

        asyncio.create_task(asyncio.to_thread(_send))
