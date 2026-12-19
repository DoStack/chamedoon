"""Agent activity: one read model of what every Chamedoon agent did (Mohammad 2026-12-18).

`activity_agentevent` holds what no other table keeps: crawl runs, Instagram agent events (VM 101), host-health alerts.
The Postgres view `agent_activity` joins it with the tables that already record the work (DMs, ad forwards, Group Scout,
home posts, and Source Scout once its tables exist) into one shape: ts, agent, actor, action, target, outcome, metrics,
link, reason, ref. Pulse (`pulse_ro`) and later the weekly evaluator read only the view.
"""
