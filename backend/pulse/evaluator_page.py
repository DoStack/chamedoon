"""Evaluator page numbers: scorecard per agent per week, judge summary, A/B changes, labeling queue, spend. Read only (Pulse role), bound SQL only."""

from __future__ import annotations

import json

from pulse.agent_page import _clip
from pulse.db import rows, value

AGENTS = ("dm", "adlane", "group_scout", "source_scout", "home_posts", "crawl", "instagram", "host_health")
NAMES = {
    "dm": "Outreach DM", "adlane": "Ad groups", "group_scout": "Group scout", "source_scout": "Source scout",
    "home_posts": "Home posts", "crawl": "Crawl", "instagram": "Instagram", "host_health": "Host health",
}
LABELED = ("dm", "home_posts")
NEEDED = 20
WEEKS = 8
QUEUE = 10
LOWER_IS_BETTER = {"removal_rate", "peer_flood", "holds", "reports", "errors", "stale_sources", "overlap_pct", "removed", "failed_publishes"}

CARD_SQL = "select agent, week_start, kpis, prior, main_kpi, na, judge from evaluator_scorecard where week_start >= (current_date - %(days)s) order by week_start desc"
CHANGE_SQL = """
select id, agent, kind, title, why, expected, status, arm, main_kpi, baseline, result, started_at, ends_at, ended_at, created_at
from evaluator_change order by id desc limit 40
"""
QUEUE_SQL = """
select s.id, s.text, s.scores, s.reasons
from evaluator_judgescore s left join evaluator_label l on l.score_id = s.id
where s.agent = %(agent)s and l.id is null order by s.id desc limit %(limit)s
"""
LABEL_SQL = "select agent, count(*) n from evaluator_label group by 1"
SPEND_SQL = "select week_start, sum(usd) usd from evaluator_spend group by 1 order by 1 desc limit 4"


def has_tables() -> bool:
    return bool(value("select count(*) from information_schema.tables where table_name = 'evaluator_scorecard'"))


def _j(v) -> dict:
    """Raw SQL hands jsonb back as text."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return {}
    return v if isinstance(v, dict) else {}


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _delta(name: str, now, before) -> dict:
    now, before = _num(now), _num(before)
    if now is None or before is None or before == 0:
        return {"text": "", "tone": "n"}
    pct = 100.0 * (now - before) / abs(before)
    if abs(pct) < 1:
        return {"text": "0%", "tone": "n"}
    better = (pct < 0) == (name in LOWER_IS_BETTER)
    return {"text": f"{'+' if pct > 0 else '−'}{abs(pct):.0f}%", "tone": "ok" if better else "warn"}


def scorecards() -> list[dict]:
    """Latest week per agent with its KPIs against the prior week, plus the main KPI over the last WEEKS weeks."""
    data = rows(CARD_SQL, {"days": WEEKS * 7})
    for r in data:
        r["kpis"], r["prior"], r["judge"] = _j(r["kpis"]), _j(r["prior"]), _j(r["judge"])
    by: dict[str, list[dict]] = {}
    for r in data:
        by.setdefault(r["agent"], []).append(r)
    out = []
    for agent in AGENTS:
        history = by.get(agent, [])
        if not history:
            out.append({"agent": agent, "name": NAMES[agent], "empty": True, "na": "No run yet", "kpis": [], "week": None, "series": []})
            continue
        last = history[0]
        kpis = [{"name": k, "label": k.replace("_", " "), "value": v, "prior": last["prior"].get(k), "delta": _delta(k, v, last["prior"].get(k)), "main": k == last["main_kpi"]}
                for k, v in (last["kpis"] or {}).items()]
        kpis.sort(key=lambda x: not x["main"])
        series = [h["kpis"].get(h["main_kpi"]) for h in reversed(history) if h["kpis"] and h["main_kpi"]]
        judge = last["judge"] or {}
        out.append({
            "agent": agent, "name": NAMES[agent], "empty": False, "week": last["week_start"], "na": last["na"], "kpis": kpis,
            "series": " · ".join("—" if v is None else str(v) for v in series[-WEEKS:]), "judge": judge,
            "criteria": sorted((judge.get("avg") or {}).items()), "worst": judge.get("worst") or [],
            "agreement": judge.get("agreement") or {},
        })
    return out


def changes() -> list[dict]:
    out = []
    for r in rows(CHANGE_SQL):
        result = _j(r["result"])
        out.append({**r, "tone": {"running": "n", "kept": "ok", "rolled_back": "warn", "failed": "warn"}.get(r["status"], "n"),
                    "status_text": r["status"].replace("_", " "), "verdict": result.get("reason") or "", "why": _clip(r["why"] or "", 200)})
    return out


def queue() -> list[dict]:
    done = {r["agent"]: r["n"] for r in rows(LABEL_SQL)}
    out = []
    for agent in LABELED:
        items = []
        for r in rows(QUEUE_SQL, {"agent": agent, "limit": QUEUE}):
            scores = _j(r["scores"])
            mean = sum(scores.values()) / len(scores) if scores else None
            items.append({"id": r["id"], "text": _clip(r["text"], 400), "mean": None if mean is None else round(mean, 1)})
        n = done.get(agent, 0)
        out.append({"agent": agent, "name": NAMES[agent], "done": n, "needed": NEEDED, "left": max(0, NEEDED - n), "items": items})
    return out


def spend() -> dict:
    data = rows(SPEND_SQL)
    return {"weeks": [{"week": r["week_start"], "usd": f"{float(r['usd']):.2f}"} for r in data], "this": f"{float(data[0]['usd']):.2f}" if data else "0.00"}


def context(agent: str = "") -> dict:
    return {"cards": scorecards(), "changes": changes(), "queue": queue(), "spend": spend()}
