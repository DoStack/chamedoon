#!/bin/sh
# One-time (2026-12-18): turn the alert streaks still in /var/lib/chamedoon-hosthealth/log into events
# (alert at the 2nd failure in a row, recovered at the next ok), the same rule the script uses. Prints JSON lines.
awk '
{ ts=$1; st=$2 }
st=="FAIL" { n++; if (n==2) { why=$0; sub(/^[^ ]+ FAIL /,"",why); gsub(/["\\]/,"",why); d=why; if (match(why,/disk=[0-9]+/)) d=substr(why,RSTART+5,RLENGTH-5); else d=0;
  printf "{\"agent\":\"host_health\",\"ext_id\":\"hh-bf-%s-alert\",\"ts\":\"%s\",\"actor\":\"bigde-vps\",\"action\":\"alert\",\"outcome\":\"alert\",\"target_kind\":\"host\",\"target_label\":\"bigde-vps\",\"reason\":\"%s\",\"metrics\":{\"disk\":%s,\"minutes\":10}}\n", ts, ts, why, d } next }
st=="ok" { if (n>=2) { d=$3; sub(/disk=/,"",d); sub(/%/,"",d);
  printf "{\"agent\":\"host_health\",\"ext_id\":\"hh-bf-%s-recovered\",\"ts\":\"%s\",\"actor\":\"bigde-vps\",\"action\":\"recovered\",\"outcome\":\"recovered\",\"target_kind\":\"host\",\"target_label\":\"bigde-vps\",\"reason\":\"ok\",\"metrics\":{\"disk\":%s,\"minutes\":%d}}\n", ts, ts, d, n*5 } n=0 }
' /var/lib/chamedoon-hosthealth/log
