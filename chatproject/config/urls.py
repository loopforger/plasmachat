"""Root URL configuration."""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path

from chat.views import chat_index_view


def health_check(_request):
    """Lightweight liveness endpoint for Render health checks and uptime pings."""
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("", chat_index_view, name="home"),
    path("admin/", admin.site.urls),
    path("health/", health_check, name="health-check"),
    path("accounts/", include("accounts.urls")),
    path("api/", include("chat.urls")),
]

if settings.DEBUG and not settings.CLOUDINARY_URL:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
