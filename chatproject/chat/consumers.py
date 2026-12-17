"""Single multiplexed WebSocket consumer for chat messaging, presence, typing, and receipts."""
import asyncio
from collections import defaultdict, deque
import time
from urllib.parse import urlparse

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.html import escape

from accounts.models import get_user_display_name

from .models import Message, MessageReaction, MessageStatus, Room, RoomMember
from .presence import (
    HEARTBEAT_CHECK_INTERVAL,
    HEARTBEAT_TIMEOUT_SECONDS,
    get_presence_backend,
)


class SlidingWindowRateLimiter:
    """In-memory per-user sliding-window rate limiter (zero Redis command overhead)."""

    def __init__(self, max_events: int = 10, window_seconds: float = 10.0):
        self.max_events = max_events
        self.window_seconds = window_seconds
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def allow(self, user_id: int) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        bucket = self._hits[user_id]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_events:
            return False
        bucket.append(now)
        return True


_message_rate_limiter = SlidingWindowRateLimiter(max_events=10, window_seconds=10.0)


def _validate_file_url(url: str) -> str:
    """Allow only relative /media/ paths or http(s) URLs; reject javascript:/data: URIs."""
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("/media/"):
        return cleaned
    parsed = urlparse(cleaned)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return cleaned
    raise ValidationError("Invalid file URL scheme.")


TYPING_EXPIRE_SECONDS = 3.0
TYPING_THROTTLE_SECONDS = 1.0


