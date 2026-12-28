# Build and deploy from nothing

This guide rebuilds the whole setup on a new server. It was written from the Oracle Cloud build that is running today; the AWS section lists what differs. The AWS path has not been built by us, so treat its details as a checklist to confirm, not as tested steps.

Two machines are involved:

- **Your computer** (a Mac in our case): holds the master copy of this folder at `~/options-trader`, and pushes code to the server.
- **The server**: runs OpenAlgo and the strategies all day.

All scripts assume the folder is `~/options-trader` on both machines and the server user is `ubuntu`.

## 0. What you need before starting

- A Shoonya (Finvasia) trading account with API access and app-based TOTP switched on.
- From the Shoonya API Key page: user id, vendor/client id and the secret code. You also need the account password and the TOTP secret (the text behind the QR code) for the browser-free login.
- A Telegram account, for alerts.
- A server: Ubuntu 24.04, 1 GB RAM is enough with 2 GB swap (that is what we run), 2 GB is more comfortable. Choose the Mumbai region for low delay to the exchanges.

## 1. Folder layout on your computer

```bash
git clone https://github.com/pabitraghosh76/openalgo.git ~/options-trader     # this repository
cd ~/options-trader
git clone --filter=blob:none https://github.com/marketcalls/openalgo.git
cd openalgo && git checkout a1b9e32506bce21403a8614dddeed0ab61fd519a    # the commit everything here was built against
```

Result:

```
~/options-trader/
  openalgo/      upstream OpenAlgo, pinned commit, plus the two local changes below (ignored by git)
  strategies/    our programs
  oracle/        server scripts and the SSH key
  docs/
```

A newer OpenAlgo commit may work, but the login patch and `auto_login.py` depend on OpenAlgo's sign-in routes, which change between versions. Re-test both after any upgrade.

## 2. Local changes to OpenAlgo

1. **Shoonya login without a browser.** Follow `strategies/patches/README.md`: copy `direct_login.py` to `openalgo/broker/shoonya/api/` and apply `brlogin-shoonya-direct-login.patch`.
2. **Run under systemd.** `setup_vm.sh` adds `allow_unsafe_werkzeug=True` to the `socketio.run(...)` call in `app.py` on the server. Without it the app refuses to start when it has no terminal.

## 3. Create `openalgo/.env`

```bash
cd ~/options-trader/openalgo && cp .sample.env .env && chmod 600 .env
```

Set these in `.env` (values shown are placeholders):

| Key | Value |
|---|---|
| `BROKER_API_KEY` | `'YOUR_SHOONYA_USERID:::YOUR_CLIENT_ID'` |
| `BROKER_API_SECRET` | the Shoonya secret code |
| `SHOONYA_DIRECT_LOGIN` | `'TRUE'` |
| `SHOONYA_PASSWORD` | the Shoonya account password |
| `SHOONYA_TOTP_SECRET` | the TOTP secret (base32 text) |
| `SHOONYA_IMEI` | any fixed identifier string |
| `APP_KEY`, `API_KEY_PEPPER` | leave blank; OpenAlgo generates them on first start |

`setup_vm.sh` rewrites the address keys for the server (`FLASK_HOST_IP`, `HOST_SERVER`, `REDIRECT_URL`, `WEBSOCKET_URL`, `WEBSOCKET_HOST`, `CORS_ALLOWED_ORIGINS`), so leave those at their defaults.

Storing the password and TOTP secret on disk turns two-factor login into something kept on that machine. Keep `.env` at mode 600, never copy it anywhere else, and re-enrol TOTP at Shoonya if it may have leaked.

## 4. Create the server (Oracle Cloud, as built)

- Shape `VM.Standard.E2.1.Micro` (1 GB RAM), image Ubuntu 24.04 Minimal, region Mumbai, with a public IPv4 address.
- Create an SSH key pair and save the private key as `~/options-trader/oracle/openalgo_micro_key` (`chmod 600`).
- In the subnet's security list, add ingress rules for TCP 22, 5000 (OpenAlgo) and 8080 (strategy pages). Limit the source addresses to your own if you can.
- Oracle's Ubuntu images also block ports inside the operating system; `setup_vm.sh` opens 5000 and 8080 there.

## 5. Tell Shoonya about the server

On the Shoonya API Key page set:

- URL (redirect): `http://SERVER_IP:5000/shoonya/callback`
- Primary IP address: the server's public IP

If the IP is wrong, Shoonya's login shows "Access Restricted for API Only Users".

## 6. First deployment

```bash
export VM_IP=SERVER_IP                      # every script in oracle/ reads this
KEY=~/options-trader/oracle/openalgo_micro_key
ssh -i $KEY ubuntu@$VM_IP 'mkdir -p ~/options-trader/openalgo'
scp -i $KEY ~/options-trader/openalgo/.env ubuntu@$VM_IP:~/options-trader/openalgo/.env    # one time only
bash ~/options-trader/oracle/deploy_from_mac.sh
```

`deploy_from_mac.sh` copies `openalgo/`, `strategies/` and `oracle/` to the server (never `.env`, the database, state folders or the SSH key) and then runs `setup_vm.sh` there. `setup_vm.sh`:

