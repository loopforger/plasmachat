"""REST API views for rooms, memberships, and cursor-paginated message history."""
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, render
from django.utils.html import escape
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import get_user_display_name

from .models import Message, MessageStatus, Room, RoomMember
from .serializers import (
    CreatePublicRoomSerializer,
    MessageSerializer,
    PrivateRoomCreateSerializer,
    RoomSerializer,
)
from .uploads import save_uploaded_file

User = get_user_model()


def _parse_positive_int(raw_value: str | None, field_name: str) -> int | None:
    if raw_value is None or raw_value == "":
        return None
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValidationError({field_name: "Must be a valid integer."}) from exc
    if parsed <= 0:
        raise ValidationError({field_name: "Must be a positive integer."})
    return parsed


def _require_membership(room: Room, user) -> RoomMember:
    membership = RoomMember.objects.filter(room=room, user=user).first()
    if membership is None:
        raise PermissionDenied("You must be a member of this room.")
    return membership


class RoomListCreateAPIView(APIView):
    """List public rooms + user's private rooms, or create a new public room."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        rooms = (
            Room.objects.filter(Q(is_private=False) | Q(memberships__user=request.user))
            .distinct()
            .select_related("created_by")
            .prefetch_related("memberships__user")
            .order_by("is_private", "name", "id")
        )
        unread_rows = (
            MessageStatus.objects.filter(
                user=request.user,
                status__in=[MessageStatus.Status.SENT, MessageStatus.Status.DELIVERED],
            )
            .values("message__room_id")
            .annotate(unread=Count("id"))
        )
        unread_map = {row["message__room_id"]: row["unread"] for row in unread_rows}
        serializer = RoomSerializer(
            rooms,
            many=True,
            context={"request": request, "unread_map": unread_map},
        )
        return Response(serializer.data)

    def post(self, request):
        serializer = CreatePublicRoomSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            room = Room.objects.create(
                name=serializer.validated_data["name"],
                is_private=False,
                created_by=request.user,
            )
            RoomMember.objects.create(
                room=room,
                user=request.user,
                role=RoomMember.Role.ADMIN,
            )

        room = Room.objects.select_related("created_by").prefetch_related("memberships__user").get(pk=room.pk)
        return Response(
            RoomSerializer(room, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class PrivateRoomAPIView(APIView):
    """Get or create a canonical 1-to-1 private room with another user."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = PrivateRoomCreateSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)

        target_user = get_object_or_404(User, id=serializer.validated_data["user_id"], is_active=True)
        room = Room.get_or_create_private_room(request.user, target_user)
        room = Room.objects.select_related("created_by").prefetch_related("memberships__user").get(pk=room.pk)
        return Response(RoomSerializer(room, context={"request": request}).data, status=status.HTTP_200_OK)


class JoinRoomAPIView(APIView):
    """Join a public room (private rooms cannot be joined directly)."""

    permission_classes = [IsAuthenticated]

    def post(self, request, room_id: int):
        room = get_object_or_404(Room, id=room_id)
        if room.is_private:
            raise PermissionDenied("Cannot join a private 1-to-1 room.")

        RoomMember.objects.get_or_create(
            room=room,
            user=request.user,
            defaults={"role": RoomMember.Role.MEMBER},
        )
        room = Room.objects.select_related("created_by").prefetch_related("memberships__user").get(pk=room.pk)
        return Response(RoomSerializer(room, context={"request": request}).data)


class LeaveRoomAPIView(APIView):
    """Leave a public room."""

    permission_classes = [IsAuthenticated]

    def post(self, request, room_id: int):
        room = get_object_or_404(Room, id=room_id)
        if room.is_private:
            raise ValidationError("Cannot leave a private 1-to-1 chat.")

        RoomMember.objects.filter(room=room, user=request.user).delete()
        return Response({"detail": "Left room.", "room_id": room.id})


