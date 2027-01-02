# MARO Community for Home Assistant

![The MARO Community card showing the status with the preheating progress, heating, cup tray and the roaster, coffee and brew profile selects](assets/card-final.png)

> [!WARNING]
> **Unofficial community project, use at your own risk.**
>
> This integration is **not affiliated with, endorsed, supported or maintained by MARO**.
> Please do not contact MARO's support about it; open an [issue here](https://github.com/Zaunei/hass_integration_maro_community/issues) instead.
>
> It remotely controls the heating of the machine and changes its brew profile.
> It is provided "as is", without warranty of any kind.
> The authors are not liable for any damage to your machine, your home or anything else.
>
> "MARO" and "Model 1" are trademarks of their respective owners and are used only to describe what this integration works with.

Community Home Assistant integration for **MARO** espresso machines (**Model 1**).
It uses the machine's local REST API, with no cloud involved, and verifies the trusted TLS certificate on every connection.
The machine pushes changes to Home Assistant through server-sent events (SSE).

It requires machine firmware **2.2.1 or newer**, and **2.2.2 or newer** for the cup tray and the preheating progress.
Older firmware versions are not supported.

The integration uses the domain `maro_community`, so it can run alongside a possible official integration.
You can add several machines; each one becomes its own device.

## Features

| Entity | Type | What it does |
| --- | --- | --- |
| Status | Sensor | What the machine is doing: sleeping, idle, preheating, preheated, brewing, steaming, water tank empty, …, or offline. |
| Preheating progress | Sensor | How far the machine has heated up, in percent. Unknown while it is not heating up. Needs firmware 2.2.2. |
| Heating | Switch | On wakes the machine and preheats it for the selected profile, off sends it to sleep. Off while the machine is offline. |
| Cup tray | Number | The temperature the cup tray is heated to, up to 55 °C. 30 °C, the lowest, switches it off. Needs firmware 2.2.2. |
| Roaster | Select | Narrows the coffees below to the ones of this roaster. |
| Coffee | Select | Narrows the profiles below to the ones of this coffee. |
| Brew profile | Select | The profile the next shot brews with. Attributes show its coffee, roaster and mode. |

The three selects work together: **Roaster** lists all roasters, **Coffee** only the coffees of the selected roaster, and **Brew profile** only the profiles of the selected coffee.
Only picking a brew profile talks to the machine.
Picking a roaster selects its first coffee, and the brew profile stays empty until you pick one.
They follow the active profile whenever it changes, whether from Home Assistant or on the machine's touchscreen.

The machine only reports the cup tray's temperature while it can heat the tray, so **Cup tray** is unknown e.g. while it sleeps, brews or steams.
You can set it while the machine sleeps; it applies once the machine is awake.

The machine refuses heating, cup tray and profile changes while it is busy, e.g. while brewing or steaming.
Home Assistant then shows *"The machine is busy"*.
Try again once the machine is done.

## Installation

You can install the integration with the Marketplace (formerly HACS), which also tells you about updates, or manually.

### Option A: Marketplace (formerly HACS)

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Zaunei&repository=hass_integration_maro_community&category=integration)

1. Click the button above.
   Or open the Marketplace, choose *⋮ → Custom repositories*, and add `https://github.com/Zaunei/hass_integration_maro_community` with the type *Integration*.
2. Download **MARO Community**.
3. Restart Home Assistant: *Settings → System → ⏻ → Restart Home Assistant*.

### Option B: Manually, without the Marketplace

The integration is a single folder, `custom_components/maro_community`.
It must end up in the `custom_components` folder inside your Home Assistant configuration folder: the folder that contains `configuration.yaml`.
Where that is depends on how you run Home Assistant:

| Installation | Configuration folder |
| --- | --- |
| Home Assistant OS / Supervised | `/config` (shown as `/homeassistant` in some add-ons) |
| Home Assistant Container (Docker) | The host folder you mounted to `/config` |
| Home Assistant Core (Python venv) | Usually `~/.homeassistant` |

When you are done, it must look like this:

```text
config/
├── configuration.yaml
└── custom_components/
    └── maro_community/
        ├── __init__.py
        ├── manifest.json
        ├── brand/
        ├── translations/
        └── …
```

#### Downloading on Home Assistant itself (SSH, the *Terminal & SSH* add-on, or on the Docker host)

```bash
cd /config    # your configuration folder, see the table above
curl -fsSL https://github.com/Zaunei/hass_integration_maro_community/archive/refs/heads/main.tar.gz \
  | tar -xz -C /tmp
mkdir -p custom_components
rm -rf custom_components/maro_community
cp -r /tmp/hass_integration_maro_community-main/custom_components/maro_community custom_components/
rm -rf /tmp/hass_integration_maro_community-main
```

