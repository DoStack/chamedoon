from django.urls import include, path
from rest_framework.routers import DefaultRouter

from api.bot_views import bot_courier_update, bot_create_request, bot_sync_user, bot_user_summary
from api.cron_views import (
    auto_close_tickets_cron,
    expire_requests_cron,
    home_job_cron,
    ingest_market_channel_cron,
    market_convert_cron,
    market_extract_cron,
    market_publish_cron,
    migrate_market_posts_cron,
    outreach_build_cron,
    outreach_send_cron,
    retry_market_llm_cron,
)
from api.explore_views import ExploreViewSet
from api.match_views import MatchViewSet
from api.adgroup_views import adgroup_check_result, adgroup_forward_result, adgroup_join_result, adgroup_next, folders_plan, yield_next, yield_result
from api.outreach_group_views import outreach_group_next, outreach_group_result
from api.outreach_inline_views import outreach_inline_next, outreach_inline_result
from api.outreach_views import (
    outreach_build,
    outreach_candidates,
    outreach_claim,
    outreach_agent_next,
    outreach_heartbeat,
    outreach_inbound,
    outreach_group_question,
    outreach_groups,
    outreach_outbound,
    outreach_chats,
    outreach_turn_photo,
    outreach_turn_sent,
    outreach_video_result,
    outreach_hold,
    outreach_opt_out,
    outreach_preview,
    outreach_release,
    outreach_reply,
    outreach_result,
)
from api.request_views import RequestViewSet, categories, locations
from api.support_views import SupportTicketViewSet
from api.telegram_webhook import telegram_webhook
from api.views import health, me, telegram_auth
from home.webhook import home_bot_webhook

router = DefaultRouter()
router.register("requests", RequestViewSet, basename="item-request")
router.register("matches", MatchViewSet, basename="match")
router.register("explore", ExploreViewSet, basename="explore")
router.register("support-tickets", SupportTicketViewSet, basename="support-ticket")

urlpatterns = [
    path("health/", health, name="health"),
    path("cron/market-channel/", ingest_market_channel_cron, name="cron-market-channel"),
    path("cron/market-extract/", market_extract_cron, name="cron-market-extract"),
    path("cron/market-convert/", market_convert_cron, name="cron-market-convert"),
    path("cron/market-publish/", market_publish_cron, name="cron-market-publish"),
    path("cron/market-migrate/", migrate_market_posts_cron, name="cron-market-migrate"),
    path("cron/market-llm-retry/", retry_market_llm_cron, name="cron-market-llm-retry"),
    path("cron/home/", home_job_cron, name="cron-home"),
    path("cron/home-2/", home_job_cron, name="cron-home-2"),
    path("cron/home-3/", home_job_cron, name="cron-home-3"),
    path("cron/home-4/", home_job_cron, name="cron-home-4"),
    path("cron/home-5/", home_job_cron, name="cron-home-5"),
    path("cron/home-6/", home_job_cron, name="cron-home-6"),
    path("cron/expire-requests/", expire_requests_cron, name="cron-expire-requests"),
    path("cron/auto-close-tickets/", auto_close_tickets_cron, name="cron-auto-close-tickets"),
    path("cron/outreach-build/", outreach_build_cron, name="cron-outreach-build"),
    # Four daily send slots (Vercel Hobby crons run once a day each): at most 4 DMs a day.
    path("cron/outreach-send/", outreach_send_cron, name="cron-outreach-send"),
    path("cron/outreach-send-2/", outreach_send_cron, name="cron-outreach-send-2"),
    path("cron/outreach-send-3/", outreach_send_cron, name="cron-outreach-send-3"),
    path("cron/outreach-send-4/", outreach_send_cron, name="cron-outreach-send-4"),
    path("outreach/build/", outreach_build, name="outreach-build"),
    path("outreach/claim/", outreach_claim, name="outreach-claim"),
    path("outreach/preview/", outreach_preview, name="outreach-preview"),
    path("outreach/candidates/", outreach_candidates, name="outreach-candidates"),
    path("outreach/heartbeat/", outreach_heartbeat, name="outreach-heartbeat"),
    path("outreach/inbound/", outreach_inbound, name="outreach-inbound"),
    path("outreach/groups/", outreach_groups, name="outreach-groups"),
    path("outreach/group-question/", outreach_group_question, name="outreach-group-question"),
    path("outreach/outbound/", outreach_outbound, name="outreach-outbound"),
    path("outreach/chats/", outreach_chats, name="outreach-chats"),
    path("outreach/agent/next/", outreach_agent_next, name="outreach-agent-next"),
    path("outreach/adgroup/next/", adgroup_next, name="outreach-adgroup-next"),
    path("outreach/adgroup/<int:pk>/forward/", adgroup_forward_result, name="outreach-adgroup-forward"),
    path("outreach/adgroup/<int:pk>/check/", adgroup_check_result, name="outreach-adgroup-check"),
    path("outreach/adgroup/<int:pk>/join/", adgroup_join_result, name="outreach-adgroup-join"),
    path("outreach/yield/next/", yield_next, name="outreach-yield-next"),
    path("outreach/yield/<int:pk>/views/", yield_result, name="outreach-yield-views"),
    path("outreach/folders/plan/", folders_plan, name="outreach-folders-plan"),
    path("outreach/group/next/", outreach_group_next, name="outreach-group-next"),
    path("outreach/group/<int:pk>/result/", outreach_group_result, name="outreach-group-result"),
    path("outreach/inline/next/", outreach_inline_next, name="outreach-inline-next"),
    path("outreach/inline/<int:pk>/result/", outreach_inline_result, name="outreach-inline-result"),
    path("outreach/turn/<int:pk>/sent/", outreach_turn_sent, name="outreach-turn-sent"),
    path("outreach/turn/<int:pk>/photo/", outreach_turn_photo, name="outreach-turn-photo"),
    path("outreach/opt-out/", outreach_opt_out, name="outreach-opt-out"),
    path("outreach/reply/", outreach_reply, name="outreach-reply"),
    path("outreach/<int:pk>/result/", outreach_result, name="outreach-result"),
    path("outreach/<int:pk>/video/", outreach_video_result, name="outreach-video"),
    path("outreach/<int:pk>/hold/", outreach_hold, name="outreach-hold"),
    path("outreach/<int:pk>/release/", outreach_release, name="outreach-release"),
    path("auth/telegram/", telegram_auth, name="telegram-auth"),
    path("telegram/webhook/", telegram_webhook, name="telegram-webhook"),
    path("home/bot/webhook/", home_bot_webhook, name="home-bot-webhook"),
    path("me/", me, name="me"),
    path("categories/", categories, name="categories"),
    path("locations/", locations, name="locations"),
    path("bot/sync-user/", bot_sync_user, name="bot-sync-user"),
    path("bot/requests/", bot_create_request, name="bot-create-request"),
    path("bot/courier/update/", bot_courier_update, name="bot-courier-update"),
    path("bot/users/<int:telegram_user_id>/summary/", bot_user_summary, name="bot-user-summary"),
    path("", include(router.urls)),
]
