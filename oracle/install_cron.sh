#!/usr/bin/env bash
# Runs ON the server (after setup_vm.sh). Idempotent. Installs the three scheduled jobs:
#   16:00 Mon-Fri  restart OpenAlgo            (swap grows about 80 MB an hour during a session on a 1 GB box)
#   16:00 Mon-Fri  restart the pages server    (python http.server never frees threads; at 300 threads it
#                                               used up the 256-thread cap OpenAlgo puts on strategies and
#                                               every strategy crashed at start, 4-28 Dec 2026)
#   08:45 Mon-Fri  auto_login.py               (OpenAlgo sign-in + Shoonya login + master contract check)
# Times are server local time; setup_vm.sh sets the timezone to Asia/Kolkata.
set -euo pipefail
sudo tee /etc/cron.d/openalgo-restart >/dev/null <<CRON
0 16 * * 1-5 root /usr/bin/systemctl restart openalgo
0 16 * * 1-5 root /usr/bin/systemctl restart openalgo-pages
CRON
sudo tee /etc/cron.d/openalgo-login >/dev/null <<CRON
45 8 * * 1-5 $USER /usr/bin/python3 $HOME/options-trader/oracle/auto_login.py >> $HOME/options-trader/oracle/auto_login.log 2>&1
CRON
command -v cron >/dev/null || sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq cron >/dev/null
sudo systemctl enable --now cron >/dev/null 2>&1 || true
cat /etc/cron.d/openalgo-restart /etc/cron.d/openalgo-login
[ -f "$HOME/options-trader/oracle/.openalgo_login" ] || echo "NOTE: create ~/options-trader/oracle/.openalgo_login (see docs/BUILD_AND_DEPLOY.md, step 9) or the 08:45 login does nothing."
