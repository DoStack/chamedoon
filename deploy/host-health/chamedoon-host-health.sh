#!/bin/sh
# Chamedoon host health on bigde-vps (2026-12-11, after outage #1: disk 100% -> chamedoon-postgres died).
# Every 5 min: root disk < 90%, chamedoon-postgres / -pgbouncer / -web running (and healthy if they have a check).
# Two failures in a row -> DM via the home bot (same chat as the VM 102 external check), repeat hourly,
# one "recovered" message. Secrets in /etc/chamedoon-hosthealth.env (root 600). TEST=1 sends one test DM.
# 2026-12-18 (agent history): the log keeps 90 days (was the last 2000 lines, about 7 days), and every alert and
# recovery is also sent to Chamedoon's agent_activity table (POST /api/internal/agent-events/, EVENTS_SECRET from the
# env file). When the web app is down the event waits in $S/pending.jsonl and goes with the next run.
# Copy of the live file: deploy/host-health/chamedoon-host-health.sh in DoStack/chamedoon.
. /etc/chamedoon-hosthealth.env
S=/var/lib/chamedoon-hosthealth; mkdir -p $S
FAIL=""
D=$(df --output=pcent / | tail -1 | tr -dc 0-9); [ "$D" -lt 90 ] || FAIL="$FAIL disk=${D}%"
for c in chamedoon-postgres chamedoon-pgbouncer chamedoon-web; do
  st=$(docker inspect -f '{{.State.Status}}{{if .State.Health}}/{{.State.Health.Status}}{{end}}' $c 2>/dev/null || echo missing)
  case "$st" in running|running/healthy) ;; *) FAIL="$FAIL $c=$st" ;; esac
done
send() { curl -s -m 20 -o /dev/null "https://api.telegram.org/bot$TOKEN/sendMessage" --data-urlencode "chat_id=$CHAT" --data-urlencode "text=$1"; }
event() {  # $1 action/outcome (alert|recovered), $2 minutes failing, $3 what failed
  NOW=$(date -u +%FT%TZ)
  printf '{"agent":"host_health","ext_id":"hh-%s-%s","ts":"%s","actor":"bigde-vps","action":"%s","outcome":"%s","target_kind":"host","target_label":"bigde-vps","reason":"%s","metrics":{"disk":%s,"minutes":%s}}\n' \
    "$(date -u +%s)" "$1" "$NOW" "$1" "$1" "$(echo "$3" | sed 's/^ //; s/["\\]//g')" "${D:-0}" "$2" >> $S/pending.jsonl
}
flush() {
  [ -s $S/pending.jsonl ] && [ -n "${EVENTS_SECRET:-}" ] || return 0
  BODY=$(printf '{"events":[%s]}' "$(tail -n 150 $S/pending.jsonl | paste -sd, -)")
  CODE=$(curl -s -m 20 -o /dev/null -w '%{http_code}' --resolve chamedoon.info:443:127.0.0.1 -X POST https://chamedoon.info/api/internal/agent-events/ \
    -H 'Content-Type: application/json' -H "X-Agent-Events-Secret: $EVENTS_SECRET" --data "$BODY" || true)
  [ "$CODE" = 200 ] && : > $S/pending.jsonl
}
if [ "${TEST:-0}" = 1 ]; then send "🧪 تست هشدار سرور چمدون: دیسک ${D}%،${FAIL:- دیتابیس و وب سالم}"; exit 0; fi
N=$(cat $S/fails 2>/dev/null || echo 0)
if [ -n "$FAIL" ]; then
  N=$((N+1)); echo $N > $S/fails
  echo "$(date -u +%FT%TZ) FAIL$FAIL" >> $S/log
  if [ $N -eq 2 ] || [ $((N % 12)) -eq 0 ]; then
    send "🚨 چمدون سرور: مشکل روی bigde-vps ($((N*5)) دقیقه).$FAIL"; event alert $((N*5)) "$FAIL"
  fi
else
  if [ "$N" -ge 2 ]; then
    send "✅ چمدون سرور: دیسک و دیتابیس دوباره سالم‌اند (دیسک ${D}%)."; event recovered $((N*5)) "ok"
  fi
  echo 0 > $S/fails; echo "$(date -u +%FT%TZ) ok disk=${D}%" >> $S/log
fi
flush
tail -n 26000 $S/log > $S/log.n && mv $S/log.n $S/log
