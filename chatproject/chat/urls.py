"""REST API URL routes for rooms and paginated message history."""
from django.urls import path

from .views import (
    FileUploadAPIView,
    JoinRoomAPIView,
    LeaveRoomAPIView,
    PrivateRoomAPIView,
    RoomListCreateAPIView,
    RoomMembersAPIView,
    RoomMessageSearchAPIView,
    RoomMessagesAPIView,
)

app_name = "chat"

urlpatterns = [
    path("rooms/", RoomListCreateAPIView.as_view(), name="room-list-create"),
    path("rooms/private/", PrivateRoomAPIView.as_view(), name="private-room"),
    path("rooms/<int:room_id>/join/", JoinRoomAPIView.as_view(), name="room-join"),
    path("rooms/<int:room_id>/leave/", LeaveRoomAPIView.as_view(), name="room-leave"),
    path("rooms/<int:room_id>/members/", RoomMembersAPIView.as_view(), name="room-members"),
    path("rooms/<int:room_id>/messages/", RoomMessagesAPIView.as_view(), name="room-messages"),
    path("rooms/<int:room_id>/search/", RoomMessageSearchAPIView.as_view(), name="room-search"),
    path("upload/", FileUploadAPIView.as_view(), name="file-upload"),
]
