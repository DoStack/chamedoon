from django.contrib import admin
from django.urls import include, path, re_path

from activity.views import agent_events
from config import unfold_auth  # noqa: F401  registers Unfold staff User/Group admin
from config.admin_login_guard import install as install_admin_login_guard
from config.admin_views import install_admin_dashboard
from config.console_views import act as console_act
from config.pulse_proxy import pulse_proxy

install_admin_dashboard()
install_admin_login_guard()

urlpatterns = [
    path("api/v1/courier/", include("courier_api.urls")),
    # Pulse runs on the Chamedoon VM; this only forwards to it (docs/pulse.md). It must sit above the admin.
    re_path(r"^admin/pulse/(?P<rest>.*)$", pulse_proxy),
    # The Outreach console's only write endpoint (config/console_views.py). Above the admin so the admin does not take it.
    path("admin/outreach-console/act/", console_act),
    path("admin/", admin.site.urls),
    # Events from agents outside this app (Instagram on VM 101, host health); secret header, see activity/views.py.
    path("api/internal/agent-events/", agent_events),
    # Web access (stats, browser sign-in): its own routes, matched before the housing API's catch-all.
    path("", include("web.urls")),
    path("api/v1/", include("home_api.urls")),
    path("api/", include("api.urls")),
    path("", include("spa.urls")),
    path("", include("miniapp.urls")),
]
