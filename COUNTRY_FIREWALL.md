# Allow web traffic by country (Raspberry Pi firewall)

Allows ports 80 and 443 only from the countries you list, plus your LAN. All other
sources are dropped. It runs at OS level with `nftables`, in front of Caddy, so it is
independent of this app.

Dropped traffic never reaches Caddy, so it does not appear in the monitor's log.
SSH and outgoing traffic are not affected (only ports 80 and 443 are filtered).


## 1. Install

```sh
sudo apt install -y nftables curl
sudo nano /usr/local/sbin/allow-countries      # paste the script below
sudo chmod 750 /usr/local/sbin/allow-countries
sudo allow-countries
```

## 2. Script

```sh
#!/bin/sh
set -e

# ---- Allowed countries: lowercase two-letter codes, separated by spaces ----
# Example: COUNTRIES="us ca kr gb de"
# Codes: https://www.ipdeny.com/ipblocks/data/aggregated/ (files are named <code>-aggregated.zone)
COUNTRIES="us"
# -----------------------------------------------------------------------------

tmp=$(mktemp)
for c in $COUNTRIES; do
  curl -fsS "https://www.ipdeny.com/ipblocks/data/aggregated/$c-aggregated.zone" >> "$tmp"
done

nft -f - <<EOF
table inet allowcountries {}
delete table inet allowcountries
table inet allowcountries {
  set allowed { type ipv4_addr; flags interval; auto-merge; elements = { $(paste -sd, "$tmp") } }
  chain input {
    type filter hook input priority -10; policy accept;
    ip saddr { 127.0.0.0/8, 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 } accept
    ip saddr @allowed accept
    meta l4proto { tcp, udp } th dport { 80, 443 } drop
  }
}
EOF
rm -f "$tmp"
```

## 3. Keep it after reboot and refresh monthly

```sh
sudo crontab -e
```

```
@reboot sleep 30 && /usr/local/sbin/allow-countries
0 4 1 * * /usr/local/sbin/allow-countries
```

## 4. Change the allowed countries

Edit `COUNTRIES` in `/usr/local/sbin/allow-countries`, then run `sudo allow-countries`.
A wrong country code makes the script stop before it touches the firewall, so the
previous rules stay active.

## 5. Check it

```sh
sudo nft list chain inet allowcountries input                  # rules and packet counters
sudo nft get element inet allowcountries allowed { 8.8.8.8 }   # a US address should be found
free -h                                                        # memory, after the first load
```

A phone on a carrier in an allowed country will not be blocked, so the block cannot be tested that way.
Use a phone on a VPN to another country, or watch the drop counter.

## 6. Uninstall - Turn it off

```sh
sudo nft delete table inet allowcountries
```

Also remove the two cron lines, or the next reboot enables it again.

## Limits

- **IPv4 only.** IPv6 web traffic (ports 80 and 443) is dropped completely, including from
  allowed countries. Fine if your sites are IPv4-only.
- **No rules after a reboot without network.** If the download fails at boot, the script
  stops and the Pi stays open until the next successful run.
- **Big lists are slow to load.** The US list has tens of thousands of ranges. The first
  load can take a while on a Pi 3 B+. Check memory with `free -h`.
- **Travelling users and VPNs.** Users outside the allowed countries are blocked, and
  mobile carriers or VPNs are sometimes assigned to the wrong country.
- **Certificates.** With the DuckDNS DNS challenge, renewal does not need inbound access.
  Confirm that your Caddy setup uses it.
