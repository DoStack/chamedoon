"""The weekly job: KPIs, judge, diagnose, apply, report. Everything but the KPIs can be switched off or fail without losing the scorecard."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from django.utils import timezone

from evaluator import changes, judge, kpis
from evaluator.models import AGENTS, Change, Scorecard

logger = logging.getLogger(__name__)


def week_key(now: datetime) -> date:
    return kpis.monday_of(now.astimezone(kpis.TZ).date())


def scorecards(now: datetime | None = None) -> list[Scorecard]:
    """Collect this week (rolling 7 days) against the 7 days before; one row per agent, rewritten when run again."""
    now = now or timezone.now()
    week = week_key(now)
    s, e = now - timedelta(days=7), now
    ps = s - timedelta(days=7)
    out = []
    for agent in AGENTS:
        this = kpis.collect(agent, s, e)
        if "na" in this:
            card, _ = Scorecard.objects.update_or_create(agent=agent, week_start=week, defaults={"kpis": {}, "prior": {}, "main_kpi": "", "na": this["na"]})
        else:
            prior = kpis.collect(agent, ps, s)
            card, _ = Scorecard.objects.update_or_create(
                agent=agent,
                week_start=week,
                defaults={"kpis": this["kpis"], "prior": prior.get("kpis", {}), "main_kpi": this["main"], "na": ""},
            )
        out.append(card)
    return out


def run_week(now: datetime | None = None, *, use_judge: bool = True, use_changes: bool = True) -> dict:
    now = now or timezone.now()
    week = week_key(now)
    report: dict = {"week": week.isoformat(), "judge": {}, "changes": {}}
    cards = scorecards(now)
    s, e = now - timedelta(days=7), now
    if use_judge:
        for agent in judge.RUBRICS:
            try:
                report["judge"][agent] = judge.judge_agent(agent, week, s, e)
            except Exception:
                logger.exception("evaluator_judge_failed agent=%s", agent)
                report["judge"][agent] = {"scored": 0, "stopped": "error"}
            summary = judge.summary(agent, week)
            Scorecard.objects.filter(agent=agent, week_start=week).update(judge={**summary, "agreement": judge.agreement(agent)} if summary else {})
    if use_changes:
        try:
            report["changes"]["closed"] = changes.tick(now)
            report["changes"]["proposed"] = changes.propose(week)
            report["changes"]["started"] = [c.pk for c in changes.apply_pending(week)]
        except Exception:
            logger.exception("evaluator_changes_failed")
            report["changes"]["error"] = True
    report["spent_usd"] = float(judge.spent(week))
    report["cards"] = len(cards)
    return report
