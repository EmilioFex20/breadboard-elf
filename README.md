# Breadboard Elf

Take a photo of your breadboard. An OpenClaw agent works out the wiring, explains each wire, and draws it on your own photo. The agent's commands run inside an NVIDIA OpenShell sandbox, and a separate gate outside it, used by a person, decides whether the plan is approved.

## Who does what

| Part | Job |
|---|---|
| `bench.py map` (OpenCV, no model) | Finds the holes with black-hat morphology and numbers them |
| OpenClaw agent | Reads the pin sheets, chooses pins, explains every wire, guides the build |
| `bench.py check` (rules, no model) | Rejects shorts, reserved pins, unsafe resistors and more than 3.6 V (nominal) on an ESP32 pin |
| `bench.py gate` (outside the sandbox) | Runs its own copy of the check, asks a person to type what the real board shows, then draws the approved plan with a code |
| OpenShell | Lets the agent's commands read Espressif's board docs and reach nothing else. The model itself is called from outside the sandbox |

## Setup

Needs OpenClaw with the `@openclaw/openshell-sandbox` plugin and a running OpenShell gateway. Built with OpenClaw 2026.12.18 and OpenShell 0.1.12 on Ubuntu 24.04 (WSL 2, Docker Desktop).

```bash
docker build -t breadboard-elf:local .
sudo apt install -y python3-opencv

cp -r bench skills ~/.openclaw/workspace/
mkdir -p ~/.config/openshell && cp policy/breadboard-policy.yaml ~/.config/openshell/
openshell policy lint ~/.config/openshell/breadboard-policy.yaml

openclaw config set plugins.entries.openshell.config.from breadboard-elf:local
openclaw config set plugins.entries.openshell.config.policy "$HOME/.config/openshell/breadboard-policy.yaml"
openclaw gateway stop && openclaw sandbox recreate --all && openclaw gateway start
```

If OpenShell is not connected to OpenClaw yet, do this first:

```bash
openclaw plugins install @openclaw/openshell-sandbox
openclaw config set agents.defaults.sandbox.mode all
openclaw config set agents.defaults.sandbox.backend openshell
openclaw config set agents.defaults.sandbox.scope session
openclaw config set agents.defaults.sandbox.workspaceAccess rw
openclaw config set plugins.entries.openshell.enabled true
openclaw config set plugins.entries.openshell.config.mode mirror
openclaw config set tools.elevated.enabled false
openclaw config set tools.exec.security full
openclaw config set tools.exec.ask off
```

`tools.exec.security full` with `ask off` lets the agent run any command without asking. Use it only while sandbox mode is `all`.

Two things we ran into:

- The OpenShell installer may pick a release without a Debian package. Set `OPENSHELL_VERSION=v0.1.12` for `install.sh`.
- On WSL 2 with Docker Desktop, sandboxes time out until `~/.config/openshell/gateway.toml` contains:

```toml
[openshell]
version = 2

[openshell.drivers.docker]
supervisor_network_mode = "bridge"
```

## Tested

- Built with a NodeMCU ESP-32S V1.1 and an HC-SR04. The sensor reads my hand from 32 cm down to 4.6 cm.
- `docs/plan.json` and `docs/approved.png` are the real plan and the approved drawing, code `a11e492d`.
- In `docs/build-first-wrong-resistor.jpg` a 4.7k resistor sits where the first 10k belongs. The agent caught it before power, and also raised false alarms on some correct wires. After the map fix, the same photos gave both swapped resistors and no false alarms.
- `docs/build-final.jpg` has the two lower resistors in the opposite order from the plan. They are in series, so the voltage is the same.
- The hole map locks onto 10 of my 11 real photos and refuses the other one. One of the 10 had to be rotated first, so row 1 is at the top.

## Use

1. Put a photo in `~/.openclaw/workspace/bench/photos/`, taken from straight above without flash, with row 1 at the top and the whole board in view.
2. Ask the agent: "Use breadboard-elf to plan the wiring for photos/parts.jpg."
3. Approve the plan from your own terminal, in this repo's `bench` folder:

```bash
W=~/.openclaw/workspace/bench
python3 bench.py gate --photo $W/photos/parts.jpg --plan $W/plan.json --out ~/breadboard-elf-approved
```

The gate asks for rows and printed labels and stops on any mismatch. Only the picture in `~/breadboard-elf-approved` counts: the agent can write any file in its own workspace, including a fake approval. When you check wires, the plan code must match the approved one.

For a photo the map cannot read, pass the pixels of holes A1, J1, A63 and J63 with `--corners`.

Tests: `cd bench && python3 test_bench.py`

## Related work

This is not the first tool in this space. CircuitPlan turns a schematic into a 3D breadboard guide, GuideLine shows an AR overlay on a breadboard, and CircuLens turns a breadboard photo into a diagram. Breadboard Elf starts from the parts you already placed, draws on your own photo, compares photos after each wire, and keeps approval outside the agent's sandbox. No code from those projects is used.

## Limits

- Only the agent's commands are sandboxed. The OpenClaw gateway and the model call run outside. File rules use Landlock in `best_effort` mode.
- Supports one 63-row breadboard style, the 38-pin ESP32-DevKitC V4 layout and the classic 5 V HC-SR04.
- The map does not detect an upside-down photo. Keep row 1 at the top.
- The board is found by its cream color. A white breadboard is untested and may not work.
- Voltages are calculated from nominal values, not measured. With 5% resistors and a high USB voltage, the divider can reach about 3.6 V. Use 1% resistors or a larger ratio for anything permanent.
- A person must confirm where the parts are. Raised parts look shifted in photos.
- Boards from other makers can have a different pin order. Compare the printed labels before power.
- The model provider receives the photos the agent looks at.
