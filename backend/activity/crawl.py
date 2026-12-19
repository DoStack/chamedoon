"""Crawl run log: one AgentEvent per source per run (housing reader, courier reader) and one per convert run.

Before this, HomeSource / MarketIngestState kept only the last run and its last error, so every run overwrote the one
before. The numbers here are what the run itself returned; nothing is re-read.
"""

from __future__ import annotations

from activity.record import record

NUMBERS = ("created", "updated", "pages", "imported", "skipped", "duplicates", "failed", "processed", "converted", "remaining", "scanned")


def _numbers(outcome: dict) -> dict:
    return {key: outcome[key] for key in NUMBERS if isinstance(outcome.get(key), (int, float)) and not isinstance(outcome.get(key), bool)}


def source_run(reader: str, username: str, outcome: dict) -> None:
    """reader: housing or courier. outcome: what the reader returned for this source."""
    if outcome.get("deferred"):
        result, reason = "skipped", "time budget"
    elif outcome.get("skipped") and isinstance(outcome.get("skipped"), str):
        result, reason = "skipped", outcome["skipped"]
    elif outcome.get("error") or outcome.get("ok") is False:
        result, reason = "failed", str(outcome.get("error") or "failed")
    else:
        result, reason = "ok", ""
    metrics = _numbers(outcome)
    if outcome.get("backfill_complete") is not None:
        metrics["backfill_complete"] = bool(outcome["backfill_complete"])
    record("crawl", "read_source", result, actor=f"{reader} reader", target_kind="source", target_id=username, target_label=f"@{username}",
           metrics=metrics, link=f"https://t.me/{username}" if username else "", reason=reason)


def run_failed(reader: str, error: str) -> None:
    record("crawl", "read_run", "failed", actor=f"{reader} reader", target_kind="run", reason=error)


def convert_run(run: dict) -> None:
    migrated = run.get("migrate") if isinstance(run.get("migrate"), dict) else {}
    ok = bool(run.get("ok"))
    record("crawl", "convert", "ok" if ok else "failed", actor="courier convert", target_kind="run", target_label=f"last {run.get('days') or '?'} days",
           metrics=_numbers(migrated), reason="" if ok else str(run.get("error") or run.get("result") or "failed"))
