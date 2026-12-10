# Velux Active with Netatmo - Home Assistant Integration

A Home Assistant custom integration for **Velux Active with Netatmo** (`KIX 300`) and **Velux App Control** (`KIG 300`) gateways.

Control your VELUX roof windows, roller shutters, awning blinds, departure mode, automatic ventilation, and room climate sensors — with realtime cover updates over the VELUX event stream.

## What Works Out of the Box vs. Gateway Pairing

VELUX requires cryptographic signing for security-sensitive actions (moving roof windows and unlocking departure mode). The integration can pair directly with your gateway over your local network during setup — no app patching or manual extraction needed.

| Feature | Works out of the box? |
| --- | --- |
| Roller shutters & awning blinds (open, close, position, stop) | Yes |
| Room climate sensors (temperature, CO₂, humidity, illuminance, AQI) | Yes |
| Auto Ventilation & Silent Operation switches | Yes |
| Gateway Departure Mode — **Lock (away)** | Yes |
| Stop all movements & Identify buttons | Yes |
| Indoor climate sensor controlled-products setting & diagnostics | Yes |
| Roof windows (open, close, position, stop) | Requires one-time gateway pairing |
| Gateway Departure Mode — **Unlock (home)** | Requires one-time gateway pairing |

---

## Installation

### Home Assistant Marketplace (Recommended)