class RoomMembersAPIView(APIView):
    """List members of a room (requires membership)."""

    permission_classes = [IsAuthenticated]

    def get(self, request, room_id: int):
        room = get_object_or_404(Room, id=room_id)
        _require_membership(room, request.user)

        members = (
            RoomMember.objects.filter(room=room)
            .select_related("user")
            .order_by("user__username")
        )
        data = [
            {
                "id": m.user_id,
                "username": m.user.username,
                "full_name": get_user_display_name(m.user),
                "role": m.role,
            }
            for m in members
        ]
        return Response(data)


class RoomMessagesAPIView(APIView):
    """Fetch paginated room history (?before=<id> for upward scroll, ?after=<id> for reconnect sync)."""

    permission_classes = [IsAuthenticated]

    DEFAULT_LIMIT = 30
    MAX_LIMIT = 100

    def get(self, request, room_id: int):
        room = get_object_or_404(Room, id=room_id)
        _require_membership(room, request.user)

        before_id = _parse_positive_int(request.query_params.get("before"), "before")
        after_id = _parse_positive_int(request.query_params.get("after"), "after")
        limit = _parse_positive_int(request.query_params.get("limit"), "limit") or self.DEFAULT_LIMIT
        limit = min(limit, self.MAX_LIMIT)

        if before_id is not None and after_id is not None:
            raise ValidationError("Provide either 'before' or 'after', not both.")

        base_qs = (
            Message.objects.filter(room=room)
            .select_related("sender")
            .prefetch_related("statuses", "reactions")
        )

        if after_id is not None:
            # Reconnect catch-up: oldest-to-newest messages strictly after last known ID.
            rows = list(base_qs.filter(id__gt=after_id).order_by("created_at", "id")[: limit + 1])
            has_more = len(rows) > limit
            rows = rows[:limit]
            next_before = None
        else:
            # Initial load or infinite scroll upward: slice newest-first, then reverse chronologically.
            qs = base_qs.filter(id__lt=before_id) if before_id is not None else base_qs
            rows = list(qs.order_by("-created_at", "-id")[: limit + 1])
            has_more = len(rows) > limit
            rows = rows[:limit]
            rows.reverse()
            next_before = rows[0].id if rows else None

        serializer = MessageSerializer(rows, many=True)
        return Response(
            {
                "messages": serializer.data,
                "has_more": has_more,
                "next_before": next_before,
            }
        )


class RoomMessageSearchAPIView(APIView):
    """Search messages inside a room the authenticated user belongs to."""

    permission_classes = [IsAuthenticated]
    MAX_LIMIT = 50

    def get(self, request, room_id: int):
        room = get_object_or_404(Room, id=room_id)
        _require_membership(room, request.user)

        query = (request.query_params.get("q") or "").strip()
        if len(query) < 2:
            raise ValidationError({"q": "Search query must be at least 2 characters."})
        if len(query) > 100:
            raise ValidationError({"q": "Search query cannot exceed 100 characters."})

        limit = _parse_positive_int(request.query_params.get("limit"), "limit") or 20
        limit = min(limit, self.MAX_LIMIT)

        escaped_query = escape(query)
        rows = list(
            Message.objects.filter(room=room, is_deleted=False)
            .filter(Q(content__icontains=query) | Q(content__icontains=escaped_query))
            .select_related("sender")
            .prefetch_related("statuses", "reactions")
            .order_by("-created_at", "-id")[:limit]
        )
        serializer = MessageSerializer(rows, many=True)
        return Response({"query": query, "results": serializer.data})


class FileUploadAPIView(APIView):
    """Validate and store an image/document upload, returning its shareable URL."""

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        raw_room_id = request.data.get("room_id")
        if raw_room_id is not None and raw_room_id != "":
            room_id = _parse_positive_int(str(raw_room_id), "room_id")
            room = get_object_or_404(Room, id=room_id)
            _require_membership(room, request.user)

        result = save_uploaded_file(request.FILES.get("file"))
        return Response(result, status=status.HTTP_201_CREATED)


@login_required
def chat_index_view(request):
    """Render the main real-time chat workspace."""
    return render(
        request,
        "chat/index.html",
        {
            "current_user_id": request.user.id,
            "current_username": request.user.username,
            "current_full_name": get_user_display_name(request.user),
        },
    )
