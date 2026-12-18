"""Every inbound DM to any agent account gets an answer through the existing DM agent.

The DM agent already answers; this is the net under it. An inbound line that is marked handled, has no outgoing line
after it and no recorded decision (action) was lost somewhere: it goes back to the agent once. Accounts on a first-message
hold are covered the same: the hold limits first messages only, replies are always allowed.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db.models import Exists, OuterRef

from outreach.models import OutreachHealthEvent, OutreachTurn, TurnDirection, TurnStatus

LOOKBACK = timedelta(hours=48)
GRACE = timedelta(minutes=15)


def missed(now: datetime) -> list[OutreachTurn]:
    later = OutreachTurn.objects.filter(conversation=OuterRef("conversation"), direction=TurnDirection.OUT, created_at__gte=OuterRef("created_at"))
    return list(
        OutreachTurn.objects.filter(direction=TurnDirection.IN, status=TurnStatus.DONE, action="", created_at__gte=now - LOOKBACK, created_at__lte=now - GRACE)
        .exclude(conversation__state="stopped")
        .exclude(action_detail__has_key="coverage_retry")
        .annotate(answered=Exists(later))
        .filter(answered=False)
        .select_related("conversation__account")[:20]
    )


def run(now: datetime) -> int:
    """Send missed inbound lines back to the agent (once each) and log it. Returns how many."""
    turns = missed(now)
    for turn in turns:
        OutreachTurn.objects.filter(pk=turn.pk).update(status=TurnStatus.PENDING, reply_due_at=now, action_detail={**(turn.action_detail or {}), "coverage_retry": True})
    if turns:
        names = ", ".join(sorted({t.conversation.account.name for t in turns}))
        OutreachHealthEvent.objects.create(key="dm_coverage", detail=f"{len(turns)} inbound DMs had no answer; sent back to the DM agent ({names})")
    return len(turns)
