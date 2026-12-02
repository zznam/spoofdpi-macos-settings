# SpoofDPI settings for macOS

Route selected domains and their subdomains through a local SpoofDPI proxy. Other traffic from applications that use the macOS proxy settings connects directly.

## Set up a new Mac

Paste this command into Terminal while signed in as the user who will use the proxy.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/setup.sh | /bin/bash
```

From an extracted release ZIP or a local checkout, run `./setup.sh` instead. Setup installs SpoofDPI with Homebrew, starts the local proxy and PAC helper, and configures automatic proxy selection for the network service you choose. If Homebrew is missing, setup offers to install it.

Run `./setup.sh --preflight` for a read-only readiness check before starting setup. It reports local prerequisites, available network services, and whether the two required ports are available for setup. This command runs the preview on a new Mac.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/setup.sh | /bin/bash -s -- --preflight
```

At the hidden prompt, type the domains to proxy, separated by spaces or commas, and press Return. Each entry covers the domain and its subdomains. Pressing Return on a new installation starts with an empty list and routes everything directly.

## Check status

Run this at any time, or use `./status.sh` from the extracted ZIP or a checkout.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/status.sh | /bin/bash
```

The read-only check shows whether SpoofDPI is running, which enabled macOS network services are configured to use its local proxy (PAC, HTTP, or HTTPS), and how many base domains are configured. A base domain and its wildcard count as one entry. A list kept after uninstall appears as saved. Only the counts are displayed for domains.

For scripts, `./status.sh --json` returns a versioned JSON report with the daemon state, network services, configured and saved domain counts, and any fields the check could not read. Add `--health` to test the proxy listener and confirm that both loopback PAC URLs serve the installed file with a PAC content type. You can combine the options in a single command.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/status.sh | /bin/bash -s -- --json --health
```

An incomplete report exits with status 1. With `--health`, a stopped or degraded service also exits with status 1. The health check contacts only loopback.

### Check one network service

Use `./status.sh --service "Wi-Fi"` to inspect that service’s PAC, HTTP, and HTTPS proxy settings. Give its exact macOS network service name. A disabled service is reported explicitly. An unknown service or unreadable settings return status 1. Daemon and domain counts still describe the Mac.

### Watch for status changes

```sh
./status.sh --service "Wi-Fi" --health --watch 5 --count 3 --json
```

This takes three fresh samples and waits five seconds between reports. JSON mode writes one complete object per line. Omit `--count` to watch until Control-C. A bounded watch exits with the status of its final sample.

### Check local file permissions

`./status.sh --permissions` checks the configuration directory, routing files, and managed recovery records for unexpected owners, symbolic links, file types, and group or other POSIX permissions. It prints the affected managed items without displaying their contents. Findings return status 1. The check reads Unix mode bits. macOS ACLs and user-created exports are outside its scope.

## Check a domain’s route

Run this command and enter one hostname at the hidden prompt. From the ZIP or a checkout, run `./route.sh` to use the checker entirely offline.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/route.sh | /bin/bash
```

The checker reads your Mac’s current system proxy settings and, when selected, the installed local PAC file. It reports SpoofDPI, direct, or another configured proxy. A match in this setup’s PAC means SpoofDPI is tried first and a direct connection is allowed if it is unavailable. HTTP and HTTPS appear separately when their routes differ.

The command downloads the checker before asking for a hostname. The lookup itself runs locally without DNS or a connection to the destination. Your input and configured domains stay out of the output. Custom or remote PAC logic that the checker cannot evaluate offline yields **Unknown**.

Use `./route.sh --explain` to see which setting determined the result, such as a PAC match, a bypass rule, or a manual proxy. Use `--repeat` to check several hostnames in one session. Each query reloads the settings, and a blank entry ends the session. Both options work together.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/route.sh | /bin/bash -s -- --repeat --explain
```

### Check a URL or a local file

- `./route.sh --url` accepts an HTTP or HTTPS URL at a hidden prompt and reports the route for that protocol. Paths, credentials, and query strings stay out of the output. Use `--repeat` or `--explain` as needed.
- `./route.sh --file "$HOME/Downloads/hosts.txt"` reads one hostname per line. Add `--url` for a file of URLs. Blank lines and full-line `#` comments are skipped. The check uses one snapshot of the settings and reports per-protocol totals, invalid entries, and entries with unknown routes. An invalid or unknown result returns status 1.

## Add or remove domains

