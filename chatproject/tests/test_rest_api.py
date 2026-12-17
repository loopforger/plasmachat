"""REST API, authentication, cursor pagination, and upload validation tests."""
import io

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from PIL import Image
import pytest

from chat.models import Message, MessageStatus, Room, RoomMember

User = get_user_model()


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=(255, 0, 0)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.django_db
def test_health_endpoint():
    client = Client()
    resp = client.get("/health/")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.django_db
def test_auth_flow_and_post_only_logout():
    client = Client()
    resp = client.post(
        "/accounts/register/",
        {
            "full_name": "Alice Wonder",
            "username": "alice",
            "email": "alice@example.com",
            "password1": "StrongPass123!",
            "password2": "StrongPass123!",
        },
    )
    assert resp.status_code == 302
    me = client.get("/accounts/api/me/")
    assert me.status_code == 200
    assert me.json()["username"] == "alice"
    assert me.json()["full_name"] == "Alice Wonder"

    # GET logout must be rejected (CSRF logout protection).
    assert client.get("/accounts/logout/").status_code == 405
    assert client.post("/accounts/logout/").status_code == 302
    assert client.get("/accounts/api/me/").status_code == 403


@pytest.mark.django_db
def test_public_and_private_room_access_control():
    alice = User.objects.create_user(username="alice", password="Password123!")
    bob = User.objects.create_user(username="bob", password="Password123!")
    eve = User.objects.create_user(username="eve", password="Password123!")

    c_alice = Client()
    c_alice.force_login(alice)

    # Create public room
    resp = c_alice.post("/api/rooms/", {"name": "<b>General</b>"}, content_type="application/json")
    assert resp.status_code == 201
    pub_room_id = resp.json()["id"]
    assert "&lt;b&gt;General&lt;/b&gt;" in resp.json()["name"]

    # Create 1-to-1 private room
    dm_resp = c_alice.post("/api/rooms/private/", {"user_id": bob.id}, content_type="application/json")
    assert dm_resp.status_code == 200
    dm_id = dm_resp.json()["id"]
    assert dm_resp.json()["is_private"] is True

    # Calling again returns the same canonical room
    dm_resp_2 = c_alice.post("/api/rooms/private/", {"user_id": bob.id}, content_type="application/json")
    assert dm_resp_2.json()["id"] == dm_id

    # Outsider Eve cannot join or read the private room
    c_eve = Client()
    c_eve.force_login(eve)
    assert c_eve.post(f"/api/rooms/{dm_id}/join/").status_code == 403
    assert c_eve.get(f"/api/rooms/{dm_id}/messages/").status_code == 403

    # Eve can join the public room
    assert c_eve.post(f"/api/rooms/{pub_room_id}/join/").status_code == 200
    assert c_eve.get(f"/api/rooms/{pub_room_id}/messages/").status_code == 200


@pytest.mark.django_db
def test_history_cursor_pagination_before_and_after():
    alice = User.objects.create_user(username="alice", password="Password123!")
    room = Room.objects.create(name="general", created_by=alice)
    RoomMember.objects.create(room=room, user=alice, role=RoomMember.Role.ADMIN)

    msgs = [
        Message.create_with_statuses(room=room, sender=alice, content=f"msg-{i}")
        for i in range(1, 6)
    ]

    client = Client()
    client.force_login(alice)

    # Initial page of 2 newest messages
    p1 = client.get(f"/api/rooms/{room.id}/messages/?limit=2").json()
    assert [m["content"] for m in p1["messages"]] == ["msg-4", "msg-5"]
    assert p1["has_more"] is True

    # Infinite scroll upward using next_before
    p2 = client.get(f"/api/rooms/{room.id}/messages/?limit=2&before={p1['next_before']}").json()
    assert [m["content"] for m in p2["messages"]] == ["msg-2", "msg-3"]
    assert p2["has_more"] is True

    # Reconnect catch-up using ?after=<id>
    catchup = client.get(f"/api/rooms/{room.id}/messages/?after={msgs[2].id}").json()
    assert [m["content"] for m in catchup["messages"]] == ["msg-4", "msg-5"]


