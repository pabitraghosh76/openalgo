# Operations

All commands run in a terminal on your computer. Set these once per terminal window:

```bash
export VM_IP=SERVER_IP
KEY=~/options-trader/oracle/openalgo_micro_key
```

## The trading day

| Time (IST) | What happens | Who |
|---|---|---|
| 08:45 | `auto_login.py` signs in, logs in to Shoonya, checks the master contract, sends Telegram | Scheduled |
| before 09:00 | Read the Telegram message. On "LOGIN FAILED" or silence, log in by hand at `http://SERVER_IP:5000` and wait for Master Contract: Ready | You |
| 09:00 to 09:18 | OpenAlgo starts each scheduled strategy | Scheduled |
| market hours | Strategies trade and send alerts; pages on port 8080 refresh | Scheduled |
| 15:29 | Expiry settlement of any campaign expiring that day; the strategy must be running | Scheduled |
| 16:00 | OpenAlgo and the pages server restart | Scheduled |

If a scheduled start time has passed (for example after a late login), press Stop or Cancel, then Start on the card.

## Updating strategy code

1. Edit the master copy in `~/options-trader/strategies/` on your computer.
2. `bash ~/options-trader/oracle/push_strategies.sh`. It compiles each file, copies it to the server, overwrites the hosted copy, and prints the size and the first 8 characters of the md5 so you can compare with `md5 -q file | cut -c1-8` locally. It never touches state, the database, logs or `.env`.
3. On the Python page press Stop then Start on any running strategy. Until then it keeps the old code. Open campaigns are resumed from the state folder.

A new strategy also needs the one-time upload (build guide, step 8) and its name added to the two lists in `push_strategies.sh`.

## Health check

```bash
bash ~/options-trader/oracle/check_vm.sh
```

Shows services, ports, memory and swap, load, running strategy processes, the last lines of the newest logs and the page timestamps.

## Useful commands

```bash
# last lines of every log from today
ssh -i $KEY ubuntu@$VM_IP 'cd ~/options-trader/openalgo/log/strategies; for f in $(ls -t | head -4); do echo "== $f"; tail -8 $f | cut -c1-190; done'

# campaign history of the positional strategy
ssh -i $KEY ubuntu@$VM_IP 'cat ~/options-trader/strategies/state_positional/campaigns.csv | cut -c1-160'

# auto-login history
ssh -i $KEY ubuntu@$VM_IP 'tail -15 ~/options-trader/oracle/auto_login.log'

# threads used by the server user (the cap for strategies is 256; see FIXES_AND_LESSONS.md)
ssh -i $KEY ubuntu@$VM_IP 'ps -L -u ubuntu --no-headers | wc -l; ps -u ubuntu -o nlwp,etime,cmd --sort=-nlwp | head -5 | cut -c1-120'

# volume profile and estimated delta for an index day
ssh -i $KEY ubuntu@$VM_IP 'cd ~/options-trader/openalgo && OPENALGO_API_KEY=... ~/.local/bin/uv run python ../strategies/volume_delta.py BANKNIFTY 2026-12-28'
```

Never type the API key where it will be saved or shared. In a terminal use `read -s K` and then `$K`.

## Reading a strategy log

- A healthy start prints `starting <NAME> | ...` followed by the day's decision (`today is the entry day`, `no entry scheduled today`, `resuming ...`).
- `no entry yet: ...` names the filter that is failing; it is re-checked until the entry window closes.
- A log of about 21 lines ending in `KeyboardInterrupt` inside numpy means the strategy never started. See "Strategies die at start" in `FIXES_AND_LESSONS.md`.
- Nothing at all for a day means OpenAlgo did not start the strategy: check the login and the master contract.

## Changing a password or key

- OpenAlgo password or API key: re-run the credentials command in the build guide, step 9. After regenerating the API key, strategies started from the Python page get the new key automatically.
- Shoonya password or TOTP secret: edit `~/options-trader/openalgo/.env` on the server, then `sudo systemctl restart openalgo` outside market hours and log in again.

## Rules that are easy to forget

- Only one machine logged in to Shoonya and running strategies at a time.
- `deploy_from_mac.sh` is for a full install. For code changes use `push_strategies.sh`.
- Restarting `openalgo` during market hours stops every running strategy; open campaigns resume from state when started again.
- Restarting `openalgo-pages` is always safe.
