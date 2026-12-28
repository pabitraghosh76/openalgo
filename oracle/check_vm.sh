#!/usr/bin/env bash
# Run on the Mac:  bash ~/options-trader/oracle/check_vm.sh
# One-screen health check of the Oracle VM: services, ports, memory, strategy processes, recent logs.
VM="${VM_IP:?Set VM_IP to the server public address first, e.g. export VM_IP=203.0.113.10}"
KEY=~/options-trader/oracle/openalgo_micro_key
ssh -i $KEY -o ConnectTimeout=15 ubuntu@$VM 'bash -s' <<'EOF'
echo "== $(date '+%d-%b %H:%M:%S %Z')   uptime:$(uptime -p)"
echo "== services"; for s in openalgo openalgo-pages; do printf "  %-16s %s\n" $s "$(systemctl is-active $s)"; done
echo "== listening"; sudo ss -ltn | awk 'NR>1{print "  "$4}' | grep -E ':(5000|8080|8765|22)$'
echo "== http"; for u in http://127.0.0.1:5000/ http://127.0.0.1:8080/; do printf "  %-28s %s\n" $u "$(curl -s -o /dev/null -w '%{http_code}' $u)"; done
echo "== memory (MB)"; free -m | awk 'NR==2{printf "  RAM used %d / %d (avail %d)\n",$3,$2,$7} NR==3{printf "  swap used %d / %d\n",$3,$2}'
echo "== load"; cat /proc/loadavg | awk '{print "  1m "$1"  5m "$2"  15m "$3}'
echo "== strategy processes"
ps -eo rss,etime,cmd | grep -E 'strategies/(scripts/)?[a-z_0-9]+\.py' | grep -v grep | awk '{printf "  %5d MB  %8s  %s\n",$1/1024,$2,$NF}'
[ -z "$(ps -eo cmd | grep -E 'strategies/(scripts/)?[a-z_0-9]+\.py' | grep -v grep)" ] && echo "  (none running)"
echo "== latest strategy logs"
for f in $(ls -t ~/options-trader/openalgo/log/strategies/*.log 2>/dev/null | head -3); do echo "  -- $(basename $f)"; tail -n 3 "$f" | sed 's/^/     /'; done
echo "== openalgo service log (last 5)"; sudo journalctl -u openalgo -n 5 --no-pager -o cat | sed 's/^/  /'
echo "== pages"; ls -l --time-style='+%H:%M' ~/options-trader/strategies/state_positional/payoff.html ~/options-trader/strategies/state_smc/chart.html 2>/dev/null | awk '{print "  "$6"  "$7}'
EOF
