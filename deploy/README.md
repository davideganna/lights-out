# Deploying lights-out on a small VPS

A fresh Ubuntu LTS server with 1 vCPU and 2 GB RAM is enough. The stack is two containers:
`lights-out` (the pre-built image from GHCR) and `caddy` (automatic HTTPS). Only
`/webhooks/*` is public; the dashboard is reachable through an SSH tunnel only.

Below, `bot.example.com` is your `PUBLIC_HOST` and `deploy` is the Linux user.

## 1. Create a user and set up SSH keys

```bash
# as root on the VPS
adduser deploy
usermod -aG sudo deploy
mkdir -p /home/deploy/.ssh
cp /root/.ssh/authorized_keys /home/deploy/.ssh/authorized_keys
chown -R deploy:deploy /home/deploy/.ssh
chmod 700 /home/deploy/.ssh && chmod 600 /home/deploy/.ssh/authorized_keys
```

Check that `ssh deploy@<vps-ip>` works in a second terminal, then disable password logins:

```bash
sudo sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sudo systemctl restart ssh
```

## 2. Install Docker Engine and the Compose plugin

From Docker's apt repository:

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker deploy
```

Log out and back in so the group applies, then check `docker compose version`.

## 3. Firewall

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443
sudo ufw enable
```

Docker-published ports bypass `ufw`. That is why only Caddy publishes public ports here and the
dashboard is bound to `127.0.0.1`.

## 4. DNS

Add an `A` record for `bot.example.com` pointing at the VPS IP. Caddy needs it to get a certificate.

## 5. Copy `deploy/` and create `.env` and `lights-out.yaml`

From your machine:

```bash
scp -r deploy/ deploy@<vps-ip>:~/lights-out
ssh deploy@<vps-ip>
cd ~/lights-out
```

Create the two files with the interactive setup (a plain `docker run`, because `docker compose run` fails
until `.env` and `lights-out.yaml` exist):

```bash
docker run --rm -it -v "${PWD}:/out" ghcr.io/davideganna/lights-out:latest init --out /out
```

Or write them by hand from `.env.example` and the docs section
[Configuration file](../docs/configuration.md#configuration-file).

## 6. Webhook settings

Add to `.env`:

```
PUBLIC_HOST=bot.example.com
WEBHOOK_PORT=8081
PUBLIC_URL=https://bot.example.com
TRELLO_API_SECRET=...            # from https://trello.com/app-key
GITHUB_WEBHOOK_SECRET=...        # optional, for GitHub webhooks
```

`WEBHOOK_PORT` must stay `8081`: the `Caddyfile` proxies to `lights-out:8081`.

Trello checks the callback URL with a HEAD request when a webhook is registered, so the stack must be
running first. Do step 7, then register:

```bash
docker compose run --rm lights-out webhooks register
```

## 7. Start

```bash
docker compose up -d
docker compose ps
```

## 8. Check the setup

```bash
docker compose run --rm lights-out doctor
```

## 9. See the dashboard

The dashboard is not public. From your machine:

```bash
ssh -L 8080:127.0.0.1:8080 deploy@<vps-ip>
```

Then open <http://localhost:8080>.

## 10. Upgrade

First make sure no card is in progress: `current_card` must be `null` (and `cards` empty) in `/healthz` (or on the dashboard).

```bash
curl -fsS http://127.0.0.1:8080/healthz
docker compose pull && docker compose up -d
```

## 11. Back up and restore the data volume

The volume has the fixed name `lights-out-data`. Stop the service so the files are consistent.

```bash
docker compose stop lights-out
docker run --rm -v lights-out-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/lights-out-data-$(date +%F).tgz -C /data .
docker compose start lights-out
```

Restore (service stopped; this overwrites files with the same name):

```bash
docker compose stop lights-out
docker run --rm -v lights-out-data:/data -v "$PWD":/backup alpine \
  tar xzf /backup/lights-out-data-YYYY-MM-DD.tgz -C /data
docker compose start lights-out
```

## 12. Monitoring and alerts

`/healthz` answers 200 when healthy and 503 when stale. Query it through the SSH tunnel, or from a cron
line on the VPS (`crontab -e`) that alerts on failure:

```
*/5 * * * * curl -fsS --max-time 10 http://127.0.0.1:8080/healthz > /dev/null || curl -fsS -d "lights-out healthz failed" https://your-alert-endpoint.example/
```

Set `ALERT_WEBHOOK_URL` in `.env` to be notified about problems, and try it with
`docker compose run --rm lights-out test-alert`. See the docs sections
[Monitoring](../docs/monitoring.md) and [Alerts](../docs/configuration.md#alerts).
