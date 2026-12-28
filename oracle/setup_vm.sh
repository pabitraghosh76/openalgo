#!/usr/bin/env bash
# Runs ON the Oracle VM (Ubuntu 24.04 Minimal, 1 GB). Idempotent.
set -euo pipefail
VM_IP="$(curl -s --max-time 5 http://169.254.169.254/opc/v1/vnics/ | python3 -c 'import sys,json;print(json.load(sys.stdin)[0]["publicIp"])' 2>/dev/null || echo "$1")"
echo "== public IP: $VM_IP"

echo "== timezone + swap"
sudo timedatectl set-timezone Asia/Kolkata
if ! swapon --show | grep -q swapfile; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  grep -q /swapfile /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi
echo 'vm.swappiness=20' | sudo tee /etc/sysctl.d/90-swap.conf >/dev/null; sudo sysctl -q -p /etc/sysctl.d/90-swap.conf

echo "== packages"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git curl ca-certificates build-essential netfilter-persistent iptables-persistent >/dev/null

echo "== firewall: allow 5000 (OpenAlgo) and 8080 (strategy pages); Oracle images block everything but 22 inside the OS"
for PORT in 5000 8080; do
  if ! sudo iptables -C INPUT -p tcp --dport $PORT -j ACCEPT 2>/dev/null; then
    REJ=$(sudo iptables -L INPUT -n --line-numbers | awk '/REJECT/{print $1; exit}')
    sudo iptables -I INPUT "${REJ:-1}" -p tcp --dport $PORT -j ACCEPT
  fi
done
sudo netfilter-persistent save >/dev/null

echo "== uv"
if ! command -v uv >/dev/null; then curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null; fi
export PATH="$HOME/.local/bin:$PATH"

cd "$HOME/options-trader/openalgo"
echo "== .env for the VM (backup kept as .env.mac)"
cp -n .env .env.mac
python3 - "$VM_IP" <<'PY'
import re,sys
ip=sys.argv[1]; s=open('.env').read()
def setk(k,v):
    global s
    s=re.sub(rf"^{k}\s*=.*$", f"{k}={v}", s, flags=re.M)
setk("FLASK_HOST_IP","'0.0.0.0'")
setk("HOST_SERVER",f"'http://{ip}:5000'")
setk("REDIRECT_URL",f"'http://{ip}:5000/shoonya/callback'")
setk("WEBSOCKET_URL",f"'ws://{ip}:8765'")
setk("WEBSOCKET_HOST","'0.0.0.0'")
setk("CORS_ALLOWED_ORIGINS",f"'http://{ip}:5000'")
open('.env','w').write(s)
PY

echo "== python env (first time takes several minutes on this box)"
uv python install 3.12 >/dev/null 2>&1 || true
uv sync --frozen 2>&1 | tail -2

echo "== allow Flask-SocketIO's Werkzeug server without a TTY (systemd)"
grep -q "allow_unsafe_werkzeug" app.py || sed -i 's/socketio.run(app, host=host_ip, port=port, debug=debug, reloader_options=reloader_options)/socketio.run(app, host=host_ip, port=port, debug=debug, reloader_options=reloader_options, allow_unsafe_werkzeug=True)/' app.py

echo "== systemd services"
sudo tee /etc/systemd/system/openalgo.service >/dev/null <<UNIT
[Unit]
Description=OpenAlgo
After=network-online.target
Wants=network-online.target
[Service]
User=$USER
WorkingDirectory=$HOME/options-trader/openalgo
Environment=PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin
Environment=TZ=Asia/Kolkata
ExecStart=$HOME/.local/bin/uv run app.py
Restart=always
RestartSec=10
MemoryHigh=850M
[Install]
WantedBy=multi-user.target
UNIT
sudo tee /etc/systemd/system/openalgo-pages.service >/dev/null <<UNIT
[Unit]
Description=Strategy pages (payoff / chart html) on :8080
After=network-online.target
[Service]
User=$USER
WorkingDirectory=$HOME/options-trader/strategies
ExecStart=/usr/bin/python3 -m http.server 8080 --bind 0.0.0.0
Restart=always
[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now openalgo-pages
sudo systemctl enable openalgo && sudo systemctl restart openalgo
sleep 60; sudo systemctl --no-pager status openalgo | head -5
curl -s -o /dev/null -w "local http %{http_code}\n" http://127.0.0.1:5000/ || true
echo "== done. OpenAlgo: http://$VM_IP:5000   pages: http://$VM_IP:8080/state_positional/payoff.html  http://$VM_IP:8080/state_smc/chart.html"
free -m | head -2
