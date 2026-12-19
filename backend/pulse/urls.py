from django.urls import path

from pulse import activity_pages, adgroups_page, agent_page, console_pages, feedposts_page, views

app_name = "pulse"
urlpatterns = [
    path("admin/pulse/", views.overview, name="overview"),
    path("admin/pulse/acquisition/", views.acquisition, name="acquisition"),
    path("admin/pulse/acquisition/<str:city>/", views.acquisition_city, name="acquisition_city"),
    path("admin/pulse/users/", views.users_page, name="users"),
    path("admin/pulse/users/<int:user_id>/", views.user_detail, name="user"),
    path("admin/pulse/flows/", views.flows, name="flows"),
    path("admin/pulse/engagement/", views.engagement, name="engagement"),
    path("admin/pulse/audience/", views.audience, name="audience"),
    path("admin/pulse/courier/", views.courier, name="courier"),
    path("admin/pulse/web/", views.web, name="web"),
    path("admin/pulse/outreach/", views.outreach, name="outreach"),
    path("admin/pulse/outreach/agent/", agent_page.agent, name="outreach_agent"),
    path("admin/pulse/outreach/chat/<int:conversation_id>/", agent_page.chat, name="outreach_chat"),
    path("admin/pulse/console/", console_pages.overview, name="console"),
    path("admin/pulse/console/agents/", console_pages.agents, name="console_agents"),
    path("admin/pulse/console/agents/<str:name>/", console_pages.agent_detail, name="console_agent"),
    path("admin/pulse/console/messages/", console_pages.messages, name="console_messages"),
    path("admin/pulse/console/groups/", console_pages.groups, name="console_groups"),
    path("admin/pulse/console/sources/", console_pages.sources, name="console_sources"),
    path("admin/pulse/console/posts/", console_pages.posts, name="console_posts"),
    path("admin/pulse/console/activity/", activity_pages.activity, name="console_activity"),
    path("admin/pulse/console/forwards/", activity_pages.forwards, name="console_forwards"),
    path("admin/pulse/console/forwards/<int:pk>/", activity_pages.forward_detail, name="console_forward"),
    path("admin/pulse/promo/", views.promo, name="promo"),
    path("admin/pulse/pipeline/", views.pipeline, name="pipeline"),
    path("admin/pulse/posts/", views.posts, name="posts"),
    path("admin/pulse/posts/<int:post_id>/", views.post_detail, name="post"),
    path("admin/pulse/home-posts/", feedposts_page.home_posts, name="home_posts"),
    path("admin/pulse/ad-groups/", adgroups_page.ad_groups, name="ad_groups"),
    path("admin/pulse/doubts/", views.doubts, name="doubts"),
    path("admin/pulse/listings/", views.listings, name="listings"),
    path("admin/pulse/health/", views.health, name="health"),
]
