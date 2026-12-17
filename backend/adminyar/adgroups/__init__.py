"""The ad-groups lane (Mohammad, 2026-12-17): one real forward a day from our channel into each group marked «قابل تبلیغ»
in the tracker sheet, sent by monis. Only the forward, no line or link next to it (2026-12-01 rule).

    sync.py     the sheet -> TargetGroup.ad_allowed (read only; the sheet is never written)
    plan.py     the day's forwards: which post kind per group (rotation), when (group's clock, quiet hours), who may go now
    results.py  what the worker reports -> ForwardLog, and the stop rules
    winner.py   yield per kind, the winner rule, the re-test rule
    report.py   the numbers for Pulse and the daily report

Measurement is the existing forward-attribution (adminyar.forwards, tg_archive); this lane adds the kind and the 1 h check.
Spec: projects/chamedoon/exec/CONTENT-SPEC.md section 2.7.
"""

from __future__ import annotations

ACCOUNT = "monis"
