"""Async Channels WebsocketCommunicator tests for messaging, presence, typing, and status."""
import asyncio

from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.test import Client
import pytest

from chat import consumers
from chat.models import Message, MessageStatus, Room, RoomMember
from config.asgi import application

User = get_user_model()


@database_sync_to_async
def _create_user(username: str):
    return User.objects.create_user(username=username, password="Password123!")


@database_sync_to_async
def _create_room_with_users(name: str, users: list):
    room = Room.objects.create(name=name, created_by=users[0])
    for idx, u in enumerate(users):
        role = RoomMember.Role.ADMIN if idx == 0 else RoomMember.Role.MEMBER
        RoomMember.objects.create(room=room, user=u, role=role)
    return room


@database_sync_to_async
def _get_session_cookie(user) -> bytes:
    client = Client()
    client.force_login(user)
    return f"sessionid={client.cookies['sessionid'].value}".encode()


@database_sync_to_async
def _get_status(message_id: int, user) -> str:
    return MessageStatus.objects.get(message_id=message_id, user=user).status


@database_sync_to_async
def _count_messages(room_id: int) -> int:
    return Message.objects.filter(room_id=room_id).count()


@database_sync_to_async
def _get_message(message_id: int) -> Message:
    return Message.objects.get(id=message_id)


