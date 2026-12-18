"""Template tags of the Outreach console forms: the hidden fields every form carries, and the permission check that hides a button."""

from __future__ import annotations

from django import template
from django.utils.html import format_html, format_html_join

from config import console_token
from outreach import console

register = template.Library()


@register.simple_tag(takes_context=True)
def console_fields(context, action, target=""):
    """Hidden inputs of one form: action, target, where to come back to, and the signed pass for this admin."""
    user = context.get("console_user")
    target = str(target)
    token = console_token.make(user.pk, action, target) if user else ""
    return format_html_join(
        "",
        '<input type="hidden" name="{}" value="{}">',
        (("action", action), ("target", target), ("next", context.get("console_next", "")), ("pass", token)),
    )


@register.simple_tag(takes_context=True)
def can(context, action, target=""):
    """True when this admin may run the action. Only hides the button: the main site checks again on every post."""
    user = context.get("console_user")
    try:
        return bool(user and console.allowed(user, action, str(target)))
    except Exception:  # noqa: BLE001 - a broken check must not break the page; the server still refuses
        return False




@register.simple_tag(takes_context=True)
def act(context, action, target, label, tone="", **extra):
    """One small form with one button. Extra keyword arguments become hidden inputs (value="on", hours="24"). Empty when not allowed."""
    if not can(context, action, target):
        return ""
    hidden = format_html_join("", '<input type="hidden" name="{}" value="{}">', ((k, str(v)) for k, v in extra.items()))
    return format_html(
        '<form method="post" action="{}" class="cf">{}{}<button class="btn {}" type="submit">{}</button></form>',
        context.get("act_url", ""),
        console_fields(context, action, target),
        hidden,
        tone,
        label,
    )
