"""Authentication and friend-management views."""
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.views import LoginView, LogoutView
from django.shortcuts import redirect, render
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .forms import LoginForm, RegisterForm
from .models import Friendship, get_user_display_name

User = get_user_model()


def register_view(request):
    """Register a new user with full name and establish an authenticated session."""
    if request.user.is_authenticated:
        return redirect("home")

    if request.method == "POST":
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(request, f"Welcome, {get_user_display_name(user)}!")
            return redirect("home")
    else:
        form = RegisterForm()

    return render(request, "accounts/register.html", {"form": form})


class ChatLoginView(LoginView):
    """Render and validate user login; prevents open redirects via Django's next-URL check."""

    template_name = "accounts/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True


class ChatLogoutView(LogoutView):
    """POST-only logout view (Django 5 enforces POST + CSRF to block CSRF logout attacks)."""

    http_method_names = ["post", "options"]


class MeAPIView(APIView):
    """Return minimal identity of the currently authenticated user."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(
            {
                "id": request.user.id,
                "username": request.user.username,
                "full_name": get_user_display_name(request.user),
            }
        )


class UserListAPIView(APIView):
    """List other active users (id, username, full_name) for chat discovery."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        query = request.query_params.get("q", "").strip()
        qs = User.objects.filter(is_active=True).exclude(id=request.user.id)
        if query:
            qs = qs.filter(username__icontains=query)
        users = qs.order_by("username")[:50]
        return Response(
            [
                {
                    "id": u.id,
                    "username": u.username,
                    "full_name": get_user_display_name(u),
                }
                for u in users
            ]
        )


class FriendListAPIView(APIView):
    """List friends added by the current user."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        friendships = (
            Friendship.objects.filter(user=request.user, friend__is_active=True)
            .select_related("friend")
            .order_by("friend__first_name", "friend__username")
        )
        return Response(
            [
                {
                    "id": f.friend_id,
                    "username": f.friend.username,
                    "full_name": get_user_display_name(f.friend),
                }
                for f in friendships
            ]
        )


class AddFriendAPIView(APIView):
    """Add a friend by exact (case-insensitive) username."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        raw_username = (request.data.get("username") or "").strip().lstrip("@")
        if not raw_username:
            raise ValidationError({"username": "Enter a username to add."})

        target = User.objects.filter(username__iexact=raw_username, is_active=True).first()
        if target is None:
            return Response(
                {"detail": f"No user found with username '{raw_username}'."},
                status=status.HTTP_404_NOT_FOUND,
            )
        if target.id == request.user.id:
            raise ValidationError({"username": "You cannot add yourself as a friend."})

        _, created = Friendship.objects.get_or_create(user=request.user, friend=target)
        return Response(
            {
                "id": target.id,
                "username": target.username,
                "full_name": get_user_display_name(target),
                "added": created,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class RemoveFriendAPIView(APIView):
    """Remove a user from the current user's friends list."""

    permission_classes = [IsAuthenticated]

    def delete(self, request, user_id: int):
        Friendship.objects.filter(user=request.user, friend_id=user_id).delete()
        return Response({"detail": "Friend removed.", "user_id": user_id})