def _ws_headers(cookie: bytes | None = None, origin: bytes = b"http://localhost") -> list[tuple[bytes, bytes]]:
    headers = [(b"host", b"localhost"), (b"origin", origin)]
    if cookie:
        headers.append((b"cookie", cookie))
    return headers


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_unauthenticated_and_bad_origin_rejected():
    anon = WebsocketCommunicator(application, "/ws/chat/", headers=_ws_headers())
    connected, close_code = await anon.connect()
    assert connected is False
    assert close_code == 4401

    alice = await _create_user("alice")
    cookie = await _get_session_cookie(alice)
    bad_origin = WebsocketCommunicator(
        application,
        "/ws/chat/",
        headers=_ws_headers(cookie=cookie, origin=b"https://evil.example"),
    )
    connected, _ = await bad_origin.connect()
    assert connected is False


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_unauthorized_room_access_blocked():
    alice = await _create_user("alice")
    eve = await _create_user("eve")
    room = await _create_room_with_users("secret-room", [alice])

    eve_cookie = await _get_session_cookie(eve)

    # Direct room URL rejects non-member
    direct = WebsocketCommunicator(
        application,
        f"/ws/chat/{room.id}/",
        headers=_ws_headers(cookie=eve_cookie),
    )
    connected, code = await direct.connect()
    assert connected is False
    assert code == 4403

    # Multiplexed socket cannot subscribe or send to unjoined room
    comm = WebsocketCommunicator(application, "/ws/chat/", headers=_ws_headers(cookie=eve_cookie))
    connected, _ = await comm.connect()
    assert connected is True
    _ = await comm.receive_json_from()  # initial presence.update snapshot

    await comm.send_json_to({"type": "room.subscribe", "room_id": room.id})
    err = await comm.receive_json_from()
    assert err["type"] == "error"
    assert err["code"] == "forbidden"
    await comm.disconnect()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_messaging_xss_sanitization_and_rate_limit():
    alice = await _create_user("alice")
    bob = await _create_user("bob")
    room = await _create_room_with_users("general", [alice, bob])

    c_alice = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(alice))
    )
    c_bob = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(bob))
    )

    try:
        assert (await c_alice.connect())[0] is True
        await c_alice.receive_json_from()

        assert (await c_bob.connect())[0] is True
        await c_bob.receive_json_from()
        await c_alice.receive_json_from()  # bob online

        await c_alice.send_json_to(
            {"type": "chat.message", "room_id": room.id, "content": "<script>alert(1)</script>"}
        )
        alice_msg = await c_alice.receive_json_from()
        bob_msg = await c_bob.receive_json_from()
        assert alice_msg["type"] == "chat.message"
        assert bob_msg["message"]["content"] == "&lt;script&gt;alert(1)&lt;/script&gt;"

        delivered_evt = await c_alice.receive_json_from()
        assert delivered_evt["type"] == "message.read"
        assert delivered_evt["status"] == "delivered"
        bob_delivered_evt = await c_bob.receive_json_from()
        assert bob_delivered_evt["status"] == "delivered"

        await c_bob.send_json_to(
            {"type": "message.read", "room_id": room.id, "message_ids": [bob_msg["message"]["id"]]}
        )
        read_evt = await c_alice.receive_json_from()
        assert read_evt["type"] == "message.read"
        assert read_evt["status"] == "read"
        await c_bob.receive_json_from()
        assert await _get_status(bob_msg["message"]["id"], bob) == "read"

        for idx in range(9):
            await c_alice.send_json_to({"type": "chat.message", "room_id": room.id, "content": f"m{idx}"})
            await c_alice.receive_json_from()
            await c_bob.receive_json_from()
            await c_alice.receive_json_from()
            await c_bob.receive_json_from()

        await c_alice.send_json_to({"type": "chat.message", "room_id": room.id, "content": "burst"})
        rate_err = await c_alice.receive_json_from()
        assert rate_err["type"] == "error"
        assert rate_err["code"] == "rate_limited"
    finally:
        await c_alice.disconnect()
        await c_bob.disconnect()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_multi_tab_presence_counter():
    alice = await _create_user("alice")
    bob = await _create_user("bob")
    await _create_room_with_users("lobby", [alice, bob])

    c_bob = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(bob))
    )
    tab1 = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(alice))
    )
    tab2 = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(alice))
    )
    try:
        await c_bob.connect()
        await c_bob.receive_json_from()  # snapshot

        # Tab 1 connects -> Bob gets online
        await tab1.connect()
        await tab1.receive_json_from()  # snapshot
        online_evt = await c_bob.receive_json_from()
        assert online_evt["type"] == "presence.update"
        assert online_evt["user_id"] == alice.id
        assert online_evt["status"] == "online"

        # Tab 2 connects -> Bob should NOT get duplicate online event
        await tab2.connect()
        await tab2.receive_json_from()
        assert await c_bob.receive_nothing(timeout=0.1) is True

        # Closing Tab 1 keeps Alice online
        await tab1.disconnect()
        assert await c_bob.receive_nothing(timeout=0.1) is True

        # Closing Tab 2 marks Alice offline
        await tab2.disconnect()
        offline_evt = await c_bob.receive_json_from()
        assert offline_evt["type"] == "presence.update"
        assert offline_evt["user_id"] == alice.id
        assert offline_evt["status"] == "offline"
    finally:
        await tab1.disconnect()
        await tab2.disconnect()
        await c_bob.disconnect()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_typing_auto_expires_without_db_writes(monkeypatch):
    monkeypatch.setattr(consumers, "TYPING_EXPIRE_SECONDS", 0.08)

    alice = await _create_user("alice")
    bob = await _create_user("bob")
    room = await _create_room_with_users("typing-room", [alice, bob])

    c_alice = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(alice))
    )
    c_bob = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(bob))
    )

    try:
        await c_alice.connect()
        await c_alice.receive_json_from()
        await c_bob.connect()
        await c_bob.receive_json_from()
        await c_alice.receive_json_from()  # bob online

        await c_alice.send_json_to({"type": "typing.start", "room_id": room.id})
        t_start = await c_bob.receive_json_from()
        assert t_start["type"] == "typing.start"
        assert t_start["username"] == "alice"

        await asyncio.sleep(0.15)
        t_stop = await c_bob.receive_json_from()
        assert t_stop["type"] == "typing.stop"
        assert await _count_messages(room.id) == 0
    finally:
        await c_alice.disconnect()
        await c_bob.disconnect()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_emoji_reactions_toggle_and_validation():
    alice = await _create_user("alice")
    bob = await _create_user("bob")
    room = await _create_room_with_users("react-room", [alice, bob])

    c_alice = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(alice))
    )
    c_bob = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(bob))
    )

    try:
        await c_alice.connect()
        await c_alice.receive_json_from()
        await c_bob.connect()
        await c_bob.receive_json_from()
        await c_alice.receive_json_from()  # bob online

        await c_alice.send_json_to({"type": "chat.message", "room_id": room.id, "content": "great"})
        msg_evt = await c_alice.receive_json_from()
        await c_bob.receive_json_from()
        await c_alice.receive_json_from()  # delivered
        await c_bob.receive_json_from()  # delivered
        msg_id = msg_evt["message"]["id"]

        # Alice adds 👍
        await c_alice.send_json_to(
            {"type": "message.reaction", "room_id": room.id, "message_id": msg_id, "emoji": "👍"}
        )
        r1_a = await c_alice.receive_json_from()
        r1_b = await c_bob.receive_json_from()
        assert r1_a["type"] == "message.reaction"
        assert r1_b["reactions"] == [{"emoji": "👍", "count": 1, "user_ids": [alice.id]}]

        # Bob adds 👍 -> count 2
        await c_bob.send_json_to(
            {"type": "message.reaction", "room_id": room.id, "message_id": msg_id, "emoji": "👍"}
        )
        await c_alice.receive_json_from()
        r2_b = await c_bob.receive_json_from()
        assert r2_b["reactions"][0]["count"] == 2

        # Alice toggles 👍 off -> count 1
        await c_alice.send_json_to(
            {"type": "message.reaction", "room_id": room.id, "message_id": msg_id, "emoji": "👍"}
        )
        r3_a = await c_alice.receive_json_from()
        await c_bob.receive_json_from()
        assert r3_a["reactions"] == [{"emoji": "👍", "count": 1, "user_ids": [bob.id]}]

        # Unsupported emoji rejected
        await c_alice.send_json_to(
            {"type": "message.reaction", "room_id": room.id, "message_id": msg_id, "emoji": "<script>"}
        )
        err = await c_alice.receive_json_from()
        assert err["type"] == "error"
    finally:
        await c_alice.disconnect()
        await c_bob.disconnect()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_edit_and_delete_own_message_authorization():
    alice = await _create_user("alice")
    bob = await _create_user("bob")
    room = await _create_room_with_users("edit-room", [alice, bob])

    c_alice = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(alice))
    )
    c_bob = WebsocketCommunicator(
        application, "/ws/chat/", headers=_ws_headers(await _get_session_cookie(bob))
    )

    try:
        await c_alice.connect()
        await c_alice.receive_json_from()
        await c_bob.connect()
        await c_bob.receive_json_from()
        await c_alice.receive_json_from()  # bob online

        await c_alice.send_json_to({"type": "chat.message", "room_id": room.id, "content": "original"})
        msg_evt = await c_alice.receive_json_from()
        await c_bob.receive_json_from()
        await c_alice.receive_json_from()  # delivered
        await c_bob.receive_json_from()  # delivered
        msg_id = msg_evt["message"]["id"]

        # Bob cannot edit or delete Alice's message
        await c_bob.send_json_to(
            {"type": "message.edit", "room_id": room.id, "message_id": msg_id, "content": "hacked"}
        )
        err_edit = await c_bob.receive_json_from()
        assert err_edit["type"] == "error"
        assert err_edit["code"] == "forbidden"

        await c_bob.send_json_to(
            {"type": "message.delete", "room_id": room.id, "message_id": msg_id}
        )
        err_del = await c_bob.receive_json_from()
        assert err_del["type"] == "error"
        assert err_del["code"] == "forbidden"

        # Alice edits her message with XSS payload -> escaped & broadcast
        await c_alice.send_json_to(
            {"type": "message.edit", "room_id": room.id, "message_id": msg_id, "content": "<b>updated</b>"}
        )
        e_a = await c_alice.receive_json_from()
        e_b = await c_bob.receive_json_from()
        assert e_a["type"] == "message.edit"
        assert e_b["content"] == "&lt;b&gt;updated&lt;/b&gt;"
        assert e_b["edited_at"] is not None

        # Alice soft-deletes her message
        await c_alice.send_json_to(
            {"type": "message.delete", "room_id": room.id, "message_id": msg_id}
        )
        d_a = await c_alice.receive_json_from()
        d_b = await c_bob.receive_json_from()
        assert d_a["type"] == "message.delete"
        assert d_b["message_id"] == msg_id

        db_msg = await _get_message(msg_id)
        assert db_msg.is_deleted is True
        assert db_msg.content == ""
    finally:
        await c_alice.disconnect()
        await c_bob.disconnect()
