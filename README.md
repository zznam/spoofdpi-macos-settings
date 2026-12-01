# SpoofDPI settings for macOS

Route selected domains and their subdomains through a local SpoofDPI proxy. Other traffic from applications that use the macOS proxy settings connects directly.

## Set up a new Mac

Paste this command into Terminal while signed in as the user who will use the proxy.

```sh
curl -fsSL https://raw.githubusercontent.com/zznam/spoofdpi-macos-settings/v1.1.0/setup.sh | /bin/bash
```

From an extracted release ZIP or a local checkout, run `./setup.sh` instead. Setup installs SpoofDPI with Homebrew, starts the local proxy and PAC helper, and configures automatic proxy selection for the network service you choose. If Homebrew is missing, setup offers to install it.

At the hidden prompt, type the domains to proxy, separated by spaces or commas, and press Return. Each entry covers the domain and its subdomains. Pressing Return on a new installation starts with an empty list and routes everything directly.

## Change your selection

Run the same command again. Enter a new list to replace the selection, press Return to keep it, or enter `-` to clear it. Setup stores the list in `~/.config/spoofdpi/domains.txt` and generates the matching `spoofdpi.toml` and `proxy.pac` in that directory. The files are readable and writable only by your user. Setup never sends the list to GitHub or includes it in a download URL.

An existing custom installation may have its own rules and resolver. Setup stops if it finds unmanaged configuration it would overwrite. Back up and move that directory if you want to switch to this setup.

## How routing works

| Component | Role |
| --- | --- |
| SpoofDPI | Listens on `127.0.0.1:8080`, uses DNS over HTTPS, and applies first-byte splitting to selected domains. |
| Proxy auto-configuration (PAC) | Selects the local proxy for matching hosts and allows a direct connection if the proxy is unavailable. |
| PAC helper | Serves the generated file at `http://127.0.0.1:18081/proxy.pac` on the Mac's loopback interface. |
| Login services | Homebrew starts SpoofDPI. The `local.spoofdpi.pac` LaunchAgent starts the PAC helper. |

## Turn it off

In **System Settings → Network**, open the configured service, then **Details → Proxies**. Restore its previous automatic proxy setting. To stop the background services and prevent the PAC helper from starting at the next login, run the following commands.

```sh
launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.spoofdpi.pac.plist"
rm -f "$HOME/Library/LaunchAgents/local.spoofdpi.pac.plist"
brew services stop spoofdpi
```

Your local domain list stays in `~/.config/spoofdpi/` for the next setup.