Available in the [Home Assistant Marketplace](https://www.home-assistant.io/integrations/marketplace/) (built into Home Assistant 2026.11 and later, replacing HACS).

[![Open your Home Assistant instance and open Velux Active with Netatmo in Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Niek&repository=ha-velux-active&category=integration)

1. Click the button above, or open **Settings → Marketplace** and search for **Velux Active with Netatmo**.
2. Select **Install** and confirm.
3. Restart Home Assistant if prompted, then continue with [Setup](#setup).

> Existing HACS installations migrate to Marketplace automatically after upgrading to Home Assistant 2026.11 — you don't need to reinstall.
>
> On Home Assistant versions before 2026.11, install via **HACS** (the button above works for HACS too), select **Download**, and restart Home Assistant.

### Manual Installation

Copy `custom_components/velux_active` into your Home Assistant `/config/custom_components/` directory and restart Home Assistant.

### Updating

For Marketplace and HACS installs, updates appear automatically under **Settings → Updates**. Install the update and restart Home Assistant to apply it.

---

## Setup

1. Go to **Settings → Devices & Services → Add Integration**.
2. Search for **Velux Active with Netatmo**.
3. Sign in with your VELUX ACTIVE account email and password.
4. Choose how to set up roof-window signing keys:
   - **Pair with gateway** *(recommended)* — automatically retrieves keys from your gateway on the local network.
   - **Enter keys manually** — use existing keys you already have.
   - **Skip roof-window signing** — choose this if you only control shutters, blinds, or sensors.

### Pairing With Your Gateway

**Before you start:**
- Home Assistant and the VELUX gateway must be on the same local network.
- Home Assistant must be able to reach the gateway's IP address or hostname on TCP port `25050` during pairing.
- You'll need to press the physical button on the gateway.

**Steps:**
1. Choose **Pair with gateway** during setup (if you have multiple gateways, pick the one to pair). Home Assistant automatically asks the VELUX cloud to put the gateway into pairing mode and discovers it on your local network via mDNS (you can also enter the gateway's IP address or hostname manually if Home Assistant is on another subnet/VLAN).
2. Wait for the gateway LED to blink **green**.
3. Briefly press the configuration button on the gateway.
4. Wait for the LED to pulse slowly in **white**, then submit the form in Home Assistant to finish retrieving and storing the signing keys.

### Updating Keys Later

To pair a gateway or update keys on an existing installation, open the integration's **Configure** (options) menu in Home Assistant. Do not edit Home Assistant `.storage` files directly.

If local pairing isn't possible on your network, see the [advanced manual key extraction guide](dev/signing-key-extraction.md).

---

## Entities

| Device | Entities | Notes |
| --- | --- | --- |
| **Roof windows** | Cover (open, close, stop, set position)<br>**Auto Ventilation** switch<br>**Silent Operation** switch *(if supported)*<br>**Identify** button | Movement requires signing keys. Exposes `secure_position` and `rain_position` attributes when reported. |
| **Roller shutters & awning blinds** | Cover (open, close, stop, set position)<br>**Silent Operation** switch *(if supported)*<br>**Identify** button | Works without signing keys. |
| **Gateway (`NXG`)** | **Departure Mode** lock<br>**Stop all movements** button<br>**Identify** button<br>**Connectivity** diagnostic binary sensor | *Opt-in diagnostics (disabled by default):* **Reported rain** binary sensor, **Wi-Fi signal strength**, and **Wi-Fi signal quality**. |
| **Room climate** | **Temperature**, **CO₂**, **Humidity**, **Illuminance**, and **Air quality index** sensors | Grouped per room; includes comfort thresholds and algorithm status as attributes. |
| **Indoor climate sensor (`NXS`)** | **Battery** diagnostic sensor<br>**Controlled products** select (`windows` / `external_covers`)<br>**Identify** button | *Opt-in diagnostics (disabled by default):* **Battery voltage**, **Battery state**, **RF signal strength**, and **RF signal quality**. |
| **Departure switch (`NXD`)** | **Battery** diagnostic sensor<br>**Identify** button | *Opt-in diagnostics (disabled by default):* **Battery voltage**, **Battery state**, **RF signal strength**, and **RF signal quality**. |

### Good to Know

- **Realtime updates:** Cover movement and position changes update as they arrive over the VELUX cloud WebSocket stream. Regular 30-second polling continues in the background for climate, gateway, and diagnostic data (and as a fallback for missed events).
- **Departure Mode:** Locking sets the gateway to *away* and blocks all window and blind movement (useful for alarm automations; no signing keys needed). Unlocking returns the gateway to *home* and requires signing keys.
- **Automatic ventilation:** Turns the gateway's ventilation algorithm on or off per roof window without needing signing keys. When off, the window only moves on manual commands from Home Assistant or the VELUX app.
- **Rain behavior:** Signed roof-window commands always include the VELUX rain override so they don't get stuck on stale cloud rain data. When it is actually raining, VELUX hardware still caps openings at 50% and closes them after at most 15 minutes. The opt-in **Reported rain** sensor can lag behind real weather — treat it as informational rather than a safety trigger.

---

## Troubleshooting

### Gateway pairing fails
Check that:
- Home Assistant and the VELUX gateway are on the same local network (no VLAN/firewall blocking TCP port `25050`). If mDNS discovery is blocked across subnets/VLANs, enter the gateway's IP address or hostname manually.
- The gateway LED is blinking **green** *before* you briefly press the physical configuration button.
- The gateway LED is pulsing slowly in **white** when you press **Submit** in Home Assistant.

If pairing still fails, power-cycle the gateway for 30 seconds and try again, or use [manual key extraction](dev/signing-key-extraction.md).

### API rate limit errors
If your logs show `API limit exceeded. This could be your Application limit or User limit`, Netatmo has temporarily throttled the account (limits are shared across integrations using the same account). It usually clears within 30–60 minutes. Avoid restarting Home Assistant repeatedly in quick succession.

### Covers show `unknown` after startup
This usually means the gateway was temporarily unreachable or the API was rate-limited when Home Assistant started. The integration retries automatically on the next poll. If devices stay `unknown` after a few minutes, check that the gateway has a solid green LED and internet access.

### Gateway goes offline
If the gateway drops its cloud connection, the official VELUX app will usually be unable to control devices too. Unplugging the gateway for 30 seconds and plugging it back in generally resolves it.

### A roof window is detected as a shutter (or vice versa)
The VELUX API reports roof windows and shutters under the same module type (`NXO`). The integration uses the reported `velux_type` field first and only falls back to name keywords (`window`, `fenetre`, `fenêtre`, `fenster`, `raam`, `finestra`) when `velux_type` is missing.

If a window is still misclassified, enable debug logging to find its module ID:

```yaml
logger:
  logs:
    custom_components.velux_active: debug
```

Restart Home Assistant, look for a line like:

```text
Cover entity created: id=aabbcc1122334455 name='Window 1' is_window=True signing=True
```

and add the module ID to `WINDOW_MODULE_IDS` in `custom_components/velux_active/cover.py` (or open an issue with that log line).

---

## Advanced & Developer Details

<details>
<summary>How roof-window signing works</summary>

VELUX signs roof-window position commands with HMAC-SHA512 using the key retrieved during gateway pairing:

```text
msg    = f"target_position{position}{timestamp}{nonce}{device_id}"
hash   = HMAC-SHA512(key=base64decode(HashSignKey), msg=msg)
result = base64encode(hash).replace('+', '-').replace('/', '_')
```

When multiple windows are commanded together (e.g. via a Home Assistant cover group), commands arriving within 150 ms are combined into a single API request with a shared timestamp and incrementing nonces, matching the VELUX app.

</details>

<details>
<summary>Standalone debug CLI (<code>client.py</code>)</summary>

This repository includes `client.py`, a standalone `uv` script for testing login, device discovery, raw API responses, realtime events, and cover commands outside Home Assistant.

Both the integration and `client.py` identify as Android app version `791304000` (app 3.4.0.0). You can override this in the CLI with `--app-version` or `VELUX_APP_VERSION`.

```sh
./client.py login you@example.com 'your-password'
./client.py list-devices --email you@example.com --password 'your-password'
./client.py raw-homesdata --email you@example.com --password 'your-password'
./client.py watch-events --email you@example.com --password 'your-password'
./client.py set-cover-position <device_id> 50 --email you@example.com --password 'your-password'
```

To reuse OAuth tokens from an existing Home Assistant instance without printing them:

```sh
eval "$(ssh root@HOME_ASSISTANT_HOST 'cat /config/.storage/core.config_entries' | jq -r '.data.entries[] | select(.domain == "velux_active").data | @sh "export VELUX_ACCESS_TOKEN=\(.access_token) VELUX_REFRESH_TOKEN=\(.refresh_token) VELUX_EXPIRES_AT=\(.token_expires_at)"')"
./client.py list-devices
```

</details>
