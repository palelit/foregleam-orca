# Foregleam 微明 · Quota Bridge for Orca

[简体中文](README.zh-CN.md)

Starts and watches the Foregleam quota bridge in Orca. The bridge reads the quota and token usage of Claude Code, Codex, Gemini (Antigravity CLI) and other AI coding tools on this computer, encrypts a summary, and sends it to the Foregleam app on your iPhone.

> The Foregleam app is not on the App Store yet. Until it is, the plugin runs but there is nothing to pair it with.

## Requirements

- Orca 1.4.248 or newer
- Python 3.9 or newer with two packages: `python -m pip install cryptography qrcode`

The plugin tries `py -3`, `python` and `python3` in turn. You can also set a Python path in the plugin settings.

## What it does

- **Keeps the bridge running.** It starts the bridge with Orca and restarts it if it stops. After you click **Stop** in the panel, it stays stopped until you click **Start**.
- **Status bar:** shows the last sync. Click it to sync now.
- **Panel:** sync status, data sources, cloud drive setup and the pairing QR code, which is drawn on this computer.

By default the bridge keeps running after Orca quits; you can change that in the settings. The plugin doesn't add itself to system startup.

## Where your data goes

- **Only to you:** your own WebDAV drive (Koofr, Jianguoyun or any other), or your phone on the same Wi-Fi. There is no Foregleam server.
- **Encrypted** with AES-256-GCM before upload.
- **What is sent:** quota percentages, reset times, plan names, token counts and estimated cost by day (today also by hour), model names, and the short names you give your accounts. Prompts, conversations, file paths, account IDs and email addresses are never sent. `bridge/PROTOCOL.md` lists every field.
- **No analytics or telemetry.**
- **Your drive's account and app password** are stored only in `~/.weiming-bridge.json` on this computer.
- **Gemini plan name:** when your quota data has no plan name, the bridge runs your own installed `agy` in the background once a day to read it. No prompt is sent and no quota is used; `agy` contacts Google as it normally does. To turn this off, add `"disabledPlugins": ["agy-plan"]` to `~/.weiming-bridge.json`.

## Permissions

The plugin asks for full access because it runs the Python bridge as you. Its Orca permissions are `settings:own` (its own settings) and `storage:own` (to remember that you clicked Stop).

## Language

The panel and status bar are in English and Simplified Chinese. They follow your system language unless you pick one in the panel.

## Source

This plugin is generated from [foregleam-bridge](https://github.com/palelit/foregleam-bridge). Please send issues and changes there. `bridge/` is the bundled quota bridge.

## License

[Apache-2.0](LICENSE). Third-party notices are in `bridge/weiming_bridge/NOTICE`.
