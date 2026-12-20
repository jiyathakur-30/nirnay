"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf import settings
from django.contrib import admin
from django.http import HttpResponse, JsonResponse
from django.urls import include, path, re_path


def healthz(_request):
    """Lightweight liveness check for Render (does not expose internals)."""
    return JsonResponse({"status": "ok"})


def spa_index(_request):
    """Serve the built React SPA index.html for client-side routes."""
    index_path = settings.FRONTEND_DIST_DIR / "index.html"
    if not index_path.is_file():
        return HttpResponse(
            "Frontend build not found. Run `npm run build` inside frontend/.",
            status=503,
            content_type="text/plain; charset=utf-8",
        )
    return HttpResponse(
        index_path.read_text(encoding="utf-8"),
        content_type="text/html; charset=utf-8",
    )


urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("admin/", admin.site.urls),
    path("api/", include("dispatch.urls")),
    re_path(r"^(?!api/|admin/|static/|assets/|healthz/).*$", spa_index, name="spa-index"),
]
