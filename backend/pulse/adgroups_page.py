"""Pulse, ad groups lane (brief 2026-12-17): the groups Mohammad marked «قابل تبلیغ», what monis forwarded into each, and which
post kind works. Read only: the numbers come from `adminyar.adgroups.report` inside a read-only transaction. Per-group views
are not available from Telegram (a forwarded copy shows the channel post's own counter); results are 24 h estimates of the
channel minus its normal rate, shared by forwards that overlap. The page says so."""

from __future__ import annotations

from django.db import connection, transaction
from django.utils import timezone

from adminyar.adgroups import report, winner
from adminyar.models import AdForward, AdForwardStatus
from pulse.views import _local, _render, staff_only

KIND_LABEL = {"single": "single home", "three": "three homes", "demand": "demand (Germany)", "weekly": "weekly market", "country": "country weekly"}


@staff_only
def ad_groups(request):
    now = timezone.now()
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
        state = report.state_or_default()
        groups = report.group_rows(now)
        kinds = report.kind_rows(now)
        recent = list(AdForward.objects.select_related("group", "channel").order_by("-due_at", "-id")[:40])
        planned = AdForward.objects.filter(status=AdForwardStatus.PENDING).count()
        missed = report.missed_today(now)
    for g in groups:
        g.last_local, g.next_local = _local(g.last_at), _local(g.next_due)
    for r in recent:
        r.due_local, r.done_local = _local(r.due_at), _local(r.done_at)
    ranking = [(sc, [(KIND_LABEL.get(k.kind, k.kind), k) for k in rows]) for sc, rows in kinds.items()]
    return _render(request, "ad_groups.html", "ad_groups", "Ad groups", state=state, lane=report.lane_status(state, now), decision=report.decision_text(state),
                   groups=groups, ranking=ranking, recent=recent, planned=planned, missed=missed, min_forwards=winner.MIN_FORWARDS, min_days=winner.MIN_DAYS)
