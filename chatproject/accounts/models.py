"""Models and display-name helpers for user accounts and friend lists."""
from django.conf import settings
from django.db import models


def get_user_display_name(user) -> str:
    """Return user's full name if set, falling back to username."""
    if user is None:
        return "Deleted user"
    full_name = user.get_full_name().strip()
    return full_name or user.username


class Friendship(models.Model):
    """Directional friend-list link added by username."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="friendships",
    )
    friend = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="friended_by",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["friend__first_name", "friend__username"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "friend"],
                name="unique_user_friend",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} -> {self.friend}"
