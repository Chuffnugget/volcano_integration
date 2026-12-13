# Storz & Bickel Volcano Hybrid for Home Assistant

[![HACS](https://img.shields.io/badge/HACS-Default-orange.svg)](https://github.com/hacs/default/blob/master/integration)
[![Release downloads](https://img.shields.io/github/downloads/chuffnugget/volcano_integration/total?label=release%20downloads)](https://github.com/Chuffnugget/volcano_integration/releases)
[![HACS Action](https://github.com/Chuffnugget/volcano_integration/actions/workflows/validate.yaml/badge.svg)](https://github.com/Chuffnugget/volcano_integration/actions/workflows/validate.yaml)
[![hassfest](https://github.com/Chuffnugget/volcano_integration/actions/workflows/hassfest.yml/badge.svg)](https://github.com/Chuffnugget/volcano_integration/actions/workflows/hassfest.yml)
[![Release](https://img.shields.io/github/v/release/Chuffnugget/volcano_integration)](https://github.com/Chuffnugget/volcano_integration/releases)
[![License](https://img.shields.io/github/license/Chuffnugget/volcano_integration)](https://github.com/Chuffnugget/volcano_integration/blob/master/LICENSE)
[![PayPal.Me](https://img.shields.io/badge/PayPal.Me-chuffnugget-00457C?logo=paypal)](https://www.paypal.me/chuffnugget)

Control the temperature, heater and air pump over Bluetooth. Home Assistant
runs your [workflows](#workflows), so you can close the app on your phone.

<img src="images/volcano-hybrid-card.png" alt="Volcano Hybrid card showing 180 °C with heat and air on" width="420">

[Installation](#installation) · [Dashboard card](#hybrid-dashboard-card) · [Controls](#controls) · [Actions](#actions) · [Workflows](#workflows) · [Troubleshooting](#troubleshooting)

## Installation

You’ll need Home Assistant 2024.11 or newer and either a local Bluetooth adapter
or an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy/)
with active connections enabled. Each connected Volcano uses one proxy slot.

1. Install **Volcano Integration** in HACS and restart Home Assistant.
2. Go to **Settings → Devices & services → Add integration → Volcano Integration**.
3. Choose your Volcano or enter its Bluetooth address. On the device page, press **Connect**.

[![Open this repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=chuffnugget&repository=volcano_integration&category=integration)

For a manual install, copy `custom_components/volcano_integration` to
`/config/custom_components/`, restart Home Assistant and follow steps 2 and 3.

## Hybrid dashboard card

Go to **Edit dashboard → Add card → Volcano Hybrid** and select your device.
The integration registers the card automatically, including on YAML dashboards.
You can rename the Volcano’s entities and use a separate card for each device.

The top reading is the current temperature. Tap the lower reading to enter a
target, or hold **−** or **+** to adjust it. Each step is one degree in the
Volcano’s own unit. To switch between °C and °F, change **Temperature unit**
on the device page or on the Volcano itself.

**HEAT** and **AIR** toggle the heater and pump. The Bluetooth symbol lights up
when Home Assistant is connected. **Power** connects, cancels a connection
attempt or turns off both outputs before disconnecting.

<details>
<summary>Display symbols, keyboard controls and holding − or +</summary>

The symbols down the left are Bluetooth, power, air and heat. Bluetooth and
power light up together when Home Assistant connects. The air and heat symbols
follow the pump and heater. The target dims when the heater is off.

- **Enter a target.** Tap the lower reading, enter a whole number and choose
  **Set temperature**. **Cancel** or Escape keeps the previous target.
- **Hold − or +.** The first step happens straight away. Repeats start after
  0.4 seconds. The card shows your selection as you hold the button and groups
  changes into fewer Bluetooth writes. If you switch units, rename the target
  entity or lose the connection, release the button and press again to continue.
- **Check the result.** Dashes mean a reading is missing. The message below
  the panel tells you if a command failed or the Volcano didn’t confirm it.

</details>

### Card settings

In the card editor, **Temperature button acceleration** defaults to 100%.
Set it to 0% for a steady pace or up to 300% to reach full speed sooner.
You can change the panel, display, button and status colours individually.
**Reset colours** restores the originals.

The extra controls are hidden by default. Turn on the ones you want below the
display. **Collapse extra controls** folds them away until you tap the heading.

- **Presets** from 170 to 230 °C in 5 °C steps (338 to 446 °F in 9 °F steps).
  Pick the ones you use and give them names if you like.
- **Brightness** with − and + buttons. Drag the slider to preview a value
  and release it to send the change.
- **Auto shutoff** to edit the delay. If Home Assistant displays hours, the
  card also shows the value in minutes.
- **Vibration** to turn the Volcano’s vibration on or off.
- **Script buttons** to start or stop individual scripts.
- **Stop all** to stop selected scripts and automations, turn off heat and air,
  and leave Bluetooth connected.

### Scripts and Stop all

Choose **Related scripts and automations** in the card editor. Turn on
**Show script buttons** to give each script a button. Use the arrows to
reorder buttons and the checkboxes to hide them. **Select all** shows or
hides the whole list. The **Extra controls** heading counts running scripts
even when their buttons are hidden.

While a script is running, its button changes to **Stop**. This cancels that
script’s current and queued runs and leaves the heater and pump as they are.

**Stop all** cancels the selected runs, including hidden scripts, then turns
off heat and air. Automations in the list have no buttons of their own.
They stay enabled and can run again on their next trigger.
With an empty list, **Stop all** just turns off heat and air.

You can start a script while disconnected if it includes a Connect action.
For scripts that need inputs, make a wrapper script that supplies them.

<details>
<summary>YAML examples for the card, presets and script buttons</summary>

Copy the device ID from the end of the URL on your Volcano’s device page.
This is all you need for the standard panel.

```yaml
type: custom:volcano-hybrid-card
device: YOUR_HOME_ASSISTANT_DEVICE_ID
```

This card adds just two presets. Enter them in Celsius even if your Volcano
uses Fahrenheit. In that case the buttons show 365 °F and 383 °F.

```yaml
type: custom:volcano-hybrid-card
device: YOUR_HOME_ASSISTANT_DEVICE_ID
show_temperature_presets: true
temperature_presets:
  - temperature: 185
  - temperature: 195
```

This example enables every extra control, puts Cooldown first and hides the
Cleanup button. **Stop all** still includes Cleanup and the timer automation.

```yaml
type: custom:volcano-hybrid-card
device: YOUR_HOME_ASSISTANT_DEVICE_ID
temperature_acceleration: 100
show_brightness: true
show_auto_shutoff: true
show_vibration: true
show_stop_all: true
show_script_buttons: true
show_temperature_presets: true
collapse_extras: false
stop_all_entities:
  - script.volcano_session
  - script.volcano_cooldown
  - script.volcano_cleanup
  - automation.volcano_timer
script_buttons:
  - entity: script.volcano_cooldown
  - entity: script.volcano_session
  - entity: script.volcano_cleanup
    show: false
temperature_presets:
  - temperature: 180
    name: Start
  - temperature: 195
    name: Finish
colors:
  current_temperature: "#ff850c"
  target_temperature: "#f4f5f0"
```

Replace the example IDs with yours. All `show_` options and `collapse_extras`
default to `false`. Use a whole number from 0 to 300 for `temperature_acceleration`.

- **Scripts.** Only scripts in `stop_all_entities` can have buttons. Use
  `script_buttons` to put them in order. Any you leave out appear afterwards
  in their original order. Use `show: false` to hide one.
- **Presets.** With `show_temperature_presets: true`, omit `temperature_presets`
  for all 13 buttons or use `[]` for none. If you supply a list, the card shows
  only those temperatures, in that order. Each temperature can appear once,
  with an optional `name` of up to 60 characters. Use `show: false` to hide a
  preset without losing its name.

</details>

<details>
<summary>YAML colour settings</summary>

Use `colors` in YAML. Quote each six-digit hex value so YAML keeps the `#`.
You can override just the colours you want. For example, add this to the
standard panel to change the current temperature, active buttons and errors.

```yaml
colors:
  current_temperature: "#ff9a32"
  active_border: "#ff9a32"
  active_text: "#ffca96"
  status_error: "#ff9999"
```

| Area | Keys |
| --- | --- |
| Panel | `panel_top`, `panel_bottom`, `card_background`, `card_border`, `shadow` |
| Screen | `screen_top`, `screen_bottom`, `screen_bezel`, `screen_border` |
| Readings | `current_temperature`, `target_temperature`, `icons`, `icon_glow` |
| Buttons | `button_background`, `button_border`, `button_text`, `button_symbols` |
| Active buttons | `active_background`, `active_border`, `active_text` |
| Disconnected buttons | `offline_border`, `offline_text` |
| Pointer and keyboard | `hover`, `pressed`, `focus` |
| Messages | `status_background`, `status_text`, `status_error` |

</details>

## Controls

Open the Volcano’s device page in **Settings → Devices & services**.
Press **Connect** to get the first readings. After a Home Assistant restart,
press **Connect** again or let a script connect for you.

<details>
<summary>Device controls, readings and supported ranges</summary>

| Control or reading | What it does |
| --- | --- |
| Current temperature | Shows the latest reading. Below 40 °C (104 °F) the Volcano may report no value. |
| Heater temperature setpoint | 40–230 °C or 104–446 °F. The Volcano uses whole degrees in its display unit. |
| Temperature unit | Changes °C or °F on the Volcano itself. |
| Heat and air | Separate on/off buttons and status sensors for the heater and pump. |
| Display brightness | 0–100% on the Volcano’s screen. |
| Auto shutoff | 30–360 minutes in one-minute steps. |
| Vibration | On/off switch under **Configuration**. |
| Bluetooth | Connect and disconnect buttons, connection status and the `connection_requested` attribute. |
| Device information | Firmware versions, serial number and operating time. |

The card finds these controls from the selected device. If you disable an
entity, its control on the card may be unavailable.

</details>

<details>
<summary>Device page screenshot</summary>

![Volcano device page in Home Assistant](https://github.com/user-attachments/assets/760427f6-65d0-484c-b7c7-76dfc21e16e4)

</details>

The temperature control rounds to a whole degree on the Volcano’s display.
For example, if Home Assistant uses °C and the Volcano uses °F, setting 177 °C
gives you 351 °F. The `set_temperature` action always takes Celsius.

**Disconnect** stops retries. If connected, it turns off heat and air first.
If the shutdown fails and Bluetooth is still available, you can retry.
If you want both off, use **Stop all** or **Disconnect** before reloading.
An integration reload on its own won’t stop a running heater or pump.

> If Home Assistant can’t confirm shutdown, check the heater and pump on the
> Volcano. When Bluetooth drops, use the physical controls.

## Actions

Prefix each action with `volcano_integration.`. With one Volcano you can omit
`device_id`. With several, choose one on each device action in the script.
Home Assistant checks your permission to control the matching entity and any
scripts or automations you ask it to stop.

| Action | Options |
| --- | --- |
| `connect` | Waits up to 180 seconds for the first readings. Set `timeout` to 1–900 seconds or `wait_until_connected: false` to continue immediately. |
| `disconnect` | Turn off heat and air, then disconnect. |
| `heat_on` / `heat_off` | Switch the heater on or off. |
| `pump_on` / `pump_off` | Switch the pump on or off. |
| `set_temperature` | `temperature` from 40 to 230 °C, rounded to a whole degree. `wait_until_reached` defaults to `true`. |
| `set_led_brightness` | `brightness` from 0 to 100%. |
| `set_auto_shutoff_setting` | `minutes` from 30 to 360. |
| `stop_all` | Optional `entity_id` list of scripts and automations. Also turns off heat and air. |
| `stop_automation_runs` | Requires `entity_id` of one or more automations. Cancels current and queued runs, leaves automations enabled and takes no `device_id`. |

```yaml
action: volcano_integration.set_temperature
data:
  device_id: YOUR_HOME_ASSISTANT_DEVICE_ID
  temperature: 190
  wait_until_reached: true
```

The wait ends on a fresh reading at or above the target. It won’t wait for
cooling. The action fails if the target changes, Bluetooth disconnects or five
minutes pass. Where the device supports it, Home Assistant checks the target
again before continuing.

## Workflows

This script starts at 170 °C and runs the pump for five seconds at each
5 °C step up to 200 °C. The final **Stop all** also runs if a device action
in the session fails. Add this script to **Related scripts and automations**
if you want the card’s **Stop all** button to cancel it mid-session.

```yaml
alias: Volcano Workflow 1
mode: single
sequence:
  - alias: Run the session
    continue_on_error: true
    sequence:
      - action: volcano_integration.connect
      - action: volcano_integration.set_temperature
        data:
          temperature: 170
          wait_until_reached: false
      - action: volcano_integration.heat_on
      - repeat:
          for_each: [170, 175, 180, 185, 190, 195, 200]
          sequence:
            - action: volcano_integration.set_temperature
              data:
                temperature: "{{ repeat.item }}"
                wait_until_reached: true
            - action: volcano_integration.pump_on
            - delay:
                seconds: 5
            - action: volcano_integration.pump_off
  - action: volcano_integration.stop_all
```

To end that session from another script, use its actual entity ID. The
`stop_all` action only cancels the runs you list in `entity_id`. The card’s
list applies only when you press **Stop all** on that card.

```yaml
alias: Stop Volcano session
mode: restart
sequence:
  - action: volcano_integration.stop_all
    data:
      entity_id:
        - script.volcano_workflow_1
```

Don’t leave the Volcano running unattended.

## Troubleshooting

- **Can’t connect?** Check Bluetooth on the Volcano, the adapter or proxy’s
  range and free connection slots. Retries start at five seconds and double
  up to five minutes. They continue after a Connect timeout.
- **Card missing?** Restart Home Assistant and refresh the dashboard. If you
  still see the old editor, hard-refresh the browser or clear the Companion
  app’s frontend cache. Check the logs for card registration errors. Removing
  the last Volcano removes the resource. If you only delete the resource,
  the integration adds it back the next time it loads.
- **Dashes below 40 °C?** The Volcano doesn’t report a temperature below
  40 °C (104 °F). You can still turn the heater on.
- **HEAT or AIR greyed out?** Check that the corresponding On button and
  status sensor are enabled on the device page. Home Assistant only lets
  you start the heater or pump if it can also send the matching Off command.
  Reconnect to refresh the Bluetooth controls.
- **Unexpected unit?** If the Volcano doesn’t report its display unit, the
  card uses °C. If you switch units and the Volcano doesn’t confirm the
  change, temperature controls wait for a fresh unit reading.
- **Stop all reports a slow script?** Home Assistant waits up to one second
  for automations and another for scripts before sending both OFF commands.
  Check any runs named in the warning and both outputs on the device.

<details>
<summary>Bluetooth proxies, connection status and retries</summary>

Home Assistant chooses a nearby adapter or active proxy each time it connects.
Select the Volcano during setup. There’s no separate proxy to pick in the
Volcano integration. If discovery misses the device, enter its Bluetooth
address manually. The adapter or proxy still needs to be in range.

Check **Volcano Bluetooth Status** on the device page.

| Status | What’s happening |
| --- | --- |
| `CONNECTING` | Home Assistant is opening the connection or fetching the first readings. |
| `CONNECTED` | The Bluetooth link is ready for commands. |
| `DISCONNECTED` | Check `connection_requested`. If it’s `true`, Home Assistant is still trying. If it’s `false`, press **Connect** to start. |

After a dropped connection, the integration clears the old readings and
retries. Press **Connect** to skip the delay or **Disconnect** to cancel.
If the adapter returns an incomplete list of Bluetooth services, the
integration clears the cached list and requests a fresh one on the next try.

</details>

<details>
<summary>Firmware differences, temperature units and update times</summary>

Some firmware can report a setting without letting Home Assistant change it.
The corresponding control stays unavailable. The vibration switch needs
both read and write access so it can check the result.

If the Volcano only reports its unit when it changes, the card uses °C
until the first report. If you select a unit before that first report and
the Volcano acknowledges the command, Home Assistant can accept the choice
after ten seconds without an update. A later report from the Volcano takes
precedence. If the firmware has no unit setting, the selector is unavailable.

Temperature updates about once a second. The target and display unit refresh
every five polls, and other settings and operating time about once a minute.
The Volcano can also send changes as they happen.

</details>

<details>
<summary>What happens if the Volcano doesn’t confirm a command?</summary>

Some firmware only reports changes. If the Volcano has already confirmed
that both outputs are off on this connection, **Disconnect** doesn’t need a
second report. Starting either output invalidates that confirmation.

If that firmware has sent no status since connecting, **Disconnect** waits
up to ten seconds. It can then close Bluetooth if the Volcano acknowledged
both OFF commands. Home Assistant sends a notification asking you to check
the device. **Stop all** still requires confirmation that both outputs are off.

If a start times out or you cancel it before confirmation, Home Assistant
tries to turn that output off again. If a temperature read fails while a
script is waiting for the target, the wait fails too. The example above
then calls **Stop all**.

</details>

For a [bug report](https://github.com/Chuffnugget/volcano_integration/issues),
include your Home Assistant version and Bluetooth adapter or proxy. You can
enable debug logging for `custom_components.volcano_integration` and download
diagnostics from the integration page. The report omits the device name and
Bluetooth address and redacts the serial number.

## What's new in v4.0.4

- You can now call `volcano_integration.stop_all` from scripts and automations.
  It stops the runs you select and turns off heat and air. Bluetooth stays
  connected and automations stay enabled.
- Once Home Assistant accepts **Stop all**, closing the dashboard or reloading
  the integration won’t interrupt it.
- Home Assistant checks that it can turn the heater or pump off before starting
  it. If a start times out, it tries to turn that output off again.
- Fixed a bug that could send a temperature in the wrong unit when switching
  between °C and °F. The card now shows when the Volcano hasn’t confirmed a setting.
- Fixed duplicate script starts, clipped auto shutoff times and a reversed
  brightness slider on right-to-left dashboards.

<details>
<summary>Earlier releases</summary>

### v4.0.3

- Hold **−** or **+** to scroll, tap the target to type a temperature or save named presets.
- Add brightness, auto shutoff, vibration, script buttons and **Stop all** to the card.
  Reorder or hide individual script buttons and collapse the extra controls.
- Fixed disconnects below 40 °C, rounding of auto shutoff times and conflicting
  commands when editing the card during shutdown.

### v4.0.0 and v4.0.1

- Added the Hybrid dashboard card, automatic registration, keyboard controls,
  custom colours and support for renamed entities and multiple Volcanos.
- Added device settings for vibration and temperature units. The card follows
  the Volcano’s °C or °F setting, even if Home Assistant uses a different unit.
- Added Bluetooth discovery through local adapters and active ESPHome proxies,
  manual address entry and duplicate detection.
- Fixed repeated warnings when the Volcano is unplugged and connections getting
  stuck after a unit change. Reconnects check for an available adapter or proxy.
- Disconnect now turns off the heater and pump first. Fixed incorrect pump
  status and stale readings after reconnecting.
- Added device targeting and a configurable Connect timeout. Temperature waits
  require a fresh reading. Failed actions report errors to scripts.
- Matched the auto shutoff range to the device, fixed brightness readings and
  added regular updates for settings and operating time.
- Added permission checks, diagnostics and firmware details on the device page.
  A card loading error no longer stops Bluetooth controls from working.
- Added HACS release ZIPs and download counts.

</details>

## Contributing

Bug reports and pull requests are welcome. The tests use a simulated Volcano.
They run on your development machine or in GitHub Actions and stay out of the
HACS download.

<details>
<summary>Run the tests, preview the card and save screenshots</summary>

Run the Python tests from the repository root on Linux or WSL with Python 3.14.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements-test.txt
ruff check .
ruff format --check .
pytest -q --timeout=30
```

To check the minimum supported Home Assistant version, use Python 3.12
and `requirements-test-min.txt` in a separate virtual environment.

For the browser tests and [local preview](http://127.0.0.1:8765), use Node 22 and pnpm 10.

```sh
pnpm install --frozen-lockfile
pnpm exec playwright install chromium
pnpm test
pnpm preview
```

Run `pnpm run screenshots` to save the card and editor previews in `dist/screenshots/`.

</details>

<details>
<summary>What runs on GitHub?</summary>

- The [test workflow](.github/workflows/test.yaml) runs on pushes and pull
  requests. Both Python jobs (3.12 and 3.14) run Ruff and pytest and build
  the integration ZIP. A separate job tests the card in Chromium with Playwright.
- [HACS validation](.github/workflows/validate.yaml) and
  [hassfest](.github/workflows/hassfest.yml) run on pushes, pull requests
  and once a day. You can also run these checks and the tests from the
  [Actions tab](https://github.com/Chuffnugget/volcano_integration/actions).
- [Dependabot](.github/dependabot.yml) checks for GitHub Actions updates weekly.

</details>

<details>
<summary>Releases, HACS packaging and download counts</summary>

1. Set `version` in [manifest.json](custom_components/volcano_integration/manifest.json)
   without the `v`, for example `4.0.4`.
2. Tag the tested commit with the matching version, for example `v4.0.4`,
   and publish a GitHub release for that tag.
3. Check [Package release](https://github.com/Chuffnugget/volcano_integration/actions/workflows/release.yaml)
   and confirm that `volcano_integration.zip` appears under **Assets** on the release.

Publishing the release triggers the [workflow](.github/workflows/release.yaml).
Pushing a tag alone runs the usual push checks. The build job checks out
the tag, runs Ruff, pytest and the browser tests, then checks the version
before packaging. Only the separate upload job has write access.

To build the same ZIP locally, use the tag that matches your checkout.

```sh
python scripts/package_release.py --tag v4.0.4
```

The file is `dist/volcano_integration.zip`. [This repository’s HACS settings](hacs.json)
tell HACS to download the ZIP attached to the release.
The [release downloads badge](https://shields.io/badges/git-hub-downloads-all-assets-all-releases)
adds up downloads of attached files across all releases. Updates and manual
downloads count too, so one installation can contribute several downloads.

</details>

Thanks to [bpinson999](https://github.com/bpinson999) for reporting the log spam when
the Volcano is unplugged and testing a fix in [PR #6](https://github.com/Chuffnugget/volcano_integration/pull/6).

<a href="https://coff.ee/chuffnugget" target="_blank">
  <img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me A Coffee" height="40" />
</a>