This installs the latest code from `main`, which may be newer than the latest release.
To install a specific release instead, replace `refs/heads/main` with `refs/tags/<version>`, e.g. `refs/tags/v0.1.0`.
The extracted folder is then called `hass_integration_maro_community-<version without the v>`, e.g. `hass_integration_maro_community-0.1.0`.

#### From your computer with `scp`

Use this method to copy the integration from your computer to Home Assistant over SSH.

**1. Get the code onto your computer**, with Git or by downloading and unpacking the ZIP from GitHub, and open a terminal in it:

```bash
git clone https://github.com/Zaunei/hass_integration_maro_community.git
cd hass_integration_maro_community
```

**2. Make sure you can log in to Home Assistant with SSH.**

- **Home Assistant OS / Supervised:** install the *Terminal & SSH* add-on, or the community add-on *Advanced SSH & Web Terminal*.
  - In its configuration, add your public key under `authorized_keys`, or set a password.
  - For *Terminal & SSH*, also enter a port under *Network*, e.g. `22`.
  - Start the add-on. The user is `root`.
- **Container / Core:** log in to the machine running Home Assistant as usual.
  In the commands below, replace `root@homeassistant.local` with your user and host, and `/config` with your configuration folder.

**3. Copy the integration.** Replace `homeassistant.local` with the address of your Home Assistant and `22` with the SSH port:

```bash
ssh -p 22 root@homeassistant.local "mkdir -p /config/custom_components && rm -rf /config/custom_components/maro_community"
scp -O -P 22 -r custom_components/maro_community root@homeassistant.local:/config/custom_components/
```

- The first command creates `custom_components` if needed.
  It also removes an older copy, so no outdated files are left behind when you update.
- Note the case of the port option: `ssh` uses `-p`, `scp` uses `-P`.
- `-O` makes `scp` use the classic SCP protocol.
  That is needed for *Advanced SSH & Web Terminal*, which has SFTP turned off by default.
  Without `-O`, recent `scp` versions fail with `subsystem request failed`.
  If your `scp` is older and reports `unknown option -- O`, leave `-O` out; it uses the classic protocol anyway.

#### Without a terminal (Samba share, *File editor* or *Studio Code Server* add-on)

1. On this repository's GitHub page, click *Code → Download ZIP*, or download a release, and unpack it on your computer.
2. In your Home Assistant configuration folder, create a folder `custom_components` if it does not exist yet.
3. Copy the folder `custom_components/maro_community` from the unpacked download into it.
   Copy the folder as a whole, not only its contents, and keep its name `maro_community`.

#### Then restart

Restart Home Assistant: *Settings → System → ⏻ → Restart Home Assistant*.
Reloading YAML is not enough.
If **MARO Community** does not show up under *Add integration* afterwards, reload the page without the cache (Ctrl+Shift+R or Cmd+Shift+R).

#### Updating and removing a manual installation

- **Update:** Home Assistant does not tell you about new versions of a manual installation.
  Watch this repository's releases on GitHub.
  To update, replace the `maro_community` folder the same way and restart.
  Your configuration is kept.
- **Remove:** first delete the integration under *Settings → Devices & services*, then delete the `custom_components/maro_community` folder and restart.

## Setup

1. On the machine, open *SYSTEM DATA → SYSTEM INFO → API Token* and note the token.
2. In Home Assistant, go to *Settings → Devices & services → Add integration → MARO Community*.
3. Enter the machine's IP address or host name, e.g. `192.168.1.50` or `maro.local` (mDNS/Avahi names work if Home Assistant can resolve them).
   You find it in *SYSTEM DATA → SYSTEM INFO → API Token*, together with the token.
   Enter only the address, without `http://`, `https://`, a port or a path.
4. Home Assistant checks the machine's certificate.
   If the MARO Root CA signed the certificate, Home Assistant asks for the token right away.
   Otherwise it shows the certificate (subject, issuer, validity and SHA-256 fingerprint).
5. To trust the certificate, enter the API token and submit.
   Cancel if you do not want to trust it.

To add another machine, repeat these steps with its address.
The entities of the second machine get a `_2` suffix, e.g. `sensor.maro_model_1_status_2`.
Rename the device to get nicer entity IDs.

## Dashboard Card

The device page sorts the entities alphabetically, so it lists *Brew profile* and *Coffee* before *Roaster*.
The integration ships a card that shows them in the order you browse them: status, heating and cup tray, then roaster, coffee and brew profile.
While the machine heats up, the status also shows the progress, e.g. *Preheating · 64%*.
A cup tray that is switched off shows *Off* instead of 30 °C, and *–* while the machine does not report its temperature.

