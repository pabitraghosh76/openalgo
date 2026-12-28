#!/usr/bin/env bash
# Run on the Mac:  bash ~/options-trader/oracle/push_strategies.sh
# Copies ONLY the strategy code from the Mac master copies to the Oracle VM:
#   - the VM master copies in ~/options-trader/strategies/
#   - the hosted copies that the OpenAlgo Python page runs (openalgo/strategies/scripts/<name>_<timestamp>.py)
# It never touches campaign state, the database, logs or .env on the VM.
set -euo pipefail
VM="${VM_IP:?Set VM_IP to the server public address first, e.g. export VM_IP=203.0.113.10}"
KEY=~/options-trader/oracle/openalgo_micro_key
SRC=~/options-trader/strategies
FILES="nifty_st_positional.py nifty_smc_buyer.py iron_fly_monthly.py iron_fly_tight.py"

cd "$SRC"
for f in $FILES; do python3 -m py_compile "$f"; done
scp -q -i "$KEY" $FILES STRATEGY.md ubuntu@$VM:~/options-trader/strategies/

ssh -i "$KEY" ubuntu@$VM 'bash -s' <<'EOF'
set -e
cd ~/options-trader
for f in nifty_st_positional nifty_smc_buyer iron_fly_monthly iron_fly_tight; do
  python3 -m py_compile strategies/$f.py
  hosted=$(ls openalgo/strategies/scripts/${f}_2*.py 2>/dev/null | head -1)
  if [ -z "$hosted" ]; then echo "  $f: no hosted copy on the VM (not uploaded on its Python page)"; continue; fi
  cp "$hosted" "strategies/.hosted_backup_$(basename "$hosted")"
  cp strategies/$f.py "$hosted"
  python3 -m py_compile "$hosted"
  echo "  $f: hosted copy updated -> $(basename "$hosted")  ($(wc -c < "$hosted") bytes, $(md5sum < "$hosted" | cut -c1-8))"
done
running=$(ps -eo cmd | grep -E 'strategies/scripts/.*\.py' | grep -v grep || true)
if [ -n "$running" ]; then
  echo "  NOTE: a strategy is running right now and keeps the OLD code until it is restarted (Python page: Stop, then Start):"
  echo "$running" | sed 's/^/    /'
else
  echo "  no strategy is running: the new code is used from the next scheduled start"
fi
echo "  campaign state on the VM: $(ls strategies/state_positional/campaign.json 2>/dev/null && echo '(open campaign kept)' || echo 'no open campaign')"
echo "  iron fly state on the VM: $(ls strategies/state_ironfly/*.json 2>/dev/null | xargs -n1 basename 2>/dev/null | tr '\n' ' ')"
echo "  tight iron fly state on the VM: $(ls strategies/state_ironfly_tight/*.json 2>/dev/null | xargs -n1 basename 2>/dev/null | tr '\n' ' ')"
EOF
