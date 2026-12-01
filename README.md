# SpoofDPI settings for macOS

Route selected domains through a local SpoofDPI proxy to work around deep packet inspection. Other domains connect directly. This configuration uses SpoofDPI 1.5.5, Homebrew, and macOS automatic proxy configuration (PAC).

| File | Purpose |
| --- | --- |
| `config/spoofdpi.toml` | Runs an HTTP proxy on `127.0.0.1:8080`, caches DNS-over-HTTPS responses, and applies first-byte splitting to the selected domains. |
| `config/proxy.pac` | Sends matching domains and their subdomains to the local proxy. Allows a direct connection if the proxy is unavailable. |
| `config/pac_server.py` | Serves the PAC file at `http://127.0.0.1:18081/proxy.pac`. |
| `LaunchAgents/local.spoofdpi.pac.plist` | Starts the PAC server when the user signs in. |
| `LaunchAgents/sh.brew.spoofdpi.plist` | Records the Homebrew service definition from an Apple Silicon Mac. Homebrew installs its own copy when starting the service. |

## Set up on a Mac

1. From the extracted ZIP or repository root, install the files. If you already use SpoofDPI, save your current configuration before copying.

   ```sh
   brew install spoofdpi
   mkdir -p "$HOME/.config/spoofdpi" "$HOME/Library/LaunchAgents"
   cp config/* "$HOME/.config/spoofdpi/"
   cp LaunchAgents/local.spoofdpi.pac.plist "$HOME/Library/LaunchAgents/"
   ```

2. In the installed `proxy.pac`, replace `selected.invalid` with a domain you want to proxy. In `spoofdpi.toml`, replace both the base domain and its wildcard entry. Repeat this pattern for additional domains. The public template uses a reserved placeholder and SpoofDPI's default HTTPS resolver. To choose your own resolver, set `https-url` under `[dns]`.

3. Start the services. The PAC helper uses `/usr/bin/python3`.

   ```sh
   brew services start spoofdpi
   launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.spoofdpi.pac.plist"
   curl --fail http://127.0.0.1:18081/proxy.pac
   ```

4. In **System Settings → Network → Wi-Fi → Details → Proxies**, enable **Automatic proxy configuration**, enter `http://127.0.0.1:18081/proxy.pac`, and apply. For another network service, configure its proxy settings instead. Applications that honor the macOS proxy settings will use the PAC file.

After editing the TOML file, run `brew services restart spoofdpi`. The PAC helper reads its file on each request. To stop using the setup, restore the previous proxy setting for that network service, then stop the services.

```sh
launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.spoofdpi.pac.plist"
brew services stop spoofdpi
```