- sets the timezone to Asia/Kolkata and adds a 2 GB swap file with swappiness 20;
- installs git, curl, build tools and `uv`; installs Python 3.12 and the OpenAlgo dependencies (several minutes on a 1 GB box);
- opens ports 5000 and 8080 in the operating-system firewall;
- rewrites the address keys in `.env` for the server's public IP;
- creates and starts two systemd services: `openalgo` (the app, memory soft limit 850 MB) and `openalgo-pages` (a web server on 8080 showing `~/options-trader/strategies`).

Then install the scheduled jobs:

```bash
ssh -i $KEY ubuntu@$VM_IP 'bash ~/options-trader/oracle/install_cron.sh'
```

## 7. First-time setup in the browser

1. Open `http://SERVER_IP:5000`, create the OpenAlgo admin user.
2. Click the Shoonya login. With the patch it completes by itself. Wait for Master Contract: Ready.
3. Switch the top bar from Live to **Analyzer**.
4. Create the API key (profile menu, API Key). Do not regenerate it later unless you mean to.
5. Telegram page: paste a bot token from BotFather and link your chat. The strategies send alerts to the OpenAlgo user named in `TELEGRAM_USER` in each program's `CONFIG` (and in `oracle/auto_login.py`); change that name to your OpenAlgo login id.

## 8. Add the strategies

For each program, once: Python page, Add Strategy, upload the file, give it the card name, set the schedule, and switch scheduling on.

| Card name | File | Schedule (Mon-Fri) |
|---|---|---|
| `NIFTY_ST_POSITIONAL` | `nifty_st_positional.py` | 09:14 to 15:31 |
| `NIFTY_SMC_BUY` | `nifty_smc_buyer.py` | market hours |
| `IRON_FLY_MONTHLY` | `iron_fly_monthly.py` | 09:00 to 16:00 |
| `IRON_FLY_TIGHT` | `iron_fly_tight.py` | 09:18 to 15:35 (suggested; not yet uploaded) |

OpenAlgo copies each upload to `openalgo/strategies/scripts/<name>_<timestamp>.py` and runs only that copy. There is no edit button. `push_strategies.sh` updates code by overwriting that hosted copy, so the upload is needed only once per strategy.

OpenAlgo gives each strategy `OPENALGO_API_KEY`, `OPENALGO_HOST` and `STRATEGY_NAME`. A scheduled start needs that day's broker login and Master Contract: Ready.

## 9. Morning auto-login

Create the credentials file on the server. The command asks for each value; the password and key are not shown:

```bash
ssh -t -i $KEY ubuntu@$VM_IP 'umask 077; read -p "OpenAlgo username: " U; read -s -p "OpenAlgo password: " P; echo; read -s -p "OpenAlgo API key: " K; echo; printf "%s\n%s\n%s\n" "$U" "$P" "$K" > ~/options-trader/oracle/.openalgo_login; echo saved'
ssh -i $KEY ubuntu@$VM_IP 'python3 ~/options-trader/oracle/auto_login.py'      # test
```

At 08:45 on weekdays the script signs in to OpenAlgo, starts the Shoonya login, waits for the master contract and sends the result on Telegram. It retries four times, five minutes apart. See `docs/OPERATIONS.md` for what to do when it reports a failure.

The exchange's daily login is meant as a human check. Automating it is the account holder's decision, and matters more once Analyzer mode is off.

## 10. Check the result

```bash
bash ~/options-trader/oracle/check_vm.sh
```

Pages: `http://SERVER_IP:8080/state_positional/payoff.html`, `/state_smc/chart.html`, `/state_ironfly/ironfly.html`, `/state_ironfly_tight/ironfly.html`.

## Building on AWS instead (not yet tested by us)

| Topic | Oracle (as built) | AWS |
|---|---|---|
| Server | `VM.Standard.E2.1.Micro`, 1 GB | `t3.micro` (1 GB) works the same way; `t3.small` (2 GB) removes most memory pressure |
| Region | Mumbai | `ap-south-1` (Mumbai) |
| Image and user | Ubuntu 24.04 Minimal, `ubuntu` | Ubuntu 24.04 LTS, `ubuntu` |
| Public address | Reserved public IP | Allocate an Elastic IP and attach it, or the address changes on every stop and start and Shoonya's IP whitelist breaks |
| Network firewall | Security list: TCP 22, 5000, 8080 | Security group: the same three ports |
| Operating-system firewall | Blocks everything but 22; `setup_vm.sh` inserts ACCEPT rules | Usually open; the same lines in `setup_vm.sh` are harmless |
| Public IP lookup in `setup_vm.sh` | Reads Oracle's metadata address | That lookup fails on AWS and the script falls back to the address `deploy_from_mac.sh` passes in, which is `VM_IP` |
| SSH key | Any path; scripts expect `oracle/openalgo_micro_key` | Save the `.pem` under that name, or change `KEY=` in the four scripts |

Everything else (steps 1 to 3 and 5 to 10) is the same. The folder is called `oracle/` only for history.

For any other host: it needs Ubuntu with systemd, a fixed public IPv4 address, inbound TCP 22, 5000 and 8080, and outbound HTTPS.

Before going live anywhere, check the broker's and exchange's current rules for API trading from a server (fixed IP registration, order tagging, daily login); they changed during 2025 and 2026 and this guide does not track them.
