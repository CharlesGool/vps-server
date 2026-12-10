# vps-server

[简体中文](../../README.md) | **English** | [Español](../es/README.md)

Manage VPS speed tests, proxies, FRP and Tailscale from one Web console.

[![License](https://img.shields.io/badge/license-GPL--3.0--only-blue)](../../LICENSE) [![Release](https://img.shields.io/badge/release-v7.6.0-blue)](https://github.com/CharlesGool/vps-server/releases/tag/v7.6.0)

## Documentation

- Project overview: [README](README.md)

- Design rationale: [DESIGN](DESIGN.md)

- Project status: [LOG](LOG.md)
- Historical records: [HISTORY](HISTORY.md)
- Version changelog: [CHANGELOG](CHANGELOG.md)

- Third-party notices: [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES.md)

## Introduction

- Browser upload/download tests, visitor records, timed iperf3 server windows and client tests.
- Managed Singbox nodes for AnyTLS, VMess, VLESS, Trojan and Shadowsocks, with sharing, quotas, rate limits and expiry; new nodes can reach only the public internet by default, and you change the node's access scope when it needs to reach the LAN or this host.
- FRPS server (traffic accounting, cap, speed limits and validity like a Singbox node, metered on bindPort), FRPC instances and TCP/UDP proxies, and Tailscale status and devices. Advertising an exit node or subnet routes turns IP forwarding on automatically (kept across reboots).
- Domain forwarding: HTTPS by subdomain to a local port (such as an frps port) or the console itself, with a bundled Caddy obtaining Let's Encrypt certificates automatically and the Cloudflare API keeping DNS records up to date (DNS only; the host's public IP is checked every 5 minutes). Several Cloudflare tokens can be added (for example when domains are on different accounts), and each site automatically uses the token that can manage its main domain. Each site can be switched off, edited, given several domains, limited by source IP or protected with a password, and the backend can be HTTPS; there are access logs, a change history and Bark alerts (IP change, DNS failure, certificate about to expire). While on, Caddy holds ports 80/443, and the public reachability page is served by Caddy (see below).
- IP certificate: a separate switch on the home page that obtains a Let's Encrypt certificate for the host's public IPv4, which the console's existing `https://IP:port` then uses, so browsers stop warning about an untrusted certificate. It needs no domain or Cloudflare token, only port 80 reachable from the internet; it shares the bundled Caddy with domain forwarding (the domain forwarding module must be installed), and Caddy runs and holds 80/443 when either one is on. The home page's public page switch keeps working then, and Caddy returns the page directly: port 80 shows it for the IP and for any name that is not configured (no HTTPS redirect, so that port 80 itself can be tested), and port 443 shows it only for `https://host-IP/` while the IP certificate is on.
- Mini Drive, the speed test, domain forwarding, iperf3, port forwarding, FRPC and Tailscale have the same traffic accounting and limits as Singbox nodes (at the traffic cap, slow to 1 Mbps or cut off; upload and download speed limits; validity period; reset schedule), set under "Traffic limits" on each page; port-forwarded traffic and traffic forwarded through Tailscale enter and leave the host, so they count twice.
- Optional modules, port forwarding, Mini Drive with password-free download links, detailed logs, a password-protected browser root terminal, three languages and themes.
- Configuration backup: one click or a daily schedule saves all configuration (certificates, nodes, FRP, the Tailscale login; not program code or Mini Drive files), with download, upload, restore and rolling retention; the installer backs up the configuration before an upgrade. Scheduled tasks run commands as root every so often, daily, weekly or monthly (to the second, or on a cron schedule), or only once with a timeout, overlap protection, run history and Bark failure alerts.
- Escalating bans after failed logins, a console access limit, signed-in device management, a security log and Bark login alerts.
- Resource monitoring (CPU, memory, disk, load, network rates, temperatures, NVIDIA GPU, live and last-15-minute trends) and Bark resource alerts; system information and host name, System updates (apt), Processes, systemd Services and logs, Listening ports (one page each), and SSH sign-in records in Recent visits; a File manager to browse and manage server files as root; API tokens and the [token API](API.md), and a Central management page to view and bulk-upgrade other hosts from one console.
- Link quality: latency, jitter and loss to each target from TCP handshakes every minute, kept for 7 days; hosts in central management can measure each other, compared in a matrix, with an estimate of which host makes the best relay. A Clash config can also be imported to measure each node's entry and full route.
- Fresh installs include only Web; public reachability pages are disabled. The home "Public page" tile turns the HTTP and HTTPS pages on or off together with one switch. See [LOG](LOG.md#bugs) for issues and verification boundaries.

### Interface screenshots

Captured from the pre-release test build of v5.3.0 in the test environment with the Simplified Chinese interface. These views show installed modules, creation forms, and Tailscale before sign-in; the default installation still includes only Web. Addresses and credentials remain hidden, and log screenshots show only categories and filters.

![Home and feature shortcuts](../resources/screenshots/zh-cn/home.jpg)

<details>
<summary>Login and testing</summary>

**Login**

![Login](../resources/screenshots/zh-cn/login.jpg)

**iperf3 server and client**

![iperf3 server and client](../resources/screenshots/zh-cn/iperf3.jpg)

</details>

<details>
<summary>Singbox and FRP</summary>

**Singbox node overview**

![Singbox node overview](../resources/screenshots/zh-cn/singbox.jpg)

**Create a Singbox node**

![Create a Singbox node](../resources/screenshots/zh-cn/singbox-create.jpg)

**Singbox access management**

![Singbox access management](../resources/screenshots/zh-cn/singbox-access.jpg)

**FRPS server**

![FRPS server](../resources/screenshots/zh-cn/frps.jpg)

**Create an FRPC instance**

![Create an FRPC instance](../resources/screenshots/zh-cn/frpc-create.jpg)

</details>

<details>
<summary>Tailscale</summary>

**Tailscale overview and connection form**

![Tailscale overview and connection form](../resources/screenshots/zh-cn/tailscale-overview.jpg)

**Tailscale general settings**

![Tailscale general settings](../resources/screenshots/zh-cn/tailscale-settings.jpg)

**Tailscale log filters**

![Tailscale log filters](../resources/screenshots/zh-cn/tailscale-log-filters.jpg)

</details>

<details>
<summary>Settings and logs</summary>

**Theme and language settings**

![Theme and language settings](../resources/screenshots/zh-cn/settings-appearance.jpg)

**Module management**

![Module management](../resources/screenshots/zh-cn/settings-modules.jpg)

**Administrator password verification**

![Administrator password verification](../resources/screenshots/zh-cn/password-verification.jpg)

**Detailed log categories and filters**

![Detailed log categories and filters](../resources/screenshots/zh-cn/detailed-log-filters.jpg)

**Changelog**

![Changelog](../resources/screenshots/zh-cn/changelog.jpg)

</details>

## Requirements

Minimum: x86-64 Linux, systemd, root access, Python 3.9+, Bash and writable installation/state directories. The installer targets Debian 11+ and Ubuntu 22.04+ (Ubuntu 20.04 ships Python 3.8, which does not meet the requirement); other architectures are unsupported. Port forwarding needs iptables, and Singbox node and FRPS accounting and rate limits need nft; when the host has no working copy, the complete package supplies Debian 13 nft/iptables with their own loader and glibc, which also work offline. Changing the console port and detecting whether a target port is listening need `ss`; the install summary and Tailscale route display need `ip` (both from iproute2). Minimum host component versions: Bash 4.1, systemd 240, SQLite 3.24 and OpenSSL library 1.1.1 as used by Python, and Python 3.9+ for both `/usr/bin/python3` and the `python3` on PATH; flock, sha256sum, base64, getent, install, mktemp and systemd-run must be present. The online package also needs CA certificates (ca-certificates). A host `ip`/`ss` without JSON routes or `-H` gives way to the bundled copy. A host iperf3 is used only when no bundled copy exists, and must be 3.1+. The installer checks these before changing any service: an unmet minimum or Python older than 3.9 stops the install, a missing iptables (with no bundled runtime), `ss` or `ip` only warns, and an unusable nft or an existing system Tailscale daemon stops the install.

Use a maintained Debian/Ubuntu release, reserve backup space and allow ports for enabled features. Debian 13 x86-64 was tested on a host; Python 3.9 and other distributions have not been independently accepted. Releases ship two packages. The offline package bundles every third-party program; the target needs only Python 3.9+, with no curl, Git, tar or gzip and no network. The online package is small and downloads those programs at install time, verified by SHA-256; missing iptables, iproute2 and nftables are installed by the installer with apt. The offline package also bundles iptables, nftables and iproute2 (`ss`, `ip`) and uses them when the host lacks them. Building the offline package from source requires network access.

## Install

Run as root.

### Quick Install

Install only the Web console with one command. Add other modules as needed from Settings/Modules. This is the offline package; for the online package use `vps-server-v7.6.0-linux-amd64-online.tar.gz` as the file name, or run this command:

```bash
python3 -c 'import sys, tarfile, urllib.request; t = tarfile.open(fileobj=urllib.request.urlopen(sys.argv[1]), mode="r|gz"); t.extraction_filter = getattr(tarfile, "tar_filter", None); t.extractall("/root")' https://github.com/CharlesGool/vps-server/releases/download/v7.6.0/vps-server-v7.6.0-linux-amd64.tar.gz && VPSSRV_MODULES=web bash /root/vps-server/deploy/install.sh
```

### Normal Install

Source installs require building the frontend first in `web/` (Node.js 24). The repository does not contain upstream programs such as sing-box, frp, Caddy and Tailscale; like the online package, the installer downloads them and verifies their SHA-256. The private nftables runtime is supplied only in the complete offline package. Copying `.env` is optional; edit it before installing when customization is needed.

```bash
git clone --depth 1 --branch v7.6.0 https://github.com/CharlesGool/vps-server.git /root/vps-server-source
cd /root/vps-server-source
(cd web && npm ci && npm run check)
cp .env.example .env
bash deploy/install.sh
```

#### Online Install

The target only needs network access. The package is about 4 MB; the other programs are downloaded at install time for the selected modules. When a GitHub download is still below 200 KB/s after 15 seconds, the install switches to the mirrors gh-proxy.com and ghfast.top (for servers in mainland China), and the download is verified by SHA-256 just the same; set `VPSSRV_GITHUB_MIRROR=https://your.mirror/` to try your own mirror first, or `none` to use no mirror. The install command above also downloads from GitHub; in mainland China you can replace its `https://github.com/` with `https://gh-proxy.com/https://github.com/`.

```bash
python3 -c 'import sys, tarfile, urllib.request; t = tarfile.open(fileobj=urllib.request.urlopen(sys.argv[1]), mode="r|gz"); t.extraction_filter = getattr(tarfile, "tar_filter", None); t.extractall("/root")' https://github.com/CharlesGool/vps-server/releases/download/v7.6.0/vps-server-v7.6.0-linux-amd64-online.tar.gz && VPSSRV_MODULES=web bash /root/vps-server/deploy/install.sh
```

#### Offline Install

Download the [complete package](https://github.com/CharlesGool/vps-server/releases/download/v7.6.0/vps-server-v7.6.0-linux-amd64.tar.gz) and [SHA256SUMS](https://github.com/CharlesGool/vps-server/releases/download/v7.6.0/SHA256SUMS) on a networked machine, transfer them to `/root/vps-server-download/` on the target and run the commands below. The target needs only Python 3.9+; no network, curl, Git, tar or gzip.

```bash
cd /root/vps-server-download
sha256sum -c --ignore-missing SHA256SUMS
python3 -c 'import sys, tarfile; t = tarfile.open(sys.argv[1]); t.extraction_filter = getattr(tarfile, "tar_filter", None); t.extractall("/root")' vps-server-v7.6.0-linux-amd64.tar.gz
VPSSRV_MODULES=web bash /root/vps-server/deploy/install.sh
```

The language prompt at the start continues with the default after 5 seconds without an answer (`VPSSRV_PROMPT_TIMEOUT` changes the seconds; `0` waits forever), so unattended installs finish on their own. After language selection, systemd runs the installation in the background while the current terminal shows only the key steps, then the console address and initial password; on failure it shows the reason and a few related log lines. The password is stored encrypted on the server and can be shown later with `python3 /root/apps/vps-server/src/web/secure_store.py show-password`. Ctrl-C or a terminal disconnection stops only the display; the installation continues; the same holds when upgrading with `upgrade.py`, where the extracted package is kept until the background job ends and cleaned up at the next upgrade. If a first install fails during the download or host check stage, the host has not been changed yet, so fix the cause and rerun it directly; if an upgrade fails after the console was stopped, the installer restarts the console. You **MUST**
 keep the source directory until completion. After leaving the display, inspect the full log and result for the default prefix:

```bash
tail -f /root/apps/vps-server/.local/install-job/install.log
cat /root/apps/vps-server/.local/install-job/exit-code
```

A missing `exit-code` means the job has not finished; `0` means success and any other value failure. Adjust the path for a custom `PREFIX`. Each module checks host requirements before changing anything (for example, Singbox needs a working nftables and Tailscale needs `/dev/net/tun`) and states the reason and fix when one is unmet; uninstalled modules in the console show this in advance. When the host has no nftables that can read rules, both the installer and the console's Singbox install job install `nftables` with apt first, so no terminal command is needed; they stop with a reason only when apt is missing or the install fails.

## Usage

Log in using the address and password in the installation log. Install components in Settings/Modules, then manage nodes, FRPC instances or timed tests. Addresses and credentials are hidden by default; editors load existing values. The browser root terminal and security settings require admin password verification. The console is served over HTTPS only. Connect and authenticate Tailscale before use; advertised subnet routes still require Tailnet approval.

### Client-certificate login

A client certificate (public/private key) can replace the password for login. In Settings > Security > Client certificates, issue one certificate per device, download the `.p12` file, note the import password (shown only once), import it into the system or browser, then fully restart the browser. The next time the console opens, the browser asks which certificate to use and the login page offers "Sign in with certificate". Certificate names include the host name so the picker tells hosts apart. The first step on the page shown after issuing offers one-click setup files for Windows, macOS and Linux: they import the certificate and make the browser pick it on its own; the manual `.p12` steps are under "Manual import". A device that already has the certificate can download a version without it under "Stop picking the certificate every time" in the certificate card to turn on auto-select only. Each device uses its own certificate; generate another one here for a new device. Windows: double-click the `.cmd` (no administrator rights; Chrome and Edge). macOS: double-click the `.mobileconfig`, then install it in System Settings > Privacy & Security > Profiles (Chrome and Edge). macOS applies only one profile's value for a browser policy, so every host's profile carries the same rule (any address, certificate subject organization vps-server) and the console names only its own CA in the TLS handshake, so Chrome only weighs that host's certificate; certificates issued before v7.1.1 lack that organization field and must be reissued on a Mac, removing the old profiles. Linux: run the `.sh` with `bash` in a terminal (uses sudo for the policy file; Chrome, Chromium and Edge; importing needs libnss3-tools). The server keeps only certificate serial numbers, never device private keys; revoke lost or unused certificates on the same page.

Once the current connection uses a certificate, turn on "Require client certificate": devices without a valid certificate cannot even open the login page, and the password no longer logs in; it only re-verifies the root terminal and security settings. IP allowlist login also needs a certificate; Clash subscription links are unaffected. Certificates are signed by the static OpenSSL 3.5 LTS shipped in the package, with the project's own minimal configuration, so the host's openssl version and openssl.cnf do not matter. Each certificate authority first passes a mutual-TLS self test on the host TLS library; an invalid authority written by an old host openssl is replaced, the certificates it signed are marked revoked, and "Require client certificate" is turned off. `client_cert.py check` shows the openssl in use and the self-test result.

If a lost certificate locks you out, turn the requirement off as root on the server to restore password login (no restart needed; adjust the path for a custom `PREFIX`):

```bash
python3 /root/apps/vps-server/src/web/client_cert.py disable
```

The `status` argument lists the requirement state and all certificates.

### Mini Drive

"Mini Drive" on the home page is off by default. Once on, it keeps files on this server for a while and creates password-free download links, for example so a server that cannot reach GitHub can download from here. Files arrive in two ways: upload from a browser, or enter an http/https URL for the server to download itself (in the background; the browser can be closed; loopback, private-network, link-local and cloud-metadata addresses are refused, and every connection and redirect connects only to an address that was checked, without going through proxies from environment variables). The limit defaults to 5 GiB and can be changed on the page; whatever the limit, at least 500 MiB stays free on disk. Each file can have several download links, each with an expiry (5, 10 or 30 minutes; 1, 2 or 5 hours; 1, 7 or 30 days; or never) and an optional download limit, and each can be revoked at any time. Links look like `https://<console address>/f/<token>/<file name>`; whoever has one needs no password or client certificate, and `curl -O`, `wget` and resumed downloads all work. Only GET requests that send the file from its first byte count as downloads (however Range is written); resumed downloads and HEAD do not. Turning Mini Drive off disables every link and keeps the files.

### Resources and system management

The top of the home page shows CPU, memory, disk and load, plus a card per NVIDIA GPU when `nvidia-smi` is present, refreshed every 5 seconds; the Resources page adds live (last 1 minute, every 5 seconds) and last-15-minute (every minute) CPU, memory, network and GPU trends, per-disk usage, network rates and temperatures (when readable). Resource alerts sit at the bottom of the page: Bark pushes when disk, memory or GPU memory exceeds a threshold, CPU stays above a threshold for a while, a GPU runs too hot, or the vps-server, FRPC or Tailscale services fail (the push key is entered in the security settings); the same event alerts at most once a day.

The home page has a tile with a switch for each of Resources, System, System updates, Processes, Services, Listening ports, File manager, Central management, Backup and Scheduled tasks; when off, the page and its API are unavailable (with Resources off, alerts stop; with Backup or Scheduled tasks off, their schedules pause). Except for Resources, these pages require the administrator password before entry, like the root terminal:

- **System**: system information and host name changes (which also update every place in `/etc/hosts` that has the old name; issued certificates and the CA name do not change). The "vps-server version" card shows the current version and package type; "Check for updates" looks up the latest stable release (with the reason if it cannot be found), and when a newer version exists you can upgrade in one click: it uses the same package type as this host and, like `upgrade.py`, verifies the signature before installing; the console restarts and the page shows the result once it is back.
- **System updates**: view and upgrade upgradable packages (`apt-get upgrade` runs in the background).
- **Processes, Services, Listening ports**: processes can be killed; systemd services can be started, stopped, restarted, enabled or disabled at boot, and their last 200 log lines viewed (the console's own service cannot be stopped); listening ports show the purpose from the port registry.
- **File manager**: browse the whole file system as root; upload, download (folders are packed as tar.gz), create, rename, copy, move, delete, change permissions and owner, compress and extract (zip, tar.gz), and edit text files up to 1 MiB online. System directories themselves (`/etc`, `/usr` and so on) cannot be deleted, moved or renamed, but the files inside them can; `/proc`, `/sys` and `/dev` are never written. All changes are recorded in the security log. Recursive permission and owner changes cannot target a system directory itself, do not enter other file systems or the console's own directories, leave files whose owner is unchanged alone (keeping setuid), and recursive chmod adds the execute bit to readable directories. The console's own program and data directories cannot be deleted or moved, though the files inside can be edited; `/etc/vps-server`, which holds the data key, can only be viewed and copied. Free space is checked before extracting, and when Python has no tar filter, tar archives containing links are refused. An operation that times out is aborted and does not continue in the background.
- **Central management**: managing others and being managed both happen on this page. Generate an API token on the other host's Central management page, then enter that console's address and the token here. The list shows whether each host is online, its version, CPU, memory, disk and this cycle's traffic, refreshed every 30 seconds; after selecting some hosts you can upgrade them in bulk (downloading the latest stable release from GitHub, each host using the online or offline package it was installed with) or back them up, which needs a read-write token. When the other side uses a self-signed certificate, check the certificate fingerprint before adding it; afterwards only that one certificate is accepted.

API tokens can also be used directly by scripts; see [API](API.md) for the endpoints.

The **Link quality** page (with its own switch on the home page) opens 10 TCP connections a minute to each target and records handshake latency, jitter and loss (no handshake within 1 second is a loss; a refused connection to a closed port still counts as an answer), kept for 7 days and shown for the last hour, 24 hours, 7 days or the evening peak (20:00 to midnight on each of the last 7 days, in the browser's time zone). A target is an IP or domain with a port, added by hand or imported from central management; its details show 24 hours of latency and loss and the 7-day average by hour. The "All hosts" tab needs the admin password like central management: it reads each host's own results with the central management tokens, lays them out as a from × to matrix (cells show average latency, coloured by loss and jitter), and estimates routes from one host through another to a destination (the two legs added up, sorted by effective latency = average latency + 2 × jitter + 20 ms per 1% loss). "Push targets" has every host in central management measure the checked hosts (needs write tokens; targets each host added itself stay); hosts on older versions show "Version too old".

The "Clash nodes" tab imports a Clash config file (choose a file or paste it; its `proxies` are read, at most 100) and measures two things for each node: the entry (as above, 10 connections a minute to the node's server) and the full route (one request a minute through the node to a test address, like Clash's delay test; `https://cp.cloudflare.com/generate_204` by default, changeable). The full route is tested with the console's bundled sing-box and supports AnyTLS, Shadowsocks, Trojan, VLESS (including Reality), VMess, Hysteria2, TUIC, SOCKS5 and HTTP nodes; nodes with plugins, proxy chains or options sing-box does not support get the entry measured only. Importing again replaces the nodes with the new config's, and nodes with the same name, server and port keep their history. Node passwords are kept in this host's state file and only used for testing.

### Login security

These settings are all under Settings > Security.

- **Failed-login ban**: an IP that fails the password the configured number of times within the window is banned for a while; IPv6 addresses count together per /64. Each repeat ban within a day lasts ten times longer (by default 30 seconds, 5 minutes, 50 minutes, about 8 hours, at most 24 hours). While banned, even the right password is refused; a successful login clears that IP's count. When all sources together fail too often, addresses that never logged in successfully cannot use the password for a while (by default 20 failures within 60 seconds pause it for 5 minutes); known addresses, certificate login, IP access and API tokens are not affected. The switch is on by default; when off, failures per IP are still counted and reaching the threshold only marks the IP, so you can test that detection works. Toggling the switch clears current bans and marks; records live in memory and are cleared when Web restarts.
- **Console access limit**: when on, only listed IPs or networks can connect to the console, and other addresses are dropped before the TLS handshake. Loopback is always allowed; LAN devices, including Clash subscriptions, must be listed too. It can only be turned on while the current address is listed, and an entry covering the current connection cannot be removed. Off by default. If you are locked out, turn it off as root on the server (no restart needed; replace the path for a custom `PREFIX`):

  ```bash
  python3 /root/apps/vps-server/src/web/console_access.py disable
  ```

- **Signed-in devices**: lists signed-in devices (browser, system, IP, sign-in and last activity) and can sign out one device or all others. A login lasts at most 12 hours and ends after `VPSSRV_SESSION_IDLE_SECONDS` without activity (2 hours by default); terminal input counts as activity.
- **Login alerts**: with a Bark server and key, logins from a new address and bans are pushed to your phone; the same alert for the same address is sent at most once an hour. Several keys can be added (one per device) and every alert goes to all of them. Keys are stored on the server; the page shows only their first and last four characters, to tell them apart.
- **Security log**: shows the latest 50 logins, bans, root terminal sessions and security setting changes; the server keeps the latest 500.

Console responses carry a Content-Security-Policy that allows only the console's own scripts, and forbid embedding by other sites. Behind a reverse proxy (`VPSSRV_TRUST_PROXY=1`), the client address is the last `X-Forwarded-For` entry the proxy appended, and the access limit checks that address on every request.

Configuration template: [.env.example](../../.env.example). All variables have defaults; credentials need not be supplied. Use absolute paths, `0/1` switches, ports `1-65535` (console `0` is an exception), and integer counts/durations. Except for `PREFIX` and the initial `VPSSRV_STATE_DIR`, these settings are stored in the state-root `.env`; restart Web after changes. Initial module values apply when installing the module.

| Parameter | Default | Meaning |
| --- | --- | --- |
| `PREFIX` | `/root/apps/vps-server` | Code prefix, passed to the installer/uninstaller environment; setting it in `.env` has no effect. |
| `VPSSRV_STATE_DIR` | `/var/lib/vps-server` | State root environment parameter for first install; editing `.env` does not migrate data. |
| `VPSSRV_DATA_DIR` | empty | Data directory; empty uses `data/` under the state root. |
| `VPSSRV_CERT_DIR` | empty | Certificate directory; empty uses `certs/` under the state root. |
| `VPSSRV_PUBLIC_ENABLE` | `0` | Public reachability pages; 1 enables them. |
| `VPSSRV_PUBLIC_HTTP_PORT` | `80` | Public HTTP port. |
| `VPSSRV_PUBLIC_HTTPS_PORT` | `443` | Public HTTPS port. |
| `VPSSRV_HOST` | `0.0.0.0` | Web bind address. |
| `VPSSRV_CONSOLE_PORT` | `0` | Console port; 0 selects and persists a port in 20000-59999. |
| `VPSSRV_CONSOLE_PORT_FILE` | empty | Port file; empty uses `console_port.txt` under the state root. |
| `VPSSRV_CONSOLE_TLS` | `1` | Fixed at 1: the console is HTTPS only with a self-signed certificate by default; 0 has no effect, and an install that used HTTP moves to HTTPS on upgrade (same port). A self-signed certificate prevents eavesdropping but does not prove server identity. |
| `VPSSRV_AUTH` | `1` | Console authentication; 0 permits unauthenticated management access. |
| `VPSSRV_PASSWORD_FILE` | empty | Admin password file; empty uses `admin_password.txt` under the state root. |
| `VPSSRV_IP_ALLOWLIST_FILE` | empty | Passwordless IP allowlist file; empty uses the default state-root list. |
| `VPSSRV_LOGIN_MAX_ATTEMPTS` | `5` | Maximum failed attempts per login window. |
| `VPSSRV_LOGIN_WINDOW_SECONDS` | `60` | Failed-login tracking window in seconds. |
| `VPSSRV_LOGIN_LOCKOUT_SECONDS` | `30` | Lockout for the first time over the limit, in seconds; the ban switch is in Security settings, not `.env`. |
| `VPSSRV_LOGIN_LOCKOUT_MAX_SECONDS` | `86400` | Upper limit for repeat ban durations, in seconds. |
| `VPSSRV_LOGIN_GLOBAL_MAX_ATTEMPTS` | `20` | Total failures from all sources within the window; 0 turns the global pause off. |
| `VPSSRV_LOGIN_GLOBAL_LOCKOUT_SECONDS` | `300` | Global pause in seconds. |
| `VPSSRV_SESSION_IDLE_SECONDS` | `7200` | Login idle timeout in seconds; 0 turns it off. |
| `VPSSRV_TLS_CERT` | empty | Custom TLS certificate path; supply together with its key. |
| `VPSSRV_TLS_KEY` | empty | Custom TLS key path; an unspecified pair uses a generated self-signed certificate. |
| `VPSSRV_IPERF_ENABLE` | `1` | iperf3 feature switch. |
| `VPSSRV_IPERF_PORT` | `5201` | Timed server port. |
| `VPSSRV_IPERF_DEFAULT_MINUTES` | `10` | Default server window duration in minutes. |
| `VPSSRV_IPERF_MAX_MINUTES` | `60` | Maximum server window duration in minutes. |
| `VPSSRV_PORTFWD_ENABLE` | `1` | Port-forwarding feature switch. |
| `VPSSRV_PORTFWD_MAX_RULES` | `20` | Maximum configured forwarding rules. |
| `VPSSRV_TRACK_CONNECTIONS` | `1` | Collect kernel TCP connection records. |
| `VPSSRV_CONN_POLL_SECONDS` | `5` | Connection polling interval in seconds. |
| `VPSSRV_TRUST_PROXY` | `0` | Trust proxy address headers; only for a controlled reverse proxy, and disables passwordless IP login. |
| `VPSSRV_MAX_TEST_MB` | `200` | Single browser test transfer ceiling in MB. |
| `VPSSRV_TEST_SECONDS` | `10` | Speed-test measurement duration in seconds. |
| `VPSSRV_WARMUP_SECONDS` | `2` | Warmup seconds excluded from results. |
| `VPSSRV_DOWNLOAD_STREAMS` | `6` | Parallel download streams. |
| `VPSSRV_UPLOAD_STREAMS` | `3` | Parallel upload streams. |
| `VPSSRV_PING_SAMPLES` | `20` | Latency sample count. |
| `VPSSRV_DEFAULT_LANG` | `en` | Default language: `en`, `zh_cn`, `es`. |
| `VPSSRV_PROXY_CONFIG` | `/etc/vps-server-proxy/config.json` | Unified proxy configuration path. |
| `VPSSRV_PROXY_SERVICE` | `vps-server-proxy.service` | Unified proxy service name. |
| `PROXY_PROTOCOLS` | empty | Comma-separated protocol subset; empty installs all five protocols. |
| `PROXY_SNI` | `www.bing.com` | Initial TLS SNI for VMess, VLESS and Trojan. |
| `PROXY_ANYTLS_PORT` | empty | Initial protocol port; empty selects one automatically. |
| `PROXY_ANYTLS_PASSWORD` | empty | Initial protocol credential; empty generates one. |
| `PROXY_VMESS_PORT` | empty | Initial protocol port; empty selects one automatically. |
| `PROXY_VMESS_UUID` | empty | Initial protocol credential; empty generates one. |
| `PROXY_VLESS_PORT` | empty | Initial protocol port; empty selects one automatically. |
| `PROXY_VLESS_UUID` | empty | Initial protocol credential; empty generates one. |
| `PROXY_TROJAN_PORT` | empty | Initial protocol port; empty selects one automatically. |
| `PROXY_TROJAN_PASSWORD` | empty | Initial protocol credential; empty generates one. |
| `PROXY_SS_PORT` | empty | Initial protocol port; empty selects one automatically. |
| `PROXY_SS_PASSWORD` | empty | Initial protocol credential; empty generates one. |

The installer also accepts environment arguments `VPSSRV_MODULES` (comma-separated `web,iperf3,proxy,frps,tailscale,caddy`, where `caddy` is domain forwarding; fresh default `web`, existing modules retained on reinstall. The `lucky` module of older versions has been removed: an upgrade stops and deletes it, archiving its settings to `data/module-backup-lucky-*.tar.gz` in the state directory) and `SERVICE_NAME` (default `vps-server-web`). Uninstall argument `KEEP_DATA=1` preserves data. These are not Web settings.

When maintaining source, run `python3 tools/check-project/check_project.py`. It requires Git, Bash, Python 3.9+ and Node.js 24; Node.js builds the frontend and checks JavaScript syntax and is not a server runtime dependency. Use `--node /absolute/path/to/node` if it is outside PATH. Tool directories changed from `tools/build_styles`, `tools/build_offline`, `tools/verify_dependencies` to `build-styles`, `build-offline`, `verify-dependencies` respectively; replace paths in old maintenance commands. Installation commands are unchanged. The check does not start services or replace deployment acceptance.

Before installing development source, **MUST** run `npm ci && npm run check` in `web/` (Node.js 24 is required to build). Full offline packages already include frontend output; the test server needs no Node.js. The unified check also runs frontend design/type checks and a production build.

## Upgrade

Layout-1 v5.1.1 test builds and v5.2.x can be upgraded using the installation steps above. From v6.5.0 the installer first saves the configuration to `<state root>/backups/` before it changes anything (configuration only, not program code or Mini Drive files; the latest 3 are kept; a failed backup only warns). Before that version, back up the state root, `/etc/vps-server-proxy`, `/etc/vps-server-frps`, FRPC instance configuration and domain forwarding configuration (`/etc/vps-server-caddy`) by hand. Extract outside the installed prefix and install with the same `PREFIX` and state root. Passwords, ports, certificates, sessions and module settings are retained within this layout; source directories no longer store persistent data.

### Upgrade signatures

From v6.6.0 the release packages are signed by the maintainer with an Ed25519 key (over `SHA256SUMS`, attached as `SHA256SUMS.sig`), and a host upgrades only to releases signed with the same key. Release key fingerprint: `e6d9:e0c2:55dc:3f8c:b673:defd:9043:d5a0`.

- The **first** upgrade to v6.6.0 still uses the upgrade command above. The installer pins the key the package ships (`config/release-key.pub`) as `<state root>/release-key.pub` and prints its fingerprint; compare it with the one above.
- After that, upgrade with the installed command, which verifies the signature first and trusts no script inside the new package: `python3 /root/apps/vps-server/src/web/upgrade.py` (the latest release by default; `--version v6.6.1` for a given one; `--from DIR` to use downloaded `SHA256SUMS`, `SHA256SUMS.sig` and package without a network; `--variant online` or `offline` to choose the package type, defaulting to the one this host was installed with; the current `PREFIX` and service name are kept automatically; `--dry-run` to verify only). A bad signature, a checksum mismatch, an older version, or a package whose key differs from the pinned one is refused.
- Installing a package signed with another key (a fork's, for example), or one without a key, with the old command is refused by the installer too. When a key change is intended, add `--accept-key-change NEW-FINGERPRINT` (or `VPSSRV_ACCEPT_KEY_CHANGE=NEW-FINGERPRINT`).
- Anyone may publish their own builds with their own key; a host pinned to yours will not upgrade to theirs.
- You can also upgrade from the "vps-server version" card on the console's System page, which runs the same `upgrade.py`. Older versions have no such card, so the first upgrade to a version that has it still uses the command above.
- To stop requiring signatures (for example to go back before v6.6.0), delete `<state root>/release-key.pub`.
- Maintainers sign after building with `python3 tools/sign-release/sign_release.py SHA256SUMS --ssh HOST --key-dir DIR`. The private key stays encrypted on another host; only the signature comes back.

v5.1.0 and earlier use the old layout and have no automatic migration. You **MUST** back up the old prefix and module configuration, then install fresh and manually restore required settings. A missing state locator or detected old layout blocks in-place upgrade; do not delete the old directory first.

### Data encryption and login methods

From v7.0.0:

- **Data encryption.** The installer creates a data key at `/etc/vps-server/data.key` (mode 0600, outside the state directory), and the console then stores its own state files encrypted (ChaCha20-Poly1305): the admin password, the session secret and sessions, the alert (Bark) key, audit records, addresses that have logged in, the console access list, allowed IPs, the Mini Drive index, scheduled tasks and backup settings, and the console's TLS private key and client CA private key. Plain files written by an older version are read as they are and turned into encrypted ones at startup. This protects against a copy of the state directory, a disk image, or a backup without the key; **it does not protect against someone who is already root on the host**, because the service needs the key to run. Node, FRP, domain forwarding and Tailscale configuration must be read directly by sing-box, frps, Caddy and tailscaled, so it is not covered here but by encrypted backups. Mini Drive file contents and the visitor database are not encrypted either. The "Data encryption" card on the Backup page shows the current state.
- **Backup encryption.** Generate a key pair on the Backup page: the server keeps only the public key and encrypts new backups to it (`.sealed`), so it cannot open them itself; restoring asks for the private key you saved (shown once, never stored). Encrypted backups carry the data key and restore on any host; without a public key, backups are plain and **leave out** the data key (so they restore only on this host). Backups made before a public key is set (including the one taken automatically before the upgrade to v7.6.0) stay plain, so delete them once the upgrade looks fine.
- **Login method.** Choose under Settings > Access > Client certificates: password only, certificate only, password or certificate, or password + certificate. The older "require client certificates" setting becomes "certificate only" automatically, and when it was off it becomes "password or certificate". Before switching to a method that needs a certificate you must have opened the settings with an active certificate, or the change is refused, so you cannot lock yourself out. If you lose the certificate, run `python3 /root/apps/vps-server/src/web/client_cert.py disable` on the server to go back to password only.
- **Downgrading.** Versions before v7.0.0 cannot read encrypted files. Before going back, run `python3 /root/apps/vps-server/src/web/secure_store.py decrypt-all` to turn them into plain files; `upgrade.py` refuses an older version while encrypted files exist. `secure_store.py status` shows each file's state, `secure_store.py show-password` shows the administrator password and `secure_store.py export-key` prints the data key (keep it safe: without it the encrypted state files cannot be recovered).

Check background exit code `0`, `systemctl is-active vps-server-web` returning `active`, console version v7.6.0, login with the original password, retained node/FRPC configuration, and required modules and ports. Adjust the service name if customized. Preserve logs and backups on failure; partial completion is not success.

## Uninstall

The first command block removes services while retaining program files, configuration and data; the second performs complete removal. Pass the same custom `PREFIX`, or run from a retained source directory.

```bash
cd /root/apps/vps-server/installer-source
KEEP_DATA=1 bash deploy/uninstall.sh
```

```bash
cd /root/apps/vps-server/installer-source
bash deploy/uninstall.sh
```

Both stop managed services and release project ports. Complete removal first lists what will be deleted (program directory, state directory, number of backups, Mini Drive files, data key) and continues only after you type `yes` in the terminal, cancelling if there is no answer within 60 seconds; for unattended runs set `VPSSRV_UNINSTALL_YES=1`, and without a terminal and without it, removal is refused. It refuses to delete a `PREFIX` directory that is not this project's installation. Complete removal also deletes the default state root, project FRPS/unified-proxy/FRPC configuration, leftover Lucky settings from older versions, domain forwarding sites, Cloudflare tokens and certificates (`/etc/vps-server-caddy`, `/var/lib/vps-server-caddy`) and Tailscale identity; the data key `/etc/vps-server/data.key` is deleted too, but kept when data directories remain outside the state root. The UDP port opened for Shadowsocks is closed together with the TCP one. DNS records on Cloudflare are not deleted by uninstall. Custom data paths outside the state root are not automatically removed. Check instance ownership on hosts sharing FRPC. Firewall cleanup failure stops complete removal and preserves ownership records.

## Acknowledgements

This project uses or draws on: [LibreSpeed](https://github.com/librespeed/speedtest), [sing-box](https://github.com/SagerNet/sing-box), [frp](https://github.com/fatedier/frp), [Caddy](https://github.com/caddyserver/caddy), [Tailscale](https://github.com/tailscale/tailscale), [iperf3](https://github.com/esnet/iperf), [qrcode-generator](https://github.com/kazuhikoarase/qrcode-generator), [xterm.js](https://github.com/xtermjs/xterm.js), [Fontsource](https://github.com/fontsource/font-files), [Lucide](https://github.com/lucide-icons/lucide).

See [Third-Party Notices](THIRD_PARTY_NOTICES.md) for original attribution and terms.

## License

GNU General Public License v3.0, SPDX: `GPL-3.0-only`. Full text: [LICENSE](../../LICENSE). Third-party components retain their original licenses. This project is not affiliated with or endorsed by sing-box/SagerNet or LibreSpeed.