@pytest.mark.django_db
def test_file_upload_validation(tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    settings.CLOUDINARY_URL = ""

    alice = User.objects.create_user(username="alice", password="Password123!")
    client = Client()
    client.force_login(alice)

    # Valid PNG succeeds
    png = SimpleUploadedFile("pic.png", _make_png_bytes(), content_type="image/png")
    ok_resp = client.post("/api/upload/", {"file": png})
    assert ok_resp.status_code == 201
    assert ok_resp.json()["is_image"] is True
    assert ok_resp.json()["file_url"].startswith("/media/chat_uploads/")

    # Disguised HTML pretending to be PNG fails magic-byte check
    fake_png = SimpleUploadedFile("evil.png", b"<script>alert(1)</script>", content_type="image/png")
    assert client.post("/api/upload/", {"file": fake_png}).status_code == 400

    # SVG is blocked (XSS vector)
    svg = SimpleUploadedFile("icon.svg", b"<svg onload=alert(1)></svg>", content_type="image/svg+xml")
    assert client.post("/api/upload/", {"file": svg}).status_code == 400


@pytest.mark.django_db
def test_unread_counters_per_room():
    alice = User.objects.create_user(username="alice", password="Password123!")
    bob = User.objects.create_user(username="bob", password="Password123!")
    room = Room.get_or_create_private_room(alice, bob)

    m1 = Message.create_with_statuses(room=room, sender=alice, content="one")
    m2 = Message.create_with_statuses(room=room, sender=alice, content="two")

    c_alice = Client()
    c_alice.force_login(alice)
    alice_rooms = c_alice.get("/api/rooms/").json()
    assert alice_rooms[0]["unread_count"] == 0

    c_bob = Client()
    c_bob.force_login(bob)
    assert c_bob.get("/api/rooms/").json()[0]["unread_count"] == 2

    # Delivered is still unread
    MessageStatus.advance_for_user(
        user=bob,
        target_status=MessageStatus.Status.DELIVERED,
        message_ids=[m1.id],
        room_id=room.id,
    )
    assert c_bob.get("/api/rooms/").json()[0]["unread_count"] == 2

    # Reading clears unread count
    MessageStatus.advance_for_user(
        user=bob,
        target_status=MessageStatus.Status.READ,
        up_to_id=m2.id,
        room_id=room.id,
    )
    assert c_bob.get("/api/rooms/").json()[0]["unread_count"] == 0


@pytest.mark.django_db
def test_message_search_and_access_control():
    alice = User.objects.create_user(username="alice", password="Password123!")
    eve = User.objects.create_user(username="eve", password="Password123!")
    room = Room.objects.create(name="tech-chat", created_by=alice)
    RoomMember.objects.create(room=room, user=alice, role=RoomMember.Role.ADMIN)

    Message.create_with_statuses(room=room, sender=alice, content="Django Channels rocks")
    Message.create_with_statuses(room=room, sender=alice, content="A &amp; B testing")
    Message.create_with_statuses(room=room, sender=alice, content="Unrelated note")

    c_eve = Client()
    c_eve.force_login(eve)
    assert c_eve.get(f"/api/rooms/{room.id}/search/?q=Django").status_code == 403

    c_alice = Client()
    c_alice.force_login(alice)
    assert c_alice.get(f"/api/rooms/{room.id}/search/?q=a").status_code == 400

    res = c_alice.get(f"/api/rooms/{room.id}/search/?q=channels")
    assert res.status_code == 200
    assert [m["content"] for m in res.json()["results"]] == ["Django Channels rocks"]

    amp_res = c_alice.get(f"/api/rooms/{room.id}/search/?q=A+%26+B")
    assert amp_res.status_code == 200
    assert len(amp_res.json()["results"]) == 1


@pytest.mark.django_db
def test_add_friend_by_username_and_display_full_name():
    alice = User.objects.create_user(
        username="alice", password="Password123!", first_name="Alice", last_name="Sharma"
    )
    bob = User.objects.create_user(
        username="bob", password="Password123!", first_name="Bob", last_name="Verma"
    )

    c_alice = Client()
    c_alice.force_login(alice)

    # Unknown username returns 404
    missing = c_alice.post(
        "/accounts/api/friends/add/",
        {"username": "nobody"},
        content_type="application/json",
    )
    assert missing.status_code == 404

    # Cannot add self
    self_add = c_alice.post(
        "/accounts/api/friends/add/",
        {"username": "alice"},
        content_type="application/json",
    )
    assert self_add.status_code == 400

    # Add Bob (case-insensitive + optional leading @)
    added = c_alice.post(
        "/accounts/api/friends/add/",
        {"username": "@BOB"},
        content_type="application/json",
    )
    assert added.status_code == 201
    assert added.json()["full_name"] == "Bob Verma"

    friends = c_alice.get("/accounts/api/friends/").json()
    assert len(friends) == 1
    assert friends[0]["username"] == "bob"
    assert friends[0]["full_name"] == "Bob Verma"

    # Private room displays friend's full name and message includes sender_full_name
    dm = c_alice.post("/api/rooms/private/", {"user_id": bob.id}, content_type="application/json")
    assert dm.status_code == 200
    assert dm.json()["display_name"] == "Bob Verma"

    room_obj = Room.objects.get(id=dm.json()["id"])
    Message.create_with_statuses(room=room_obj, sender=alice, content="hi bob")
    msgs = c_alice.get(f"/api/rooms/{room_obj.id}/messages/").json()["messages"]
    assert msgs[0]["sender_full_name"] == "Alice Sharma"

    # Remove friend
    rem = c_alice.delete(f"/accounts/api/friends/{bob.id}/")
    assert rem.status_code == 200
    assert c_alice.get("/accounts/api/friends/").json() == []
