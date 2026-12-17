"""Database models for rooms, memberships, messages, and delivery/read receipts."""
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone


class Room(models.Model):
    """Public chat channel or private 1-to-1 conversation (exactly 2 members)."""

    name = models.CharField(max_length=100)
    is_private = models.BooleanField(default=False, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_rooms",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                condition=Q(is_private=False),
                name="unique_public_room_name",
            ),
            models.UniqueConstraint(
                fields=["name"],
                condition=Q(is_private=True),
                name="unique_private_room_key",
            ),
        ]

    def __str__(self) -> str:
        kind = "Private" if self.is_private else "Public"
        return f"{self.name} ({kind})"

    @classmethod
    def get_or_create_private_room(cls, user_a, user_b):
        """Return the canonical 1-to-1 private room for two distinct users."""
        if user_a.id == user_b.id:
            raise ValidationError("Cannot create a private room with yourself.")

        low_id, high_id = sorted([user_a.id, user_b.id])
        canonical_name = f"dm:{low_id}:{high_id}"

        with transaction.atomic():
            room, _ = cls.objects.get_or_create(
                name=canonical_name,
                is_private=True,
                defaults={"created_by": user_a},
            )
            RoomMember.objects.get_or_create(
                room=room,
                user=user_a,
                defaults={"role": RoomMember.Role.MEMBER},
            )
            RoomMember.objects.get_or_create(
                room=room,
                user=user_b,
                defaults={"role": RoomMember.Role.MEMBER},
            )
        return room


class RoomMember(models.Model):
    """Join record linking a user to a room with role and last-read watermark."""

    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        MEMBER = "member", "Member"

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="room_memberships",
    )
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MEMBER)
    last_read_at = models.DateTimeField(null=True, blank=True)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["room", "user"],
                name="unique_room_member",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "room"], name="idx_member_user_room"),
        ]

    def clean(self):
        if self.room_id and self.room.is_private and not self.pk:
            current_count = RoomMember.objects.filter(room_id=self.room_id).count()
            if current_count >= 2:
                raise ValidationError("A private 1-to-1 room can only have 2 members.")

    def __str__(self) -> str:
        return f"{self.user} in {self.room} ({self.role})"


class Message(models.Model):
    """Persisted chat message supporting sanitized text and/or an attachment URL."""

    MAX_CONTENT_LENGTH = 4000

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sent_messages",
    )
    content = models.TextField(blank=True, default="")
    file_url = models.URLField(max_length=500, blank=True, default="")
    edited_at = models.DateTimeField(null=True, blank=True)
    is_deleted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["room", "created_at"], name="idx_msg_room_created"),
        ]

    def clean(self):
        if self.is_deleted:
            return
        text = (self.content or "").strip()
        if not text and not self.file_url:
            raise ValidationError("Message must contain text content or a file URL.")
        if len(text) > self.MAX_CONTENT_LENGTH:
            raise ValidationError(f"Message cannot exceed {self.MAX_CONTENT_LENGTH} characters.")

    @classmethod
    def create_with_statuses(cls, *, room: Room, sender, content: str = "", file_url: str = ""):
        """Atomically verify membership, create Message, and seed SENT statuses for recipients."""
        with transaction.atomic():
            if not RoomMember.objects.filter(room=room, user=sender).exists():
                raise PermissionDenied("Sender is not a member of this room.")

            msg = cls(room=room, sender=sender, content=content, file_url=file_url)
            msg.full_clean()
            msg.save()

            recipient_ids = list(
                RoomMember.objects.filter(room=room)
                .exclude(user=sender)
                .values_list("user_id", flat=True)
            )
            if recipient_ids:
                MessageStatus.objects.bulk_create(
                    [
                        MessageStatus(
                            message=msg,
                            user_id=uid,
                            status=MessageStatus.Status.SENT,
                        )
                        for uid in recipient_ids
                    ],
                    ignore_conflicts=True,
                )
        return msg

    @classmethod
    def edit_own_message(cls, *, message_id: int, room_id: int, user, new_content: str):
        """Atomically verify ownership and update a non-deleted message's content."""
        cleaned = (new_content or "").strip()
        if not cleaned:
            raise ValidationError("Edited message cannot be empty.")
        if len(cleaned) > cls.MAX_CONTENT_LENGTH:
            raise ValidationError(f"Message cannot exceed {cls.MAX_CONTENT_LENGTH} characters.")

        with transaction.atomic():
            if not RoomMember.objects.filter(room_id=room_id, user=user).exists():
                raise PermissionDenied("You are not a member of this room.")

            msg = cls.objects.select_for_update().filter(id=message_id, room_id=room_id).first()
            if msg is None:
                raise ValidationError("Message not found in this room.")
            if msg.sender_id != user.id:
                raise PermissionDenied("You can only edit your own messages.")
            if msg.is_deleted:
                raise ValidationError("Cannot edit a deleted message.")

            msg.content = cleaned
            msg.edited_at = timezone.now()
            msg.save(update_fields=["content", "edited_at"])
        return msg

    @classmethod
    def delete_own_message(cls, *, message_id: int, room_id: int, user):
        """Atomically soft-delete a user's own message and clear its content/reactions."""
        with transaction.atomic():
            if not RoomMember.objects.filter(room_id=room_id, user=user).exists():
                raise PermissionDenied("You are not a member of this room.")

            msg = cls.objects.select_for_update().filter(id=message_id, room_id=room_id).first()
            if msg is None:
                raise ValidationError("Message not found in this room.")
            if msg.sender_id != user.id:
                raise PermissionDenied("You can only delete your own messages.")

            if not msg.is_deleted:
                msg.is_deleted = True
                msg.content = ""
                msg.file_url = ""
                msg.save(update_fields=["is_deleted", "content", "file_url"])
                MessageReaction.objects.filter(message=msg).delete()
        return msg

    def __str__(self) -> str:
        preview = (self.content or self.file_url)[:30]
        return f"Msg#{self.pk} by {self.sender}: {preview}"