class ChatConsumer(AsyncJsonWebsocketConsumer):
    """Handles authenticated real-time messaging across rooms the user belongs to."""

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return

        self.user = user
        self.user_group = f"user_{user.id}"
        self.joined_rooms: set[int] = set()
        self.url_room_id: int | None = None
        self.last_heartbeat = time.monotonic()
        self._watchdog_task: asyncio.Task | None = None
        self._presence_registered = False
        self._typing_tasks: dict[int, asyncio.Task] = {}
        self._last_typing_sent: dict[int, float] = {}

        raw_room_id = self.scope.get("url_route", {}).get("kwargs", {}).get("room_id")
        if raw_room_id is not None:
            try:
                target_room_id = int(raw_room_id)
            except (TypeError, ValueError):
                await self.close(code=4400)
                return

            if not await self._is_room_member(target_room_id, user.id):
                await self.close(code=4403)
                return
            self.url_room_id = target_room_id
            room_ids = [target_room_id]
        else:
            room_ids = await self._get_user_room_ids(user.id)

        await self.channel_layer.group_add(self.user_group, self.channel_name)
        for rid in room_ids:
            await self.channel_layer.group_add(f"room_{rid}", self.channel_name)
            self.joined_rooms.add(rid)

        await self.accept()

        presence = get_presence_backend()
        _, became_online = await presence.increment(user.id)
        self._presence_registered = True

        peer_ids = await self._get_peer_user_ids(list(self.joined_rooms))
        online_ids = await presence.get_online_user_ids(peer_ids)
        await self.send_json(
            {
                "type": "presence.update",
                "online_user_ids": online_ids,
            }
        )

        if became_online:
            await self._broadcast_presence("online")

        delivered_by_room = await self._mark_pending_delivered(list(self.joined_rooms))
        for rid, msg_ids in delivered_by_room.items():
            await self.channel_layer.group_send(
                f"room_{rid}",
                {
                    "type": "message.read",
                    "room_id": rid,
                    "message_ids": msg_ids,
                    "status": MessageStatus.Status.DELIVERED,
                    "user_id": self.user.id,
                },
            )

        self._watchdog_task = asyncio.create_task(self._heartbeat_watchdog())

    async def disconnect(self, close_code):
        for rid, task in list(getattr(self, "_typing_tasks", {}).items()):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await self._broadcast_typing("typing.stop", rid)
        if hasattr(self, "_typing_tasks"):
            self._typing_tasks.clear()

        if getattr(self, "_watchdog_task", None) is not None:
            self._watchdog_task.cancel()
            await asyncio.gather(self._watchdog_task, return_exceptions=True)

        if getattr(self, "_presence_registered", False):
            presence = get_presence_backend()
            _, became_offline = await presence.decrement(self.user.id)
            if became_offline:
                await self._broadcast_presence("offline")

        if hasattr(self, "user_group"):
            await self.channel_layer.group_discard(self.user_group, self.channel_name)
        for rid in getattr(self, "joined_rooms", set()):
            await self.channel_layer.group_discard(f"room_{rid}", self.channel_name)

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            await self._send_error("invalid_payload", "Expected a JSON object.")
            return

        event_type = content.get("type")
        handlers = {
            "chat.message": self.handle_chat_message,
            "room.subscribe": self.handle_room_subscribe,
            "typing.start": self.handle_typing_start,
            "typing.stop": self.handle_typing_stop,
            "message.read": self.handle_message_read,
            "message.reaction": self.handle_message_reaction,
            "message.edit": self.handle_message_edit,
            "message.delete": self.handle_message_delete,
            "presence.update": self.handle_presence_update,
        }
        handler = handlers.get(event_type)
        if handler is None:
            await self._send_error("unknown_event", f"Unsupported event type: {event_type}")
            return

        await handler(content)

    # ------------------------------------------------------------------
    # Incoming client event handlers (one handler per event)
    # ------------------------------------------------------------------

    async def handle_room_subscribe(self, content: dict):
        """Verify DB RoomMember before adding this socket to a room group."""
        room_id = self._resolve_room_id(content)
        if room_id is None:
            await self._send_error("invalid_room", "Valid room_id is required.")
            return

        if not await self._is_room_member(room_id, self.user.id):
            await self._send_error("forbidden", "You are not a member of this room.")
            return

        if room_id not in self.joined_rooms:
            await self.channel_layer.group_add(f"room_{room_id}", self.channel_name)
            self.joined_rooms.add(room_id)

        await self.send_json({"type": "room.subscribed", "room_id": room_id})

    async def handle_chat_message(self, content: dict):
        """Rate-limit, sanitize, persist, and broadcast a chat message."""
        if not _message_rate_limiter.allow(self.user.id):
            await self._send_error("rate_limited", "Too many messages. Please slow down.")
            return

        room_id = self._resolve_room_id(content)
        if room_id is None:
            await self._send_error("invalid_room", "Valid room_id is required.")
            return

        raw_text = content.get("content", "")
        if not isinstance(raw_text, str):
            await self._send_error("invalid_content", "Message content must be text.")
            return

        sanitized_text = escape(raw_text.strip())
        try:
            file_url = _validate_file_url(content.get("file_url", ""))
        except ValidationError as exc:
            await self._send_error("invalid_file_url", str(exc.message))
            return

        try:
            msg_payload = await self._persist_message(
                room_id=room_id,
                user_id=self.user.id,
                content=sanitized_text,
                file_url=file_url,
            )
        except PermissionDenied:
            await self._send_error("forbidden", "You are not a member of this room.")
            return
        except ValidationError as exc:
            await self._send_error("validation_error", "; ".join(exc.messages))
            return

        if room_id not in self.joined_rooms:
            await self.channel_layer.group_add(f"room_{room_id}", self.channel_name)
            self.joined_rooms.add(room_id)

        await self._clear_typing_for_room(room_id)

        await self.channel_layer.group_send(
            f"room_{room_id}",
            {
                "type": "chat.message",
                "message": msg_payload,
            },
        )

    async def handle_typing_start(self, content: dict):
        """Broadcast ephemeral typing.start (never saved to DB) and auto-expire after 3s."""
        room_id = self._resolve_room_id(content)
        if room_id is None:
            await self._send_error("invalid_room", "Valid room_id is required.")
            return

        if room_id not in self.joined_rooms and not await self._is_room_member(room_id, self.user.id):
            await self._send_error("forbidden", "You are not a member of this room.")
            return

        existing = self._typing_tasks.pop(room_id, None)
        if existing is not None:
            existing.cancel()

        now = time.monotonic()
        last_sent = self._last_typing_sent.get(room_id, 0.0)
        if now - last_sent >= TYPING_THROTTLE_SECONDS:
            self._last_typing_sent[room_id] = now
            await self._broadcast_typing("typing.start", room_id)

        self._typing_tasks[room_id] = asyncio.create_task(self._auto_expire_typing(room_id))

    async def handle_typing_stop(self, content: dict):
        """Stop typing indicator immediately for a room the user belongs to."""
        room_id = self._resolve_room_id(content)
        if room_id is None:
            await self._send_error("invalid_room", "Valid room_id is required.")
            return

        if room_id not in self.joined_rooms and not await self._is_room_member(room_id, self.user.id):
            await self._send_error("forbidden", "You are not a member of this room.")
            return

        await self._clear_typing_for_room(room_id)

    async def handle_message_read(self, content: dict):
        """Mark messages in a room as READ for the authenticated member and notify senders."""
        room_id = self._resolve_room_id(content)
        if room_id is None:
            await self._send_error("invalid_room", "Valid room_id is required.")
            return

        if room_id not in self.joined_rooms and not await self._is_room_member(room_id, self.user.id):
            await self._send_error("forbidden", "You are not a member of this room.")
            return

        up_to_id = content.get("up_to_id")
        raw_ids = content.get("message_ids")

        parsed_up_to: int | None = None
        parsed_ids: list[int] | None = None

        if up_to_id is not None:
            try:
                parsed_up_to = int(up_to_id)
                if parsed_up_to <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                await self._send_error("invalid_payload", "up_to_id must be a positive integer.")
                return
        elif isinstance(raw_ids, list) and raw_ids:
            try:
                parsed_ids = [int(mid) for mid in raw_ids[:200] if int(mid) > 0]
            except (TypeError, ValueError):
                await self._send_error("invalid_payload", "message_ids must contain positive integers.")
                return
            if not parsed_ids:
                return
        else:
            await self._send_error("invalid_payload", "Provide message_ids or up_to_id.")
            return

        updated_ids = await self._advance_status(
            room_id=room_id,
            target_status=MessageStatus.Status.READ,
            message_ids=parsed_ids,
            up_to_id=parsed_up_to,
        )
        if updated_ids:
            await self.channel_layer.group_send(
                f"room_{room_id}",
                {
                    "type": "message.read",
                    "room_id": room_id,
                    "message_ids": updated_ids,
                    "status": MessageStatus.Status.READ,
                    "user_id": self.user.id,
                },
            )

    async def handle_message_reaction(self, content: dict):
        """Toggle an allowlisted emoji reaction on a message in a joined room."""
        room_id = self._resolve_room_id(content)
        if room_id is None:
            await self._send_error("invalid_room", "Valid room_id is required.")
            return

        try:
            message_id = int(content.get("message_id"))
            if message_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            await self._send_error("invalid_payload", "Valid message_id is required.")
            return

        emoji = content.get("emoji", "")
        if not isinstance(emoji, str):
            await self._send_error("invalid_payload", "Emoji must be a string.")
            return

        try:
            summary = await self._toggle_reaction(
                message_id=message_id,
                room_id=room_id,
                emoji=emoji,
            )
        except PermissionDenied:
            await self._send_error("forbidden", "You are not a member of this room.")
            return
        except ValidationError as exc:
            await self._send_error("validation_error", "; ".join(exc.messages))
            return

        await self.channel_layer.group_send(
            f"room_{room_id}",
            {
                "type": "message.reaction",
                "room_id": room_id,
                "message_id": message_id,
                "reactions": summary,
            },
        )

    async def handle_message_edit(self, content: dict):
        """Edit the authenticated sender's own message and broadcast the update."""
        room_id = self._resolve_room_id(content)
        if room_id is None:
            await self._send_error("invalid_room", "Valid room_id is required.")
            return

        try:
            message_id = int(content.get("message_id"))
            if message_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            await self._send_error("invalid_payload", "Valid message_id is required.")
            return

        raw_text = content.get("content", "")
        if not isinstance(raw_text, str):
            await self._send_error("invalid_content", "Message content must be text.")
            return

        sanitized_text = escape(raw_text.strip())
        try:
            updated = await self._edit_own_message(
                message_id=message_id,
                room_id=room_id,
                new_content=sanitized_text,
            )
        except PermissionDenied as exc:
            await self._send_error("forbidden", str(exc))
            return
        except ValidationError as exc:
            await self._send_error("validation_error", "; ".join(exc.messages))
            return

        await self.channel_layer.group_send(
            f"room_{room_id}",
            {
                "type": "message.edit",
                "room_id": room_id,
                "message_id": updated["id"],
                "content": updated["content"],
                "edited_at": updated["edited_at"],
            },
        )

    async def handle_message_delete(self, content: dict):
        """Soft-delete the authenticated sender's own message and notify the room."""
        room_id = self._resolve_room_id(content)
        if room_id is None:
            await self._send_error("invalid_room", "Valid room_id is required.")
            return

        try:
            message_id = int(content.get("message_id"))
            if message_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            await self._send_error("invalid_payload", "Valid message_id is required.")
            return

        try:
            await self._delete_own_message(message_id=message_id, room_id=room_id)
        except PermissionDenied as exc:
            await self._send_error("forbidden", str(exc))
            return
        except ValidationError as exc:
            await self._send_error("validation_error", "; ".join(exc.messages))
            return

        await self.channel_layer.group_send(
            f"room_{room_id}",
            {
                "type": "message.delete",
                "room_id": room_id,
                "message_id": message_id,
            },
        )

    async def handle_presence_update(self, content: dict):
        """Handle client heartbeat ping and refresh TTL; heal online state if needed."""
        self.last_heartbeat = time.monotonic()
        action = content.get("action", "ping")
        if action == "ping":
            presence = get_presence_backend()
            became_online = await presence.refresh(self.user.id)
            if became_online:
                await self._broadcast_presence("online")
            await self.send_json({"type": "presence.update", "action": "pong"})
        elif action == "snapshot":
            presence = get_presence_backend()
            peer_ids = await self._get_peer_user_ids(list(self.joined_rooms))
            online_ids = await presence.get_online_user_ids(peer_ids)
            await self.send_json({"type": "presence.update", "online_user_ids": online_ids})

    # ------------------------------------------------------------------
    # Channel layer group-send handlers
    # ------------------------------------------------------------------

    async def chat_message(self, event: dict):
        msg = event["message"]
        await self.send_json(
            {
                "type": "chat.message",
                "message": msg,
            }
        )
        # Acknowledge delivery for live online recipients (monotonic + race-safe).
        if msg.get("sender_id") != self.user.id:
            updated = await self._advance_status(
                room_id=msg["room_id"],
                target_status=MessageStatus.Status.DELIVERED,
                message_ids=[msg["id"]],
            )
            if updated:
                await self.channel_layer.group_send(
                    f"room_{msg['room_id']}",
                    {
                        "type": "message.read",
                        "room_id": msg["room_id"],
                        "message_ids": updated,
                        "status": MessageStatus.Status.DELIVERED,
                        "user_id": self.user.id,
                    },
                )

    async def message_read(self, event: dict):
        await self.send_json(
            {
                "type": "message.read",
                "room_id": event["room_id"],
                "message_ids": event["message_ids"],
                "status": event["status"],
                "user_id": event["user_id"],
            }
        )

    async def message_reaction(self, event: dict):
        await self.send_json(
            {
                "type": "message.reaction",
                "room_id": event["room_id"],
                "message_id": event["message_id"],
                "reactions": event["reactions"],
            }
        )

    async def message_edit(self, event: dict):
        await self.send_json(
            {
                "type": "message.edit",
                "room_id": event["room_id"],
                "message_id": event["message_id"],
                "content": event["content"],
                "edited_at": event["edited_at"],
            }
        )

    async def message_delete(self, event: dict):
        await self.send_json(
            {
                "type": "message.delete",
                "room_id": event["room_id"],
                "message_id": event["message_id"],
            }
        )

    async def presence_update(self, event: dict):
        if event["user_id"] == self.user.id:
            return
        await self.send_json(
            {
                "type": "presence.update",
                "user_id": event["user_id"],
                "username": event["username"],
                "status": event["status"],
            }
        )

    async def typing_start(self, event: dict):
        if event["user_id"] == self.user.id:
            return
        await self.send_json(
            {
                "type": "typing.start",
                "room_id": event["room_id"],
                "user_id": event["user_id"],
                "username": event["username"],
                "full_name": event.get("full_name", event["username"]),
                "expires_in": TYPING_EXPIRE_SECONDS,
            }
        )

    async def typing_stop(self, event: dict):
        if event["user_id"] == self.user.id:
            return
        await self.send_json(
            {
                "type": "typing.stop",
                "room_id": event["room_id"],
                "user_id": event["user_id"],
                "username": event["username"],
                "full_name": event.get("full_name", event["username"]),
            }
        )

    # ------------------------------------------------------------------
    # Helpers & DB operations
    # ------------------------------------------------------------------

    async def _heartbeat_watchdog(self):
        """Close dead connections that stop sending heartbeat pings."""
        try:
            while True:
                await asyncio.sleep(HEARTBEAT_CHECK_INTERVAL)
                if time.monotonic() - self.last_heartbeat > HEARTBEAT_TIMEOUT_SECONDS:
                    await self.close(code=4408)
                    break
        except asyncio.CancelledError:
            return

    async def _broadcast_presence(self, status_value: str):
        payload = {
            "type": "presence.update",
            "user_id": self.user.id,
            "username": self.user.username,
            "status": status_value,
        }
        for rid in self.joined_rooms:
            await self.channel_layer.group_send(f"room_{rid}", payload)

    async def _broadcast_typing(self, event_type: str, room_id: int):
        await self.channel_layer.group_send(
            f"room_{room_id}",
            {
                "type": event_type,
                "room_id": room_id,
                "user_id": self.user.id,
                "username": self.user.username,
                "full_name": get_user_display_name(self.user),
            },
        )

    async def _auto_expire_typing(self, room_id: int):
        try:
            await asyncio.sleep(TYPING_EXPIRE_SECONDS)
            self._typing_tasks.pop(room_id, None)
            self._last_typing_sent.pop(room_id, None)
            await self._broadcast_typing("typing.stop", room_id)
        except asyncio.CancelledError:
            return

    async def _clear_typing_for_room(self, room_id: int):
        task = self._typing_tasks.pop(room_id, None)
        was_typing = task is not None or room_id in self._last_typing_sent
        self._last_typing_sent.pop(room_id, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if was_typing:
            await self._broadcast_typing("typing.stop", room_id)

    def _resolve_room_id(self, content: dict) -> int | None:
        raw = content.get("room_id", self.url_room_id)
        try:
            rid = int(raw)
        except (TypeError, ValueError):
            return None
        return rid if rid > 0 else None

    async def _send_error(self, code: str, detail: str):
        await self.send_json({"type": "error", "code": code, "detail": detail})

    @database_sync_to_async
    def _is_room_member(self, room_id: int, user_id: int) -> bool:
        return RoomMember.objects.filter(room_id=room_id, user_id=user_id).exists()

    @database_sync_to_async
    def _get_user_room_ids(self, user_id: int) -> list[int]:
        return list(
            RoomMember.objects.filter(user_id=user_id).values_list("room_id", flat=True)
        )

    @database_sync_to_async
    def _get_peer_user_ids(self, room_ids: list[int]) -> list[int]:
        if not room_ids:
            return []
        return list(
            RoomMember.objects.filter(room_id__in=room_ids)
            .values_list("user_id", flat=True)
            .distinct()
        )

    @database_sync_to_async
    def _mark_pending_delivered(self, room_ids: list[int]) -> dict[int, list[int]]:
        return MessageStatus.advance_pending_deliveries(user=self.user, room_ids=room_ids)

    @database_sync_to_async
    def _advance_status(
        self,
        *,
        room_id: int,
        target_status: str,
        message_ids: list[int] | None = None,
        up_to_id: int | None = None,
    ) -> list[int]:
        return MessageStatus.advance_for_user(
            user=self.user,
            target_status=target_status,
            message_ids=message_ids,
            room_id=room_id,
            up_to_id=up_to_id,
        )

    @database_sync_to_async
    def _toggle_reaction(self, *, message_id: int, room_id: int, emoji: str) -> list[dict]:
        return MessageReaction.toggle_reaction(
            message_id=message_id,
            room_id=room_id,
            user=self.user,
            emoji=emoji,
        )

    @database_sync_to_async
    def _edit_own_message(self, *, message_id: int, room_id: int, new_content: str) -> dict:
        msg = Message.edit_own_message(
            message_id=message_id,
            room_id=room_id,
            user=self.user,
            new_content=new_content,
        )
        return {
            "id": msg.id,
            "content": msg.content,
            "edited_at": msg.edited_at.isoformat() if msg.edited_at else None,
        }

    @database_sync_to_async
    def _delete_own_message(self, *, message_id: int, room_id: int) -> None:
        Message.delete_own_message(
            message_id=message_id,
            room_id=room_id,
            user=self.user,
        )

    @database_sync_to_async
    def _persist_message(self, *, room_id: int, user_id: int, content: str, file_url: str) -> dict:
        room = Room.objects.filter(id=room_id).first()
        if room is None:
            raise PermissionDenied("Room does not exist.")
        msg = Message.create_with_statuses(
            room=room,
            sender=self.user,
            content=content,
            file_url=file_url,
        )
        return {
            "id": msg.id,
            "room_id": msg.room_id,
            "sender_id": msg.sender_id,
            "sender_username": self.user.username,
            "sender_full_name": get_user_display_name(self.user),
            "content": msg.content,
            "file_url": msg.file_url,
            "edited_at": None,
            "is_deleted": False,
            "created_at": msg.created_at.isoformat(),
            "status": MessageStatus.Status.SENT,
            "reactions": [],
        }
