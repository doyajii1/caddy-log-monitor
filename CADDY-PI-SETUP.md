# Caddy HTTPS Reverse Proxy on a Raspberry Pi (DuckDNS)

Target: Raspberry Pi 3 (1 GB), Raspberry Pi OS Lite 64-bit.

## Placeholders

Replace these everywhere:

| Placeholder | Meaning | Example |
|---|---|---|
| `<PI_USER>` | Pi username | `pi` |
| `<PI_IP>` | Pi's reserved LAN IP | `192.168.1.10` |
| `<DOMAIN>` | DuckDNS subdomain, without `.duckdns.org` | `myhome` |
| `<DUCKDNS_TOKEN>` | DuckDNS token (**never commit it**) | |
| `<HA_IP:PORT>` | Example Home Assistant address | `192.168.1.20:8123` |
| `<JELLYFIN_IP:PORT>` | Example Jellyfin address | `192.168.1.30:8096` |
| `<APP_IP:PORT>` | Example Any other web app | `192.168.1.40:80` |

## Before you start

Set up DuckDNS first:

1. Sign in at [duckdns.org](https://www.duckdns.org) and create `<DOMAIN>`.
2. Set its IP to your **home public IP** (not a LAN address such as `192.168.x.x`).
3. Copy your token.

Your ISP must give you a reachable public IP. Port forwarding does not work behind CGNAT.

## 1. Flash the SD card

In Raspberry Pi Imager, choose **Raspberry Pi OS Lite (64-bit)**. In the settings, set hostname `caddy-proxy`, enable SSH, and set a username and password.

## 2. Reserve an IP

On your router, create a DHCP reservation so the Pi always gets `<PI_IP>`.

## 3. Connect and update

```bash
ssh <PI_USER>@caddy-proxy.local
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y curl jq
```

## 4. Install Caddy with the DuckDNS plugin

Download the prebuilt binary. Building on a 1 GB Pi is slow and can run out of memory.

```bash
curl -fL -o caddy "https://caddyserver.com/api/download?os=linux&arch=arm64&p=github.com%2Fcaddy-dns%2Fduckdns"
sudo install -m 755 caddy /usr/bin/caddy
caddy list-modules | grep duckdns
```

For a 32-bit OS, replace `arch=arm64` with `arch=arm&arm=7`.

## 5. Create the user and folders

```bash
sudo groupadd --system caddy
sudo useradd --system --gid caddy --create-home --home-dir /var/lib/caddy \
  --shell /usr/sbin/nologin --comment "Caddy web server" caddy
sudo mkdir -p /etc/caddy /var/log/caddy
sudo chown caddy:caddy /var/log/caddy
```

## 6. Store the token

```bash
sudo nano /etc/caddy/caddy.env
```

```ini
DUCKDNS_TOKEN=<DUCKDNS_TOKEN>
```

```bash
sudo chown root:caddy /etc/caddy/caddy.env
sudo chmod 640 /etc/caddy/caddy.env
```

## 7. Keep DuckDNS pointed at your public IP

Skip this if your router or another device already does it.

```bash
sudo tee /etc/cron.d/duckdns >/dev/null <<'EOF'
*/5 * * * * root . /etc/caddy/caddy.env && curl -fsS "https://www.duckdns.org/update?domains=<DOMAIN>&token=$DUCKDNS_TOKEN&ip=" >/dev/null
EOF
```

## 8. Write the Caddyfile

`ha` (Home Assistant) and `jelly` (Jellyfin) are **examples** of services running inside your LAN, and `app` stands for any other one. Rename, add or remove blocks to match your services. Each block maps a public hostname to a LAN `IP:port`.

```bash
sudo nano /etc/caddy/Caddyfile
```

```caddyfile
(common) {
    log {
        output file /var/log/caddy/{args[0]}.log {
            roll_size 10MiB
            roll_keep 5
        }
    }
    tls {
        dns duckdns {env.DUCKDNS_TOKEN}
    }
}

ha.<DOMAIN>.duckdns.org {
    import common ha
    reverse_proxy <HA_IP:PORT>
}

jelly.<DOMAIN>.duckdns.org {
    import common jelly
    reverse_proxy <JELLYFIN_IP:PORT>
}

app.<DOMAIN>.duckdns.org {
    import common app
    header Strict-Transport-Security "max-age=31536000"
    reverse_proxy <APP_IP:PORT>
}
```

Validate it:

```bash
sudo -u caddy -H caddy validate --config /etc/caddy/Caddyfile --envfile /etc/caddy/caddy.env
```

## 9. Create the systemd service

```bash
sudo tee /etc/systemd/system/caddy.service >/dev/null <<'EOF'
[Unit]
Description=Caddy
Documentation=https://caddyserver.com/docs/
After=network.target network-online.target
Requires=network-online.target

[Service]
Type=notify
User=caddy
Group=caddy
EnvironmentFile=/etc/caddy/caddy.env
ExecStart=/usr/bin/caddy run --config /etc/caddy/Caddyfile
ExecReload=/usr/bin/caddy reload --config /etc/caddy/Caddyfile --force
TimeoutStopSec=5s
Restart=on-failure
LimitNOFILE=1048576
PrivateTmp=true
ProtectSystem=full
AmbientCapabilities=CAP_NET_ADMIN CAP_NET_BIND_SERVICE

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now caddy
sudo systemctl status caddy
journalctl -u caddy -f
```

Confirm in the logs that each domain got a certificate.

## 10. Forward the port

On your router, forward external TCP `443` to `<PI_IP>:443`.

## 11. Trust the proxy in Home Assistant

In Home Assistant, go to **Settings → System → Network → HTTP server → Reverse proxy**:

1. Turn on **Trust X-Forwarded-For**.
2. Add `<PI_IP>/32` to **Trusted proxies**.
3. Save, and confirm the change if asked.

## 12. Test

- `https://ha.<DOMAIN>.duckdns.org`
- `https://jelly.<DOMAIN>.duckdns.org`
- `https://app.<DOMAIN>.duckdns.org`

Test from mobile data too. If it works there but not at home, your router may lack NAT loopback.

## Maintenance

**Apply Caddyfile changes**

```bash
sudo systemctl reload caddy
```

**Rotate the token**

```bash
sudo nano /etc/caddy/caddy.env
sudo systemctl restart caddy
```

**View logs**

```bash
sudo tail -f /var/log/caddy/ha.log
sudo tail -f /var/log/caddy/ha.log | jq -r '[.request.client_ip, .request.host, .request.uri, .status] | @tsv'
```

**Update Caddy**

```bash
sudo caddy upgrade
sudo systemctl restart caddy
```
