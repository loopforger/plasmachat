"""DRF serializers for rooms, memberships, and paginated chat messages."""
from django.contrib.auth import get_user_model
from django.utils.html import escape
from rest_framework import serializers

from accounts.models import get_user_display_name

from .models import Message, MessageReaction, MessageStatus, Room, RoomMember

User = get_user_model()


class RoomSerializer(serializers.ModelSerializer):
    """Serialize public and private rooms with current-user context."""

    created_by = serializers.CharField(source="created_by.username", read_only=True, default=None)
    display_name = serializers.SerializerMethodField()
    is_member = serializers.SerializerMethodField()
    member_count = serializers.SerializerMethodField()
    other_user_id = serializers.SerializerMethodField()
    other_username = serializers.SerializerMethodField()
    unread_count = serializers.SerializerMethodField()

    class Meta:
        model = Room
        fields = [
            "id",
            "name",
            "display_name",
            "is_private",
            "created_by",
            "is_member",
            "member_count",
            "other_user_id",
            "other_username",
            "unread_count",
            "created_at",
        ]

    def _memberships(self, obj: Room) -> list[RoomMember]:
        # Uses prefetched memberships when available to avoid N+1 queries.
        return list(obj.memberships.all())

    def get_display_name(self, obj: Room) -> str:
        if not obj.is_private:
            return obj.name
        request = self.context.get("request")
        current_uid = request.user.id if request and request.user.is_authenticated else None
        for m in self._memberships(obj):
            if m.user_id != current_uid:
                return get_user_display_name(m.user)
        return "Direct Message"

    def get_is_member(self, obj: Room) -> bool:
        request = self.context.get("request")
        if not request or not request.user.is_authenticated:
            return False
        return any(m.user_id == request.user.id for m in self._memberships(obj))

    def get_member_count(self, obj: Room) -> int:
        return len(self._memberships(obj))

    def get_other_user_id(self, obj: Room):
        if not obj.is_private:
            return None
        request = self.context.get("request")
        current_uid = request.user.id if request and request.user.is_authenticated else None
        for m in self._memberships(obj):
            if m.user_id != current_uid:
                return m.user_id
        return None

    def get_other_username(self, obj: Room):
        if not obj.is_private:
            return None
        request = self.context.get("request")
        current_uid = request.user.id if request and request.user.is_authenticated else None
        for m in self._memberships(obj):
            if m.user_id != current_uid:
                return m.user.username
        return None

    def get_unread_count(self, obj: Room) -> int:
        unread_map = self.context.get("unread_map")
        if unread_map is not None:
            return int(unread_map.get(obj.id, 0))
        return 0


class CreatePublicRoomSerializer(serializers.Serializer):
    """Validate public room creation input."""

    name = serializers.CharField(min_length=2, max_length=100)

    def validate_name(self, value: str) -> str:
        cleaned = escape(value.strip())
        if len(cleaned) < 2:
            raise serializers.ValidationError("Room name must be at least 2 characters.")
        if Room.objects.filter(is_private=False, name__iexact=cleaned).exists():
            raise serializers.ValidationError("A public room with this name already exists.")
        return cleaned


class PrivateRoomCreateSerializer(serializers.Serializer):
    """Validate target user ID for creating/fetching a 1-to-1 private room."""

    user_id = serializers.IntegerField(min_value=1)

    def validate_user_id(self, value: int) -> int:
        request = self.context["request"]
        if value == request.user.id:
            raise serializers.ValidationError("Cannot start a private chat with yourself.")
        if not User.objects.filter(id=value, is_active=True).exists():
            raise serializers.ValidationError("Target user not found.")
        return value


class MessageSerializer(serializers.ModelSerializer):
    """Serialize a chat message with aggregate delivery/read status and reactions."""

    room_id = serializers.IntegerField(read_only=True)
    sender_id = serializers.IntegerField(read_only=True)
    sender_username = serializers.CharField(source="sender.username", read_only=True, default="Deleted user")
    sender_full_name = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    reactions = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = [
            "id",
            "room_id",
            "sender_id",
            "sender_username",
            "sender_full_name",
            "content",
            "file_url",
            "edited_at",
            "is_deleted",
            "created_at",
            "status",
            "reactions",
        ]

    def get_sender_full_name(self, obj: Message) -> str:
        return get_user_display_name(obj.sender)

    def get_status(self, obj: Message) -> str:
        statuses = list(obj.statuses.all())
        if not statuses:
            return MessageStatus.Status.SENT
        best = max(statuses, key=lambda s: MessageStatus.STATUS_RANK.get(s.status, 1))
        return best.status

    def get_reactions(self, obj: Message) -> list[dict]:
        return MessageReaction.summarize(obj.reactions.all())