Run this command on a Mac where the local SpoofDPI proxy and PAC helper are running. From an extracted ZIP or checkout, run `./domains.sh`.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/domains.sh | /bin/bash
```

Choose `add` or `remove`, then type one or more domains at the hidden prompt, separated by spaces or commas. A base domain and its wildcard refer to one selection. Press Return at either prompt to cancel. Duplicate additions and removals of absent entries leave the proxy running without a restart.

When the selection changes, the editor updates the local files, restarts SpoofDPI, and verifies that the proxy is listening and the PAC helper serves the updated rules. For services already using this PAC, it switches between the helper’s two loopback paths so applications receive a changed PAC URL for new connections. Restarting the proxy can interrupt an existing proxied connection.

The editor prints counts. Domain names stay in the local config files, out of command arguments, download URLs, and shell history. Existing setups also keep their custom resolver and unrelated rules. If activation fails, the editor restores the previous selection. Rerunning the command recovers an interrupted edit.

Setup remains available to replace the entire selection. It stores `domains.txt`, `spoofdpi.toml`, and `proxy.pac` in `~/.config/spoofdpi/`. Older installations with matching PAC and TOML rules can use the editor without creating a separate list file.

### Preview, import, export, or check a selection

| Command from an extracted ZIP or checkout | What it does |
| --- | --- |
| `./domains.sh --dry-run add` or `./domains.sh --dry-run remove` | Prompts privately and reports how many entries would change and the resulting total. Leaves files and services untouched. |
| `./domains.sh import "$HOME/Downloads/domains.txt"` | Merges entries from a local UTF-8 text file. Accepts spaces, commas, and newlines, skips duplicates and `#` comments, and shows the change count before asking to apply it. |
| `./domains.sh export "$HOME/domains-backup.txt"` | Saves the active or retained selection as a new, owner-only plaintext file. An existing destination is preserved. |
| `./domains.sh check` | Checks the PAC, the matching SpoofDPI rule, and the saved list when present. Exits with status 0 when they agree, or 1 for a mismatch, a pending edit, or a retained-only list. |

Use these additional commands to compare or synchronize an entire selection.

| Command | What it does |
| --- | --- |
| `./domains.sh diff FILE` | Compares a local file to the active selection. Reports how many entries would be added or removed and the resulting count. A difference is a successful comparison. |
| `./domains.sh replace FILE` | Shows the same counts and asks for confirmation before applying the desired selection. An empty or comment-only file requires typing `CLEAR` to remove every entry. |
| `./domains.sh coverage` | Counts explicit entries, entries already covered by a selected parent domain, and independent entries. Works with active and retained lists. |

These commands also work from the published script. This command checks the local configuration.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/domains.sh | /bin/bash -s -- check
```

Import and export operate on the path you supply. Choose a folder outside cloud sync to keep an exported copy on this Mac.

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
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/uninstall.sh | /bin/bash
```

Run `./uninstall.sh --plan` to preview what uninstall can restore, which decisions it would ask you to make, and what would happen to local components. The preview leaves your settings in place. To preview from Terminal without a checkout, run this command.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/uninstall.sh | /bin/bash -s -- --plan
```

Choose **Keep** (the default) to save `~/.config/spoofdpi/domains.txt` for a future setup, or **Delete** to remove it. Both choices remove the generated proxy rules and PAC file. Uninstall reports any manually edited files it leaves for you to review.

Beginning with v1.2, setup saves each network service’s previous automatic proxy URL and enabled state locally before applying its settings. Rerunning setup preserves the original values. Uninstall restores and verifies those settings before stopping the local services. If you changed a proxy setting yourself later, you can keep that change. If a saved service belongs to another macOS network location, switch to that location and rerun uninstall to finish.

Version 1.1 did not save the previous proxy settings. If a service still uses the local PAC and has no saved settings, uninstall asks you to enter the previous URL and enabled state, explicitly disable automatic proxy configuration, or cancel.

Uninstall removes the SpoofDPI Homebrew package when v1.2 setup installed it. Previously installed packages and Homebrew itself are preserved.

## Verify a release download

The setup, uninstall, and domain-management commands verify the release ZIP against the SHA-256 digest recorded in the version tag before extracting it. To verify a copy yourself, run these commands in the directory containing `spoofdpi-macos-settings.zip`.

```sh
curl -fsSLO https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.7.0/release/SHA256SUMS
shasum -a 256 -c SHA256SUMS
```

The release builder uses only committed files. The macOS workflow runs the tests and rebuilds the ZIP on Apple Silicon and Intel. Tagged builds also compare the result with the published reference digest.