1. Restart Home Assistant after installing or updating, and reload the page without the cache (Ctrl+Shift+R or Cmd+Shift+R).
2. Open *Edit dashboard → Add card*, switch to *By card* and choose **MARO Community**.

   ![Choosing the MARO Community card in the Add to dashboard dialog](assets/card-picker.png)

3. Choose your machine under *Device*, optionally set a title, and save.

   ![The MARO Community card configuration with its preview](assets/card-configuration.png)

The card is loaded automatically, so there is no dashboard resource to add.
In YAML it looks like this:

```yaml
type: custom:maro-community-card
device_id: <the device ID>
title: Maro Model 1 # optional, defaults to the device name
```

## Updates

The integration uses the machine's event stream (SSE) for status, heating and brew profile updates. No configuration is needed.
Changes show up immediately, including ones made on the machine's touchscreen, e.g. picking or editing a profile.
For heating, cup tray and profile changes made in Home Assistant, the machine also returns the new state directly.
The machine sends new and changed brew profiles on its own (SSE), and Home Assistant shows them right away.

**When the connection is lost**, Home Assistant reconnects on its own, with growing pauses of up to a minute.
After reconnecting, the machine sends its current state, so no change is missed.
Meanwhile the entities keep their last state.
If the connection is not back after 2 minutes, Home Assistant asks the machine for its status, and again every 10 seconds until it is.
What the machine answers decides:

- **The machine answers properly**: the entities stay available and the status is kept up to date.
- **The machine does not answer at all**, e.g. because it is switched off at the power switch: the status becomes **Offline**.
  That is a normal state, not an error, so the entities stay available.
  As soon as the machine is back, the status follows it.
- **The machine answers, but with an error**: the entities become unavailable, until the connection works again.

An offline machine that starts to answer with errors, or the other way round, changes over after another 2 minutes.

Two cases do not wait for 2 minutes:

- **The machine rejects the token or presents another certificate**: the entities become unavailable, and Home Assistant asks you to re-authenticate.
  Until you did, it does not ask the machine for its status.
- **The machine refuses the event stream**: the entities become unavailable, a repair issue shows up under *Settings → Repairs*, and Home Assistant retries the stream every minute.
  Both go away as soon as the machine accepts the stream again.
  Meanwhile, a machine that gets switched off stays unavailable rather than becoming **Offline**.
  A machine that only asks to wait (*408 Request Timeout* or *429 Too Many Requests*) counts as a lost connection instead.

### Refreshing on demand

`homeassistant.update_entity` asks the machine directly, e.g. to check that it still answers.
If that fails, the entities keep their last state. Home Assistant asks again after 2 minutes, and what the machine answers then decides, as above.
The brew profiles are refreshed separately: they keep their last state for 3 failed refreshes in a row, then become unavailable.
While the machine refuses the event stream, refreshing does not bring the entities back.

### Machine switched off when Home Assistant starts

The status is **Offline** right away. Home Assistant checks for recovery every 10 seconds until the machine responds.
The brew profile, the cup tray and the preheating progress are unavailable until the machine answers for the first time.

## Changing the address or the token

- **New IP address or host name:** *Settings → Devices & services → MARO Community → ⋮ → Reconfigure*.
  Leave the token empty to keep it. This only works for the same machine; add a replacement as a new one.
- **New token or certificate:** Home Assistant asks you to re-authenticate automatically.

## Supported devices

- MARO Model 1

Home Assistant talks to the machine over the local network only; no cloud account is needed.

## Use cases and examples

Brew a different coffee in the morning than in the afternoon.
The selects narrow each other, so pick the roaster, then the coffee, then the brew profile.
Use the roaster, coffee and profile names as your machine lists them; the ones below are examples.

```yaml
automation:
  - alias: Espresso machine, morning brew
    triggers:
      - trigger: time
        at: "08:55:00"
    actions:
      - action: switch.turn_on
        target:
          entity_id: switch.maro_model_1_heating
      - action: select.select_option
        target:
          entity_id: select.maro_model_1_roaster
        data:
          option: MARO
      - action: select.select_option
        target:
          entity_id: select.maro_model_1_coffee
        data:
          option: MIXMIX
      - action: select.select_option
        target:
          entity_id: select.maro_model_1_brew_profile
        data:
          option: KARACHO
  - alias: Espresso machine, afternoon brew
    triggers:
      - trigger: time
        at: "15:25:00"
    actions:
      - action: switch.turn_on
        target:
          entity_id: switch.maro_model_1_heating
      - action: select.select_option
        target:
          entity_id: select.maro_model_1_roaster
        data:
          option: MARO
      - action: select.select_option
        target:
          entity_id: select.maro_model_1_coffee
        data:
          option: MIXMIX
      - action: select.select_option
        target:
          entity_id: select.maro_model_1_brew_profile
        data:
          option: G'SCHMEIDIG
```

