"""URL routes for authentication pages, user identity, and friend management."""
from django.urls import path

from .views import (
    AddFriendAPIView,
    ChatLoginView,
    ChatLogoutView,
    FriendListAPIView,
    MeAPIView,
    RemoveFriendAPIView,
    UserListAPIView,
    register_view,
)

app_name = "accounts"

urlpatterns = [
    path("register/", register_view, name="register"),
    path("login/", ChatLoginView.as_view(), name="login"),
    path("logout/", ChatLogoutView.as_view(), name="logout"),
    path("api/me/", MeAPIView.as_view(), name="api-me"),
    path("api/users/", UserListAPIView.as_view(), name="api-users"),
    path("api/friends/", FriendListAPIView.as_view(), name="api-friends"),
    path("api/friends/add/", AddFriendAPIView.as_view(), name="api-friend-add"),
    path("api/friends/<int:user_id>/", RemoveFriendAPIView.as_view(), name="api-friend-remove"),
]
