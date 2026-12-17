"""The group agent: finds Persian city groups, reads their rules, joins slowly, answers one real question or shares one
home, and checks what happened (autopilot brief 2026-12-17). The backend decides everything; the worker only talks to
Telegram. Every limit is a constant in `limits.py` and every state change is stored with its reason."""