The *Heating* switch wakes the machine and preheats it for the selected profile, so the afternoon automation preheats it again after it went to sleep.
Since the machine heats up so quickly, you probably won’t need it, but it’s possible.

Get notified when the machine is ready:

```yaml
automation:
  - alias: Espresso machine is ready
    triggers:
      - trigger: state
        entity_id: sensor.maro_model_1_status
        to: preheated
    actions:
      - action: notify.notify
        data:
          message: The espresso machine is ready.
```

The integration provides no actions, conditions or triggers of its own.
Use the entities above with the standard ones, e.g. `switch.turn_on` and `select.select_option`.

## Known limitations

- Profiles cannot be created or edited from Home Assistant, only selected.
- A machine that is switched off at the power switch shows as **Offline** after about 2 minutes.

## Troubleshooting

- **Cannot connect:** make sure the machine is switched on and reachable from Home Assistant, and enter only the address, without `http://` or a port.
- **The machine rejected the API token:** copy it again from *SYSTEM DATA → SYSTEM INFO → API Token*.
- **The certificate changed:** this happens after a firmware update. Home Assistant asks you to re-authenticate; only confirm if you expect it, and compare the fingerprint as described in [Debug](#debug).
- **Cup tray and preheating progress are missing:** they need machine firmware 2.2.2 or newer, and show up on their own after the update.
- **Entities are unavailable:** see [Updates](#updates) for when that happens.
- **The machine refuses the event stream:** a repair issue says so. Check that the machine runs firmware 2.2.1 or newer; Home Assistant retries every minute, see [Updates](#updates).
- **Debug logs:** add `custom_components.maro_community: debug` and `maro_api: debug` under `logger:` in `configuration.yaml`, or enable debug logging on the integration page, which covers both. You can download diagnostics from the device page.

## Removing the integration

1. Go to *Settings → Devices & services → MARO Community*.
2. Open the ⋮ menu of the machine and choose *Delete*.
3. Optionally delete the `custom_components/maro_community` folder (or remove it in HACS) and restart Home Assistant.

## Debug

### Checking the machine's certificate manually

Home Assistant fetches the certificate itself, so you normally don't need this.
If you want to verify the fingerprint shown during setup independently, run this on a computer in the same network and compare the output:

```bash
openssl s_client -connect <ip>:443 -servername maro-api </dev/null 2>/dev/null \
  | openssl x509 -noout -fingerprint -sha256
```

## Development

```bash
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt ruff
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest
```

Or with [mise](https://mise.jdx.dev): `mise run setup`, `mise run lint` and `mise run test`.

A [prek](https://prek.j178.dev) (or [pre-commit](https://pre-commit.com)) config runs file checks, ruff and pytest before each commit.
Enable it with `prek install` (or `pre-commit install`), and run all hooks manually with `prek run --all-files`.
The pytest hook uses `.venv`, so create it first.

The CI also runs the tests against the oldest supported Home Assistant, from `hacs.json`, with Python 3.13 and `requirements_test_min.txt`.
Locally this is optional, e.g. before a release: `mise run setup-min` and `mise run test-min`.
Renovate keeps `requirements_test.txt`, the GitHub Actions and the mise tools up to date; `requirements_test_min.txt` and the Python versions stay pinned on purpose.

The communication with the machine lives in the [`maro-api`](https://github.com/MARO-COFFEE/maro-python-api) library: client, models, errors, certificate fetching and the event stream.
The integration only adds Home Assistant's parts on top.

The tests run against a fake machine served over real TLS, including its event stream.
It has a certificate for `maro-api`, signed by a CA it doesn't send, just like the real machine.
This way they cover the certificate pinning end to end.

### Releasing

Run `mise run release` on `main`.
It asks for the new version, sets it in `custom_components/maro_community/manifest.json`, commits, tags `v<version>` and pushes.

The *Release* workflow then makes sure that Validate and Tests passed, checks that the tag matches the manifest version and creates the GitHub release with generated notes.
The Marketplace (HACS) offers the latest release to users.

Validate and Tests run on pull requests.
On `main` and for releases, the *Checks* workflow only repeats them if they haven't passed on the same content yet, ignoring the version in the manifest.
To run them anyway, start *Validate* or *Tests* by hand on the *Actions* tab.

To try a version first, answer `y` to the pre-release question.
It publishes `vX.Y.Z-beta.N` as a GitHub pre-release, which HACS only offers to users who enable *Include pre-releases* for the repository.
A later stable `vX.Y.Z` release replaces it.

## AI notice

AI tools/ LLMs are used in the development process.
