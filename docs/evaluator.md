# Agent evaluator

Weekly scorecard per agent (dm, adlane, group_scout, source_scout, home_posts, crawl, instagram, host_health). KPIs from SQL decide; a Sonnet rubric judge only explains. Spec: hub `AGENT-EVALUATOR-PROPOSAL-2026-12-18.md`.

## Jobs (host crontab on bigde-vps, times UTC = Toronto EST + 5h; shift 1 h in summer)

    0 9 * * 0   flock -n /tmp/evaluator.lock docker exec chamedoon-web python manage.py evaluator_week   >> /var/log/evaluator.log 2>&1
    30 13 * * 1 docker exec chamedoon-web python manage.py evaluator_report >> /var/log/evaluator.log 2>&1
    5 */6 * * * flock -n /tmp/evaluator.lock docker exec chamedoon-web python manage.py evaluator_tick   >> /var/log/evaluator.log 2>&1

- `evaluator_week [--no-judge] [--no-changes]`: scorecards, judge, last week's A/B verdicts, new proposals, start safe changes.
- `evaluator_report [--print]`: Persian summary to Mohammad (`tell_mohammad`).
- `evaluator_tick [--stop-all]`: ends due changes (keep or roll back) and rolls back on stop rules (PEER_FLOOD, ban in treated city).

## Safety
- Spend capped at `EVALUATOR_WEEKLY_USD` (5); at the cap it is report-only. Model: `EVALUATOR_MODEL` (Sonnet).
- Auto changes: `scout_keywords`, `source_off` only. Everything else is stored as `proposal_only`.
- Judge scores never drive a change until it agrees with Mohammad's 20 labels at 80%+.
- Stop everything: Pulse > Evaluator > Stop all, or `manage.py evaluator_tick --stop-all`.
- Rollback of the feature: stop crons, `manage.py migrate evaluator zero`, remove app from INSTALLED_APPS.
