# SpoofDPI settings for macOS

Route selected domains and their subdomains through a local SpoofDPI proxy. Other traffic from applications that use the macOS proxy settings connects directly.

## Set up a new Mac

Paste this command into Terminal while signed in as the user who will use the proxy.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.5.0/setup.sh | /bin/bash
```

From an extracted release ZIP or a local checkout, run `./setup.sh` instead. Setup installs SpoofDPI with Homebrew, starts the local proxy and PAC helper, and configures automatic proxy selection for the network service you choose. If Homebrew is missing, setup offers to install it.

At the hidden prompt, type the domains to proxy, separated by spaces or commas, and press Return. Each entry covers the domain and its subdomains. Pressing Return on a new installation starts with an empty list and routes everything directly.

## Check status

Run this at any time, or use `./status.sh` from the extracted ZIP or a checkout.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.5.0/status.sh | /bin/bash
```

The read-only check shows whether SpoofDPI is running, which enabled macOS network services are configured to use its local proxy (PAC, HTTP, or HTTPS), and how many base domains are configured. A base domain and its wildcard count as one entry. A list kept after uninstall appears as saved. Only the counts are displayed for domains.

## Check a domain’s route

Run this command and enter one hostname at the hidden prompt. From the ZIP or a checkout, run `./route.sh` to use the checker entirely offline.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.5.0/route.sh | /bin/bash
```

The checker reads your Mac’s current system proxy settings and, when selected, the installed local PAC file. It reports SpoofDPI, direct, or another configured proxy. A match in this setup’s PAC means SpoofDPI is tried first and a direct connection is allowed if it is unavailable. HTTP and HTTPS appear separately when their routes differ.

The command downloads the checker before asking for a hostname. The lookup itself runs locally without DNS or a connection to the destination. Your input and configured domains stay out of the output. Custom or remote PAC logic that the checker cannot evaluate offline yields **Unknown**.

## Add or remove domains

Run this command on a Mac where the local SpoofDPI proxy and PAC helper are running. From an extracted ZIP or checkout, run `./domains.sh`.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.5.0/domains.sh | /bin/bash
```

Choose `add` or `remove`, then type one or more domains at the hidden prompt, separated by spaces or commas. A base domain and its wildcard refer to one selection. Press Return at either prompt to cancel. Duplicate additions and removals of absent entries leave the proxy running without a restart.

When the selection changes, the editor updates the local files, restarts SpoofDPI, and verifies that the proxy is listening and the PAC helper serves the updated rules. For services already using this PAC, it switches between the helper’s two loopback paths so applications receive a changed PAC URL for new connections. Restarting the proxy can interrupt an existing proxied connection.

The editor prints counts. Domain names stay in the local config files, out of command arguments, download URLs, and shell history. Existing setups also keep their custom resolver and unrelated rules. If activation fails, the editor restores the previous selection. Rerunning the command recovers an interrupted edit.

Setup remains available to replace the entire selection. It stores `domains.txt`, `spoofdpi.toml`, and `proxy.pac` in `~/.config/spoofdpi/`. Older installations with matching PAC and TOML rules can use the editor without creating a separate list file.

## How routing works

| Component | Role |
| --- | --- |
| SpoofDPI | Listens on `127.0.0.1:8080`, uses DNS over HTTPS, and applies first-byte splitting to selected domains. |
| Proxy auto-configuration (PAC) | Selects the local proxy for matching hosts and allows a direct connection if the proxy is unavailable. |
| PAC helper | Serves the generated file at `http://127.0.0.1:18081/proxy.pac` on the Mac's loopback interface. |
| Login services | Homebrew starts SpoofDPI. The `local.spoofdpi.pac` LaunchAgent starts the PAC helper. |

## Uninstall

Run this command in Terminal as the user who ran setup. From the extracted ZIP or a checkout, run `./uninstall.sh`.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.5.0/uninstall.sh | /bin/bash
```

Choose **Keep** (the default) to save `~/.config/spoofdpi/domains.txt` for a future setup, or **Delete** to remove it. Both choices remove the generated proxy rules and PAC file. Uninstall reports any manually edited files it leaves for you to review.

Beginning with v1.2, setup saves each network service’s previous automatic proxy URL and enabled state locally before applying its settings. Rerunning setup preserves the original values. Uninstall restores and verifies those settings before stopping the local services. If you changed a proxy setting yourself later, you can keep that change. If a saved service belongs to another macOS network location, switch to that location and rerun uninstall to finish.

Version 1.1 did not save the previous proxy settings. If a service still uses the local PAC and has no saved settings, uninstall asks you to enter the previous URL and enabled state, explicitly disable automatic proxy configuration, or cancel.

Uninstall removes the SpoofDPI Homebrew package when v1.2 setup installed it. Previously installed packages and Homebrew itself are preserved.
