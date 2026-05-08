# Sony DN1080 — Home Assistant integration

A local-push Home Assistant custom integration for the **Sony STR-DN1080** A/V receiver and likely sister models that speak Sony's Audio Control / Scalar Web API on port 10000.

Talks to the receiver entirely on the LAN — no cloud, no Sony account, no proxy. State updates arrive via WebSocket subscriptions, so volume / source / power changes from the remote or front panel show up in Home Assistant immediately.

## Features

- **Per-zone media players** — Main, Zone 2, HDMI Zone (auto-discovered). Power, volume, mute, source select. Sub-zones use `setActiveTerminal` so the receiver can stay awake while a single output is silenced.
- **Speaker level trims** — One slider per channel the receiver actually exposes (`subwoofer`, `front L/R`, `center`, `surround L/R`, `height L/R`, …). Range and step are read from the device at startup.
- **Custom EQ** — Bass and Treble sliders for every speaker group (Front / Center / Surround / Height), again with the device's own range.
- **Sound field select** — `A.F.D.`, `Multi Stereo`, `Direct`, `Dolby Surround`, `Neural:X`, … — populated from the receiver's `candidate` list, so you only ever see modes the device supports.
- **Sound optimizer select** — Off / Normal / Low.
- **Pure Direct switch.**
- **Subwoofer mute switch** — Pins the subwoofer trim to −10 dB while engaged and remembers the prior level so the slider returns to where you had it. The remembered level survives Home Assistant restarts.
- **Audio format sensor** *(diagnostic)* — Surfaces whatever `getPlayingContentInfo` reports for the main zone. DN1080 only fills this in for USB / Bluetooth / FM playback — for HDMI inputs it stays `unknown` because the receiver does not expose decoded HDMI format over the API.
- **SSDP auto-discovery** — Reads `dd.xml` to learn the receiver's Scalar Web API base URL; survives DHCP leases changing the receiver's IP.
- **Stable identity** — `unique_id` is the receiver's MAC address, so a config entry is not lost when the IP changes.

The slider trim controls are placed in the device page's **Configuration** section so the daily controls (zones, sound field, mute switches) stay clean above them.

## Supported devices

Tested on **STR-DN1080**. The integration uses runtime introspection (`getSupportedApiInfo`, `getCurrentExternalTerminalsStatus`, candidate lists) so any sibling Sony AVR with the Scalar Web API on port 10000 should work to a similar degree, though the mix of available inputs / sound fields / EQ targets will follow the device.

If you successfully use it on another model, please open a PR adding the model to this list.

## Installation

### HACS (recommended)

1. In Home Assistant, open **HACS → Integrations → ⋯ → Custom repositories.**
2. Add `https://github.com/Gorke07/ha-sony-dn1080` as an **Integration** repository.
3. Install **Sony DN1080**.
4. Restart Home Assistant.
5. Add the integration via **Settings → Devices & Services → Add Integration → Sony DN1080**, or accept the SSDP discovery prompt.

### Manual

Copy the `custom_components/sony_avr/` directory from this repo into your Home Assistant `config/custom_components/` directory, restart Home Assistant, then add the integration as above.

## Configuration

- **Auto-discovery (preferred):** The receiver advertises itself via SSDP. Home Assistant should prompt you to add it shortly after it powers on.
- **Manual:** Enter the receiver's IP. Port 10000 is assumed (`http://<ip>:10000/sony`).

The receiver must have **Network Standby** enabled (System Settings → Network Standby → On) for the integration to wake it from standby; without Network Standby on, the AVR drops the API after a few seconds of idle and HA can no longer reach it.

## Entities created

| Domain | Entity (per receiver) | Notes |
|---|---|---|
| `media_player` | `sony_dn1080`, `sony_dn1080_zone_2`, `sony_dn1080_hdmi_zone` | Sub-zones appear if the receiver reports them. |
| `number` | speaker level trims (one per available channel) | Range / step from device. **Configuration** category. |
| `number` | EQ trims (Bass + Treble × Front / Center / Surround / Height) | Range / step from device. **Configuration** category. |
| `select` | `sound_field`, `sound_optimizer` | Options from device's `candidate` list. |
| `switch` | `pure_direct`, `subwoofer_mute` | Subwoofer mute remembers the prior level via `RestoreEntity`. |
| `sensor` | `audio_format` | **Diagnostic** category. Best-effort; see caveats. |

## How it talks to the receiver

- **HTTP JSON-RPC** over `http://<host>:10000/sony/{system,audio,avContent,guide}` for commands.
- **WebSocket subscriptions** on the same paths for push notifications (`notifyPowerStatus`, `notifyVolumeInformation`, `notifyPlayingContentInfo`, `notifyExternalTerminalStatus`). Reconnects with backoff if the receiver drops the socket.
- **Polling fallback** every 10 minutes as a safety net.

The integration calls each `getSpeakerSettings` / `getCustomEqualizerSettings` / `getSoundSettings` target *individually* at startup — DN1080 collapses the per-target candidate list when the call uses an empty target, so without per-target queries the slider min/max would be wrong.

## Caveats

- **HDMI audio format is not exposed.** `getPlayingContentInfo` returns an empty payload for HDMI inputs on DN1080. The audio-format sensor only populates while USB / Bluetooth / FM is the active source.
- **No `notifySoundSettings` on DN1080.** Changes to sound field / optimizer / Pure Direct from the remote are not pushed; the integration applies them optimistically when *you* change them and otherwise re-reads on the periodic poll.
- **Network Standby trade-off.** Required for any wake-from-standby behaviour; raises idle power draw a couple of watts. With it disabled, the integration cannot reach the receiver while it's off.
- **Zone 2 / HDMI Zone source restrictions.** Sony enforces them server-side; some inputs the main zone supports are rejected on sub-zones with API error 40005.

## Acknowledgements

- [`rytilahti/python-songpal`](https://github.com/rytilahti/python-songpal) for the device-info dump used to confirm DN1080's exact method/version/target list.
- [`torandreroland/homebridge-sony-audio-control`](https://github.com/torandreroland/homebridge-sony-audio-control) for the `switchNotifications` quirks (especially the "empty list means everything" trap on the discover step).
- [`Goose66/SonyAVR-polyglot2`](https://github.com/Goose66/SonyAVR-polyglot2) for the minimal Python pattern of POST + SSDP + dd.xml parsing.
- Sony's [Audio Control API examples](https://github.com/sonydevworld/audio_control_api_examples).

## License

MIT — see [LICENSE](LICENSE).
