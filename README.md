# Comcon for ComfyUI

**Your GPU, from anywhere.** Queue batches, schedule runs and collect results from your own ComfyUI, in a browser or on your phone.

[![License: GPL v3+](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Windows | Linux | macOS](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey)
[![Website](https://img.shields.io/badge/web-comcon.run-1e6ff5)](https://comcon.run)

[**Create an account**](https://comcon.run) · [Install](#install) · [Docs](https://comcon.run/docs) · [Pricing](https://comcon.run/pricing) · [What it does on your machine](#what-this-node-does-on-your-machine)

![The Comcon workspace: projects, batch rows, job queue and gallery](assets/hero.webp)

## What is Comcon?
[Comcon](https://comcon.run) is a web dashboard for ComfyUI. This repository is **comcon-node**, the custom node that connects the ComfyUI on your computer to your Comcon account. Your jobs run on your own GPU, with your own models.

### Batches instead of one prompt at a time
Load a workflow, pick the fields you want to change, add a row per variation and run them all. Seed rows from a `.txt` file, or send the same project to more than one of your computers.

![Batch table with one prompt per row](assets/batch.webp)

### Schedule it
Run a workspace tonight, or every day at a set time. The computers it uses need to be on.

<img src="assets/schedule.webp" alt="Schedule dialog with time and repeat" width="440">

### Ask Comi
Comi is the built-in assistant. Describe what you want; Comi proposes a plan using your workflows, computers and installed models, and you approve it before it runs. Comi is a cloud model: see [Privacy](#privacy).

### Keep an eye on your machines
Live progress, a gallery per project, quick workflow edits, and Stop / Restart for ComfyUI with automatic restart after a crash.

<img src="assets/workers.webp" alt="Two connected computers with GPU and version" width="420">

![Quick workflow editing in the browser](assets/editor.webp)

Some features need a paid plan; see [pricing](https://comcon.run/pricing).

## Install
You need: a recent ComfyUI (tested on 0.18 and 0.20), Python 3.10 or newer, Windows, Linux or macOS, and a [Comcon account](https://comcon.run).

**With git:**
```bash
cd ComfyUI/custom_nodes
git clone https://github.com/comcon-app/comcon-node.git
```
Then install the dependencies into the Python that runs ComfyUI: on Windows portable double-click `scripts\install.bat`; in a venv or conda environment run `bash scripts/install.sh` (or `python -m pip install -r requirements.txt`). Restart ComfyUI.

### First job in three steps
1. In ComfyUI, click the **Comcon** icon in the sidebar and sign in.
2. Open [comcon.run](https://comcon.run): your computer appears as a worker.
3. Load a workflow into a project and press **Run**.

## Privacy
- **Images made on your computer** travel over an encrypted connection to our servers, which hold them in memory only to pass them to your browser. We do not store them or thumbnails of them. Your browser keeps its own cached copy on your device.
- **Prompts, workflows and job settings are stored** in your account, so jobs can be queued, scheduled, retried and shown.
- **Prompts are safety-checked** by OpenAI's moderation service before they run.
- **Comi** conversations are stored, and are processed by a cloud model through OpenRouter on zero-data-retention endpoints. Files you attach to Comi are stored for up to 90 days.
- **Usage analytics are off** until you opt in.

Full details: [Privacy Policy](https://comcon.run/privacy).

## FAQ
**Do my models leave my computer?** No. ComfyUI runs the job locally. Comcon receives the names of your node types and model files, not the files.

**Do I need to open a port or set up a VPN?** No. The node makes an outgoing encrypted connection to comcon.run.

**Can I keep using ComfyUI normally?** Yes. Comcon jobs wait in ComfyUI's queue like any other.

**Will it install custom nodes or Python packages by itself?** No.

**Can I use it without a GPU?** Cloud slots run on providers such as fal.ai with your own API key; this node is for running on your own hardware.

**Can I host the dashboard myself?** Not with this node: it connects to the Comcon service at comcon.run.

**How do I remove it?** See [Turn things off, uninstall](#turn-things-off-uninstall).

## What this node does on your machine
Everything below is what the code does. If you find a difference, please report it (see Security).

**Connections it opens**
- One WebSocket to the Comcon server (`https://comcon.run`), encrypted, signed in with your worker token. It stays open while ComfyUI runs and reconnects after 2, 4, 8, 16, then every 30 seconds; after about a minute it retries quietly every 60 seconds. It refuses a server address that is not `https`, except `localhost` for development.
- HTTPS calls to the same server to fetch jobs and report results.
- Model downloads, only from huggingface.co, only for files listed in `power_tools/allowlist.json` in this release, each checked by size and SHA-256.
- After a reboot, before it starts ComfyUI again, a plain network check (it opens a connection and sends nothing) to the Comcon server and to `wdcp.microsoft.com` (Windows Smart App Control), for up to 90 seconds. `COMCON_BOOT_NET_WAIT_S=0` turns it off.
- If you use a local language model with Comi, requests to the model server you choose in Comi settings (only its model API paths, no redirects). An API key you set in `LOCAL_LLM_API_KEY` is sent only to the `LOCAL_LLM_BASE_URL` in the same file (default `http://127.0.0.1:1234`): if your model server is elsewhere, set `LOCAL_LLM_BASE_URL` to it too.

**What it sends to Comcon**
- To identify your machine: OS, GPU, CPU, RAM, ComfyUI and Python versions, free disk space, and a hashed hardware ID.
- So the dashboard can build jobs: the names of your installed node types and model files (with their folder, never your full paths), sent when it connects and about every 12 minutes.
- While the Comcon tab is open in ComfyUI: that tab's workflow and a picture of its canvas, so the dashboard can show and edit it. Other tabs are never sent.
- Job results: images and videos from your machine reach the dashboard through the Comcon server. We pass them through; we do not store full-size copies.
- A small status message (node version, connected) while it is connected.
- Usage analytics, off until you opt in from your account (Settings > Privacy). They include job counts, the node types used, your custom-node and model file names and sizes, error types and VRAM. To turn them off on this machine whatever the account says, set `"telemetry_enabled": false` in `comcon_config.json`.

**What the Comcon service can do on your machine**
- Queue workflows in your ComfyUI and read, upload and delete files through ComfyUI's API, including the routes your installed custom nodes add, using the connection above. Your ComfyUI user files (saved workflows, settings) are reachable this way. ComfyUI-Manager and its own folders are not.
- Stop or restart ComfyUI when you press Stop or Restart in the dashboard. Deleted images go to your trash, and only from ComfyUI's output folder.
- It never installs custom nodes or Python packages.

**Processes and files on your machine**
- A small helper process (the supervisor) starts with ComfyUI. It restarts ComfyUI after a crash, carries out Stop and Restart, and keeps running after ComfyUI exits so the dashboard can start it again. It listens only on `127.0.0.1:17188` and acts only on messages carrying a key that changes at every boot. `COMCON_NO_SUPERVISOR=1` turns it off; `"auto_restart_on_crash": false` (or the dashboard switch) stops the crash restarts.
- If you start a second ComfyUI on the same port, the new one takes over and the older Comcon-started one is stopped (one ComfyUI per port).
- A login entry that starts ComfyUI again after a reboot, only if ComfyUI was running when the PC went down: `ComconBootRecover` under the registry Run key (Windows), a systemd user unit `comcon-boot-recover.service` or an autostart file `comcon-boot-recover.desktop` (Linux), `run.comcon.boot-recover.plist` in LaunchAgents (macOS). Turn it off in Dashboard > Settings > Workers ("Start ComfyUI again after a reboot").
- After a reboot it waits up to 3 minutes for a missing drive that held your custom nodes or models, so ComfyUI does not start with them missing. `COMCON_BOOT_DRIVE_WAIT_S=0` turns it off.
- When ComfyUI is started without a terminal, a read-only window shows its output.
- So the dashboard can show your ComfyUI inside it, the node allows the dashboard's address in ComfyUI's page-framing rule and lets the dashboard load Comcon's local pages.
- In the Comcon data folder: a copy of ComfyUI's environment variables without secret-looking names (`comcon_supervisor.json`, readable only by you), used to start ComfyUI again, and the small script the login entry runs (`comcon_boot_hook.py`).
- Files: the Comcon data folder (settings, sign-in, a local job database, logs up to 3 MB, state files). The images Comcon jobs save get a `comcon` text entry with the job details and workflow, like ComfyUI's own workflow entry.

## Connect your account
Click the Comcon icon in the ComfyUI sidebar and sign in. The node stores a worker token for this machine in `comcon_config.json` in the Comcon data folder (below), readable only by your user. Signing out in the panel, or removing the worker in the dashboard, disconnects it.

Comcon data folder:
| OS | Folder |
|---|---|
| Windows | `%APPDATA%\Comcon` |
| macOS | `~/Library/Application Support/Comcon` |
| Linux | `~/.config/Comcon` |

## Turn things off, uninstall
- Disconnect: sign out in the Comcon panel.
- Remove the login entry: the dashboard switch above, or `python uninstall.py` in the node folder.
- Uninstall: with ComfyUI closed, run the uninstaller from the `comcon-node` folder: Windows portable `..\..\..\python_embeded\python.exe uninstall.py` (or double-click `scripts\uninstall.bat`); other installs `python uninstall.py` with the Python that runs ComfyUI. It removes the login entry, stops the Comcon helper, signs this machine out of Comcon and removes it from your workers. Add `--remove-data` to also move the Comcon data folder to the trash. Then delete the `comcon-node` folder.

## Troubleshooting
- **The worker does not show in the dashboard:** look for `[Comcon]` lines in the ComfyUI log, check you are signed in in the panel, and that this machine can reach `comcon.run` on port 443.
- **Jobs wait:** ComfyUI runs Comcon jobs after the job it is running now. Check the ComfyUI log for errors from the job itself.
- **Windows: "An Application Control policy has blocked this file" (WinError 4551):** Windows Smart App Control blocked a file ComfyUI or a custom node needs. The dashboard names the file. Right after a reboot a retry often works; if it keeps happening, Smart App Control does not trust that file, and the only fix is to turn Smart App Control off (Windows Security > App & browser control). Since the April 2026 Windows update you can turn it back on later.

## Security
See [SECURITY.md](SECURITY.md) to report a vulnerability.

## License
GPL-3.0-or-later, see [LICENSE](LICENSE). Using the Comcon service is covered by the Comcon [terms](https://comcon.run/terms) and [privacy policy](https://comcon.run/privacy).

## Contributing
Issues are welcome here: bug reports with your OS, ComfyUI version and the `[Comcon]` log lines help most. This repository is a generated copy of the source we maintain, so accepted changes are applied there and appear in the next release.
