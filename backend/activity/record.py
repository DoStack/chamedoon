"""Write one AgentEvent. Never raises: a monitoring row must never stop the work it describes."""

from __future__ import annotations

import logging
from datetime import datetime

from django.db import IntegrityError, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


def record(agent: str, action: str, outcome: str, *, actor: str = "", target_kind: str = "", target_id: str = "", target_label: str = "",
           metrics: dict | None = None, link: str = "", reason: str = "", ext_id: str = "", ts: datetime | None = None):
    from activity.models import AgentEvent

    try:
        with transaction.atomic():
            return AgentEvent.objects.create(
                ts=ts or timezone.now(), agent=agent[:16], action=action[:32], outcome=outcome[:16], actor=actor[:64],
                target_kind=target_kind[:16], target_id=str(target_id)[:64], target_label=target_label[:160],
                metrics=metrics or {}, link=link[:300], reason=(reason or "")[:500], ext_id=ext_id[:80],
            )
    except IntegrityError:
        return None  # same ext_id sent twice
    except Exception:  # noqa: BLE001
        logger.exception("activity: could not record %s %s", agent, action)
        return None
