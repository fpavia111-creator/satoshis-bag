# Putting the pool online

The pool is one small Python process plus a SQLite file. Miners talk to it
over HTTPS. Two ways to host it:

## Option A (recommended): a small cloud server, about $5–8/month

Any Ubuntu 24.04 VPS with 1 vCPU and 1–2 GB RAM is plenty (Hetzner,
DigitalOcean, Vultr and similar).

1. Create the server and note its IP address.
2. In GoDaddy → DNS for satoshisbag.com, add an **A record**: name `pool`,
   value = the server's IP. The website itself is untouched.
3. SSH in and run:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/fpavia111-creator/satoshis-bag/main/deploy/setup-vps.sh -o setup.sh
   sudo bash setup.sh pool.satoshisbag.com
   ```
4. Open `https://pool.satoshisbag.com/stats`. That's the pool.

The script installs Caddy (automatic HTTPS), runs the pool as a locked-down
systemd service that restarts on crash or reboot, opens only ports 22/80/443,
and backs up the ledger nightly to `/var/lib/satoshisbag/backups/`.

Useful commands: `journalctl -u satoshisbag-pool -f` (live log),
`sudo systemctl restart satoshisbag-pool` (after `git -C /opt/satoshis-bag pull`).

## Option B: your own Windows PC with a tunnel, free

1. Double-click `deploy\start-pool-windows.bat` (needs Python from python.org).
2. Install `cloudflared` (`winget install Cloudflare.cloudflared`) and in a
   second window run `cloudflared tunnel --url http://localhost:8080`.
   It prints a public `https://….trycloudflare.com` address. Miners use that
   with `--pool`.

Catches: the pool is down whenever the PC sleeps, restarts or loses
internet; the quick-tunnel address changes every time you restart it (a
fixed address like `pool.satoshisbag.com` needs a free Cloudflare account
with the domain's DNS moved to Cloudflare); and your PC is the public server.
Fine for a trial weekend, not for a launch.

## Not an option: the GoDaddy web hosting

Shared cPanel hosting doesn't keep a long-running Python server alive, so the
pool can't live next to the website.
