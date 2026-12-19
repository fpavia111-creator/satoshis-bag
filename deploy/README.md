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

## Moving the websites onto the same server

One server can run the pool and serve satoshisbag.com (and other sites).

**1. SSH key (Windows, once).** Windows 10/11 has SSH built in. In PowerShell:
```powershell
ssh-keygen -t ed25519                     # press Enter at each prompt (or set a passphrase)
type $env:USERPROFILE\.ssh\id_ed25519.pub  # copy this line
```
The `.pub` line is the public half and is safe to paste into the host. The
file without `.pub` is the private half: it never leaves your PC.

**2. Create the server.** E.g. DigitalOcean → Create Droplet → Ubuntu 24.04,
Basic, 1 GB RAM, a US region. Under Authentication choose **SSH key** and
paste the `.pub` line. Note the IP address.

**3. Log in and run the setup:**
```powershell
ssh root@<server-ip>
```
```bash
curl -fsSL https://raw.githubusercontent.com/fpavia111-creator/satoshis-bag/main/deploy/setup-vps.sh -o setup.sh
sudo bash setup.sh pool.satoshisbag.com satoshisbag.com
```

**4. Copy the site files** from your PC (folder with index.html etc.):
```powershell
scp -r C:\path\to\site\* root@<server-ip>:/var/www/satoshisbag.com/
ssh root@<server-ip> "chown -R www-data: /var/www/satoshisbag.com"
```
(WinSCP does the same with drag and drop.) Check the site before DNS moves by
adding `<server-ip> satoshisbag.com` to `C:\Windows\System32\drivers\etc\hosts`
for a moment.

**5. Point DNS (GoDaddy → Domain → DNS).** Keep GoDaddy's nameservers; only
edit records:
- `A  @     → <server-ip>` (replaces GoDaddy hosting's IP)
- `A  pool  → <server-ip>`
- `CNAME www → @` (usually already there)
- **Leave MX, TXT (SPF/DKIM) and any email records untouched.**

Caddy fetches HTTPS certificates by itself within a minute of DNS arriving.

**6. Cancel only the hosting plan**, after a few days of the new server
working. Keep at GoDaddy:
- the **domain registration** (renews yearly, separate from hosting);
- **email**: if you have @satoshisbag.com mailboxes made in cPanel, they end
  with the hosting plan; move them first (e.g. to Zoho Mail free tier or
  Google Workspace). Microsoft 365 email bought from GoDaddy is separate and
  stays.

**Forms:** `notify.php` runs under PHP-FPM here, but a new server usually
can't send email directly (hosts block port 25). Check what the form does
before switching; storing sign-ups in a file or sending through an email API
are the usual fixes.
