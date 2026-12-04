# BI-Assistant

Build and update Power BI dashboards by describing them in plain language.

BI-Assistant (the app is called **PBI Assistant**) is a Windows desktop app. It runs AI agents ([Claude Code](https://claude.com/claude-code)) on a
**Power BI project** (`.pbip`). The agents read the model, write measures, pages and visuals, check the result and
keep the project's documentation up to date. You can use it from its own window, or from a **chat panel inside your
report** in Power BI Desktop.

Your Power BI files stay on your PC. Only the AI request goes to the model provider you choose.

[![Watch the demo](imgs/02-analysis-done.png)](demo.mp4)

**[▶ Watch the demo video (demo.mp4)](demo.mp4)**

## ⬇ Download

**[Download BI-Assistant-win64.zip from the latest release](https://github.com/abdelkader-hass/BI-Assistant/releases/latest)**
(Windows 10/11, 64-bit). The app is not stored in the code because it is larger than GitHub's 100 MB file limit: it
is published on the **[Releases](https://github.com/abdelkader-hass/BI-Assistant/releases)** page instead. Then
follow [Part 1](#part-1-use-the-ready-made-build-no-build-needed) to set it up.

---

## Contents
- [Download](#-download)
- [What is in this repository](#what-is-in-this-repository)
- [Part 1: use the ready-made build](#part-1-use-the-ready-made-build-no-build-needed)
  - [Requirements](#requirements)
  - [Step 1: download the app](#step-1-download-the-app)
  - [Step 2: install Claude Code](#step-2-install-claude-code-claudeexe)
  - [Step 3: save your report as a Power BI project](#step-3-save-your-report-as-a-power-bi-project-pbip)
  - [Step 4: start the app and sign in](#step-4-start-the-app-and-sign-in)
  - [Step 5: first request](#step-5-first-request)
  - [Step 6: add the chat panel to a report (optional)](#step-6-add-the-chat-panel-to-a-report-optional)
  - [AI providers](#ai-providers)
  - [Settings, tray mode and pre-set options](#settings-tray-mode-and-pre-set-options)
  - [Troubleshooting](#troubleshooting)
- [Part 2: rebuild from source](#part-2-rebuild-from-source)
  - [Build tools](#build-tools)
  - [Rebuild the app (exe)](#rebuild-the-app-exe)
  - [Rebuild the visual only (pbiviz)](#rebuild-the-visual-only-pbiviz)
  - [Run from source (development)](#run-from-source-development)
  - [Publish a new release](#publish-a-new-release)
- [How it works](#how-it-works)
- [Privacy and security](#privacy-and-security)
- [Author](#author)
- [License](#license)

---

## What is in this repository

```
.
├── dist/                         ready to use, nothing to build
│   ├── exe/                      the app (download it from the Releases page, see Step 1)
│   │   └── PBI_Assistant/        PBI_Assistant.exe + _internal\ + PBI_Assistant.pbiviz
│   └── visual/
│       └── PBI_Assistant.pbiviz  the Power BI report panel (custom visual)
│
├── exe/                          source of the desktop app (Python, PyQt6 WebEngine)
│   ├── app/                      app code: window, local server, providers, router
│   │   └── web/                  user interface (HTML / CSS / JS)
│   ├── kit/                      agents, commands, rules and Python tools that Claude uses
│   ├── assets/                   icon
│   ├── build.ps1                 build script
│   ├── PBI_Assistant.spec        PyInstaller spec
│   ├── requirements.txt
│   ├── run.py / run.bat          run from source
│
├── visual/                       source of the Power BI custom visual (TypeScript, visuals API 5.11)
│
├── imgs/                         screenshots
├── demo.mp4                      demo video
└── LICENSE
```

The app and the visual are separate:
- **`exe`**: the desktop app. It does all the work and runs on your PC.
- **`visual`**: an optional chat panel you put in a report. It only talks to the app on the same PC.

> **Why is `dist/exe` empty in git?** Some files of the build are larger than GitHub's 100 MB limit, so the app is
> published as a zip on the **[Releases](../../releases)** page. The visual (`dist/visual/PBI_Assistant.pbiviz`) is
> small and is in the repository.

---

## Part 1: use the ready-made build (no build needed)

### Requirements
| | |
|---|---|
| Windows | 10 or 11, 64-bit |
| Power BI Desktop | a recent version, from the Microsoft Store or the download page |
| Claude Code | `claude.exe`, free to install ([Step 2](#step-2-install-claude-code-claudeexe)) |
| An AI account | one of: a Claude subscription (Pro / Max / Team), a Claude API key, an OpenRouter key or a Google Gemini key |

OpenRouter API Provider not tested yet

Python and Node.js are **not** needed to use the build.

### Step 1: download the app
1. Open the **[latest release](https://github.com/abdelkader-hass/BI-Assistant/releases/latest)** of this repository.
2. Under **Assets**, download `BI-Assistant-win64.zip`.
3. Right-click the zip > **Properties**. If you see **Unblock**, tick it and click **OK**. Windows otherwise blocks
   files downloaded from the internet.
4. Extract it to a folder of your choice, for example `C:\Tools\PBI_Assistant\`. You get:
   ```
   PBI_Assistant\
   ├── PBI_Assistant.exe
   ├── PBI_Assistant.pbiviz
   └── _internal\
   ```
   Keep `_internal\` next to the exe: the app needs it.

The report panel visual is also in this repository at [dist/visual/PBI_Assistant.pbiviz](dist/visual/PBI_Assistant.pbiviz).

### Step 2: install Claude Code (`claude.exe`)
The agents run inside Claude Code. It is not included in this repository: it is Anthropic's program, and each user
installs it.

Open **PowerShell** and run the official installer:
```powershell
irm https://claude.ai/install.ps1 | iex
```
It installs `claude.exe` to `%USERPROFILE%\.local\bin\`. The app finds it there, or on your `PATH`, by itself.

Other ways that also work:
- Copy `claude.exe` **next to** `PBI_Assistant.exe`. The app looks there first.
- In the app, open **Settings**, click **Browse…** on the **claude.exe** line and pick the file.

### Step 3: save your report as a Power BI project (`.pbip`)
The agents work on the text files of a Power BI project, not on a `.pbix` file.

1. In Power BI Desktop: **File > Options and settings > Options > Preview features**. Turn on:
   - **Power BI Project (.pbip) save option**
   - **Store semantic model using TMDL format**
   - **Store reports using enhanced metadata format (PBIR)**

   Restart Power BI Desktop. In recent versions some of these are already on by default.
2. Open your report, then **File > Save as** and choose **Power BI project files (\*.pbip)**.
3. Save it in **its own folder**, for example `C:\Reports\Sales\`. That folder is the **project folder**: you choose
   it in the app.

> Keep a copy of your report before the first change. The app also makes a backup before every change (on by default).

### Step 4: start the app and sign in
1. Double-click `PBI_Assistant.exe`. If Windows SmartScreen shows "Windows protected your PC", click
   **More info > Run anyway** (the exe is not code-signed).
2. Look at the **Claude** chip at the top. If it says **not signed in**, open **Settings** (gear icon) and do one of:
   - **Claude subscription**: click **Sign in…**. A window opens and you sign in in your browser.
     Or, on a PC where Claude Code is already signed in, run `claude setup-token` and paste the token into
     **Settings**.
   - **Another provider**: in **Settings > AI provider**, choose *Claude API key*, *OpenRouter* or *Google Gemini*,
     paste your key and pick a model. See [AI providers](#ai-providers).
3. Click the **Power BI project** box and choose the project folder from Step 3 (the one that holds the `.pbip` file).

### Step 5: first request
1. **Onboard (first time only).** On a new project, the app proposes **Onboard**. Claude reads the model and the
   report once and writes the documentation it will use later (in `docs\` of your project; it changes nothing else).
   It takes a few minutes.

   ![Onboard](imgs/01-onboard.png)

2. **Pick a mode** above the input box, describe what you want, and press **Send** (or Ctrl+Enter):

   | Mode | What it does | Changes files |
   |---|---|---|
   | **Question** | Answers questions about tables, measures, pages, "can we show X?" | no |
   | **New dashboard** | Builds new pages, with the measures they need | yes |
   | **Update dashboard** | Changes an existing page, visual or measure | yes |
   | **Check** | Runs the offline checks (model syntax, references, pages, layout) | no |

   Example for **New dashboard**:
   ```
   Create a page "Sales Overview": cards for total sales in euros (quantity × price), total quantity
   and average daily sales, a line chart of sales by month, a column chart of quantity by month,
   and a region slicer.
   ```
   ![New dashboard request](imgs/03-new-dashboard-request.png)

   - You can attach up to 4 images (button, drag and drop, or paste) to show a style to copy.
   - Each step shows live. **Stop** ends the request. Replies continue the same conversation. **New chat** starts
     a new one.
   - The chip next to the conversation name shows the cost and the tokens used.

3. **See the result in Power BI Desktop.** Power BI Desktop does not reload files changed on disk. When the
   request is done:
   1. Close the report **without saving**.
   2. Open the `.pbip` again and click **Refresh**.

   ![Dashboard built](imgs/04-dashboard-built.png)
   ![Result](imgs/06-result.png)

4. **If a visual shows an error**, copy the error text and send it with **Update dashboard**. If you want to go
   back, close Power BI Desktop without saving and replace the project folder with the backup in
   `<parent folder>\backups_bi\`.

   ![Error to send back](imgs/05-error-to-fix.png)

A short demo video is in [demo.mp4](demo.mp4).

### Step 6: add the chat panel to a report (optional)
The panel lets you ask and change things from inside Power BI Desktop. **The app must be running** (in a window or
in the tray): the panel sends the requests to it.

1. In Power BI Desktop: **Visualizations** pane > **…** (Get more visuals) > **Import a visual from a file**.
2. Choose `PBI_Assistant.pbiviz` (next to the exe, or [dist/visual/PBI_Assistant.pbiviz](dist/visual/PBI_Assistant.pbiviz)).
   Accept the warning about importing a custom visual.
3. Click the new **PBI Assistant** icon in the Visualizations pane and make the visual large enough on a page.
4. Check the **project folder** at the top of the panel:
   - The app normally fills it in by itself with the folder of the report open in Power BI Desktop
     ("Detected from the report open in Power BI Desktop").
   - If it is empty or wrong, click **Browse…** and choose the folder that holds the `.pbip`, or type the path and
     press Enter. **↺** goes back to automatic detection.
5. Optional: choose the AI provider and model. **App setting** uses the app's choice.
6. Pick a mode (**Question**, **New page**, **Update**, **Check**), type, and press **Send**.
   - New page and Update ask you to confirm first. Afterwards, close the report **without saving** and open it again.
   - Fields you drop into the panel's **Fields to talk about** box give context. Only their names are sent, never
     the data.

How the panel connects:
- The app runs a local server on `http://127.0.0.1:47815`, reachable from this PC only.
- It answers only Power BI Desktop (`PBIDesktop.exe` and its WebView2 child processes) in your own Windows session.
  Browsers and other programs are refused, so a web page cannot drive the agents on your projects.
- Only one request runs at a time, from the window or a panel.
- You can turn the server off in **Settings**.

### AI providers
Choose the default in **Settings > AI provider**. You can also choose per action and per agent in
**Settings > Models used**, and per report in the panel.

| Provider | What you need |
|---|---|
| Claude subscription | browser sign-in, or a token from `claude setup-token` |
| Claude API key | an `sk-ant-api…` key from the Claude Console |
| OpenRouter | an `sk-or-…` key, then a model (only models with tool support are listed) |
| Google Gemini | an `AIza…` key, then a model |

- `claude.exe` always does the work. The provider only changes the model behind it.
- Keys are stored encrypted with Windows DPAPI, for your Windows user only. The report panel never sees a key.
- The agents were written for Claude models. Other models can be less reliable for **New dashboard** and
  **Update**. On OpenRouter, `anthropic/…` models work best.
- **Token prices** (Settings > AI provider) set the cost shown for non-Claude models.

### Settings, tray mode and pre-set options
- **Backup before every change** (Settings > Requests, on by default): before **New dashboard** and **Update**, the
  project is copied to `<parent of the project>\backups_bi\`.
- **Closing the window**: the app asks whether to quit or keep running in the tray. You can change this in Settings.
- **Tray only** (Settings > Application): for users who only work from the report panel. The app starts in the tray
  without a window. The tray menu has **Settings…** and **Exit**.
- **Pre-set options for a team**: put a `PBI_Assistant.settings.json` file next to `PBI_Assistant.exe`:
  ```json
  { "tray_only": true }
  ```
  A value in this file wins over the user's setting and is shown as locked. Delete the file to let users choose.

Only one copy of the app runs at a time. Opening it again brings the open window to the front.

### Troubleshooting
| Problem | Fix |
|---|---|
| "claude.exe not found" | Install Claude Code ([Step 2](#step-2-install-claude-code-claudeexe)), or copy `claude.exe` next to `PBI_Assistant.exe`, or use **Settings > claude.exe > Browse…**. |
| Claude chip says **not signed in** | **Settings > Sign in…**, or paste a `claude setup-token` token. |
| The app does not start after extracting | Make sure the zip was **unblocked** before extracting and that `_internal\` is next to the exe. |
| Changes don't show in Power BI | Close the report **without saving**, open the `.pbip` again, click **Refresh**. |
| A visual shows an error after a change | Send the error text with **Update dashboard**, or restore the backup from `backups_bi\`. |
| The panel says the app is not running | Start `PBI_Assistant.exe` (window or tray), and check that the server is on in **Settings**. |
| The panel can't find the project | Click **Browse…** in the panel and choose the folder with the `.pbip`. |
| The panel's requests are refused | Settings shows the last refused program. Only Power BI Desktop in your session is accepted. |

---

## Part 2: rebuild from source

You only need this to change the app, the agents or the visual.

### Build tools
| Tool | For | Get it |
|---|---|---|
| Python 3.11+ (64-bit), on `PATH` | the app | [python.org](https://www.python.org/downloads/) (tick "Add python.exe to PATH") |
| Node.js 18+ (LTS) with npm | the visual | [nodejs.org](https://nodejs.org/) |
| Claude Code (`claude.exe`) | to test, and optionally to copy next to the exe | see [Step 2](#step-2-install-claude-code-claudeexe) |
| PowerShell 5.1+ | the build script | included in Windows |

If PowerShell refuses to run the script, allow local scripts once for your user:
```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

### Rebuild the app (exe)
```powershell
git clone https://github.com/abdelkader-hass/BI-Assistant.git
cd BI-Assistant\exe
.\build.ps1
```
The script:
1. creates `exe\.venv` with the `python` on your PATH (or uses `-Venv <folder>`) and installs `requirements.txt`
   (PyQt6, PyQt6-WebEngine, markdown, PyInstaller);
2. downloads the official **Python embeddable package** into `exe\kit\python\` (once). The agents' tools run
   with it, so users need no Python;
3. builds the app with PyInstaller into **`dist\exe\PBI_Assistant\`**;
4. copies your installed `claude.exe` next to the exe (`-NoClaude` to skip it, `-Claude <path>` to choose it);
5. builds the visual with npm into **`dist\visual\PBI_Assistant.pbiviz`**, and puts a copy next to the exe.

Options:
```powershell
.\build.ps1                          # folder build -> dist\exe\PBI_Assistant\   (starts in ~2 s)
.\build.ps1 -OneFile                 # single exe   -> dist\exe\onefile\         (~175 MB, starts in ~7 s)
.\build.ps1 -SkipVisual              # do not build the visual (no Node.js needed)
.\build.ps1 -NoClaude                # do not copy claude.exe next to the exe
.\build.ps1 -Claude C:\path\claude.exe
.\build.ps1 -Venv C:\path\to\venv    # use an existing virtual environment
.\build.ps1 -Kit <folder with .claude and CLAUDE.md> -Tools <folder with the tools>   # replace the agents kit
```

To change the agents, edit the files in `exe\kit\` (`.claude\agents`, `.claude\commands`, `CLAUDE.md`, `tools\`),
then rebuild. Users get the new kit the next time they start the app.

### Rebuild the visual only (pbiviz)
```powershell
cd visual
npm ci
npx pbiviz package
```
The file is written to `visual\dist\`. Copy it to `dist\visual\PBI_Assistant.pbiviz`.

Before you publish your own version of the visual, edit [visual/pbiviz.json](visual/pbiviz.json): raise
`version` (Power BI keeps the visual with the highest version), and set your own `author`, `supportUrl` and
`gitHubUrl`.

To test the visual live in Power BI Service, use `npx pbiviz start` (it needs the developer visual turned on in
the service settings).

### Run from source (development)
```powershell
cd exe
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.\run.bat                # or: .venv\Scripts\python.exe run.py
```
`run.bat` uses `exe\.venv` if it exists, otherwise the `python` on PATH.
From source, the app finds `claude.exe` on your PATH or in `%USERPROFILE%\.local\bin\`.
The agents' tools need `exe\kit\python\` to exist: run `.\build.ps1 -SkipVisual` once to download it.

Code map:
| Path | What |
|---|---|
| `exe/app/main.py` | start-up, window, tray, single instance |
| `exe/app/bridge.py` | link between the web UI and Python |
| `exe/app/engine/run.py` | builds and runs `claude.exe -p` (shared by the window and the panel server) |
| `exe/app/server.py` | local server for the report panel (`127.0.0.1:47815`) |
| `exe/app/pbi_detect.py`, `exe/app/winproc.py` | find the report open in Power BI Desktop, check the caller |
| `exe/app/providers/` | one file per AI provider |
| `exe/app/proxy/` | model router and Gemini translator (local only) |
| `exe/app/web/` | user interface |
| `exe/kit/` | agents, commands, rules and tools used by Claude |
| `visual/src/visual.ts` | the report panel |

### Publish a new release
1. Build: `cd exe; .\build.ps1 -NoClaude`. Do not ship `claude.exe`: users install it themselves.
2. Zip the app folder:
   ```powershell
   Compress-Archive -Path ..\dist\exe\PBI_Assistant -DestinationPath ..\dist\BI-Assistant-win64.zip -Force
   ```
3. Commit `dist\visual\PBI_Assistant.pbiviz` if it changed.
4. On GitHub: **Releases > Draft a new release**, create a tag (for example `v1.1.0`) and attach
   `BI-Assistant-win64.zip` and `PBI_Assistant.pbiviz`. Or with the GitHub CLI:
   ```powershell
   gh release create v1.1.0 ..\dist\BI-Assistant-win64.zip ..\dist\visual\PBI_Assistant.pbiviz --title "v1.1.0" --notes "What changed"
   ```

---

## How it works
- **Agents kit.** `exe/kit/` (`.claude`, `CLAUDE.md`, `tools/`, `docs/`) is bundled inside the build. At every start
  the app installs it to `%APPDATA%\gen_bi` (hidden, read-only) and restores it if it was changed. Claude runs with
  that folder as its working folder, so the agents, commands, deny rules and `CLAUDE.md` load as usual.
- **What runs for each request** (kept small: every agent and every file read costs tokens):
  - a question: the main model answers with `tools/pbi_query.py`, with no agent and no raw file read;
  - **Onboard**: the `pbi-onboard` agent, once per project;
  - **New dashboard** / **Update**: backup, `pbi-analyst` (writes a spec), `pbi-builder` (writes measures, pages and
    visuals with `tools/pbi_write.py`, which checks every name and DAX reference first), `tools/check_pbip.py`,
    then `pbi-docs` (updates the documentation);
  - **Check**: `tools/check_pbip.py` only.
- **Permissions.** The project folder is added with `--add-dir`. Edits are accepted, `py tools/...` is allowed, and
  everything else is refused, plus the deny list in `.claude/settings.json`.
- **Providers.** `claude.exe` talks to a small router inside the app (this PC only). It sends each agent's request to
  the provider and model chosen for that role, with that provider's key, and counts the tokens.
- **Storage.** Settings and the last project: registry (`PBI_Assistant`). Attached images:
  `%LOCALAPPDATA%\PBI_Assistant\attachments`. Tokens and keys: encrypted with DPAPI.

## Privacy and security
- Your Power BI files are read and changed **on your PC only**. The AI provider receives the request and the parts
  of the project the agents read to answer it.
- The report panel sends field **names** only, never data values.
- The local server accepts only Power BI Desktop in your own Windows session.
- Keys and tokens are encrypted for your Windows user (DPAPI) and are never sent to the report panel.
- The app changes only the project folder you choose, and makes a backup first (unless you turn it off).




BI-Assistant is an independent project. It is not made or endorsed by Microsoft or Anthropic. Power BI is a
trademark of Microsoft. Claude and Claude Code are trademarks of Anthropic.

---

## Author
Developed by **Abdelkader HASSINI**.

The code of this project was written with [Claude Code](https://claude.com/claude-code), using several of my own
Claude agents and skills for development. Those development agents and skills are not part of this repository.
They are different from the agents in `exe/kit/`, which are included: the app uses those to work on your Power BI
projects.

## License
This project is released under the [MIT License](LICENSE).
