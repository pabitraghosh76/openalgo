#!/usr/bin/env bash
# Run on the Mac:  bash ~/options-trader/oracle/deploy_from_mac.sh
# FULL (re)install of the project on the VM. For code changes use push_strategies.sh instead.
# The VM is the live host: its campaign state, database and hosted strategy copies are NEVER
# overwritten by this script (they are excluded below, and nothing on the VM is deleted).
set -euo pipefail
VM="${VM_IP:?Set VM_IP to the server public address first, e.g. export VM_IP=203.0.113.10}"
KEY=~/options-trader/oracle/openalgo_micro_key
SSH="ssh -i $KEY -o StrictHostKeyChecking=accept-new ubuntu@$VM"
chmod 600 $KEY
$SSH 'mkdir -p ~/options-trader; command -v rsync >/dev/null || (sudo apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq rsync >/dev/null)'
rsync -az -e "ssh -i $KEY" \
  --exclude '.venv' --exclude 'node_modules' --exclude '__pycache__' --exclude 'log/' --exclude '.env' --exclude '.env.mac' \
  --exclude 'state_*/' --exclude 'scans/' --exclude 'openalgo/db/' --exclude 'openalgo/strategies/' --exclude 'openalgo/keys/' \
  --exclude 'oracle/openalgo_micro_key' --exclude 'Claude outputs' \
  ~/options-trader/openalgo ~/options-trader/strategies ~/options-trader/oracle ubuntu@$VM:~/options-trader/
$SSH "bash ~/options-trader/oracle/setup_vm.sh $VM"