class MessageStatus(models.Model):
    """Per-recipient delivery/read status for a message."""

    class Status(models.TextChoices):
        SENT = "sent", "Sent"
        DELIVERED = "delivered", "Delivered"
        READ = "read", "Read"

    STATUS_RANK = {
        Status.SENT: 1,
        Status.DELIVERED: 2,
        Status.READ: 3,
    }

    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="statuses")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="message_statuses",
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.SENT)
    timestamp = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["message", "user"],
                name="unique_message_user_status",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "status"], name="idx_status_user_state"),
        ]

    @classmethod
    def advance_for_user(
        cls,
        *,
        user,
        target_status: str,
        message_ids: list[int] | None = None,
        room_id: int | None = None,
        up_to_id: int | None = None,
    ) -> list[int]:
        """Monotonically advance statuses for a user (sent -> delivered -> read) in one transaction."""
        target_rank = cls.STATUS_RANK[target_status]
        allowed_prev = [
            state for state, rank in cls.STATUS_RANK.items() if rank < target_rank
        ]
        if not allowed_prev or (not message_ids and up_to_id is None):
            return []

        now = timezone.now()
        with transaction.atomic():
            qs = cls.objects.select_for_update().filter(user=user, status__in=allowed_prev)
            if room_id is not None:
                qs = qs.filter(message__room_id=room_id)
            if up_to_id is not None:
                qs = qs.filter(message_id__lte=up_to_id)
            elif message_ids:
                qs = qs.filter(message_id__in=message_ids)

            rows = list(qs)
            updated_msg_ids = [row.message_id for row in rows]
            if updated_msg_ids:
                cls.objects.filter(id__in=[row.id for row in rows]).update(
                    status=target_status,
                    timestamp=now,
                )
                if target_status == cls.Status.READ and room_id is not None:
                    RoomMember.objects.filter(room_id=room_id, user=user).update(
                        last_read_at=now
                    )
        return updated_msg_ids

    @classmethod
    def advance_pending_deliveries(cls, *, user, room_ids: list[int]) -> dict[int, list[int]]:
        """Mark all SENT messages in joined rooms as DELIVERED when a user reconnects."""
        if not room_ids:
            return {}
        now = timezone.now()
        with transaction.atomic():
            rows = list(
                cls.objects.select_for_update()
                .filter(
                    user=user,
                    status=cls.Status.SENT,
                    message__room_id__in=room_ids,
                )
                .values_list("id", "message_id", "message__room_id")
            )
            if not rows:
                return {}
            cls.objects.filter(id__in=[r[0] for r in rows]).update(
                status=cls.Status.DELIVERED,
                timestamp=now,
            )
        by_room: dict[int, list[int]] = {}
        for _, msg_id, rid in rows:
            by_room.setdefault(rid, []).append(msg_id)
        return by_room

    def __str__(self) -> str:
        return f"Msg#{self.message_id} -> {self.user}: {self.status}"


class MessageReaction(models.Model):
    """Emoji reaction on a message (one reaction per user+emoji, toggleable)."""

    ALLOWED_EMOJIS = ("👍", "❤️", "😂", "🎉", "😮", "😢")

    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="reactions")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="message_reactions",
    )
    emoji = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["message", "user", "emoji"],
                name="unique_message_user_reaction",
            ),
        ]
        indexes = [
            models.Index(fields=["message", "emoji"], name="idx_reaction_msg_emoji"),
        ]

    @classmethod
    def summarize(cls, reactions_iterable) -> list[dict]:
        """Aggregate reaction rows into [{emoji, count, user_ids}] in deterministic order."""
        grouped: dict[str, list[int]] = {}
        for r in reactions_iterable:
            grouped.setdefault(r.emoji, []).append(r.user_id)
        return [
            {"emoji": emoji, "count": len(uids), "user_ids": sorted(uids)}
            for emoji, uids in grouped.items()
        ]

    @classmethod
    def toggle_reaction(cls, *, message_id: int, room_id: int, user, emoji: str) -> list[dict]:
        """Toggle a reaction inside a room and return updated summary list."""
        if emoji not in cls.ALLOWED_EMOJIS:
            raise ValidationError("Unsupported reaction emoji.")

        with transaction.atomic():
            if not RoomMember.objects.filter(room_id=room_id, user=user).exists():
                raise PermissionDenied("You are not a member of this room.")

            msg = Message.objects.filter(id=message_id, room_id=room_id).first()
            if msg is None:
                raise ValidationError("Message not found in this room.")
            if msg.is_deleted:
                raise ValidationError("Cannot react to a deleted message.")

            existing = cls.objects.filter(message=msg, user=user, emoji=emoji).first()
            if existing is not None:
                existing.delete()
            else:
                cls.objects.create(message=msg, user=user, emoji=emoji)

            all_rows = list(cls.objects.filter(message=msg).order_by("created_at", "id"))
        return cls.summarize(all_rows)

    def __str__(self) -> str:
        return f"{self.user} reacted {self.emoji} on Msg#{self.message_id}"
