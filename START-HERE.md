# Buniyaad · local setup

Buniyaad is a desktop prototype for GHCI 27, Founder’s Edge. Keep it on a trusted local computer. The development server includes administrative and automation surfaces. Do not expose it to the public internet.

## 1 · Windows desktop

Use Python 3.12 or 3.13, Node.js 24 with npm, a WebGL 2 browser, and Chrome or Edge for rehearsals. The first installation needs internet access. Run commands from the folder containing this guide.

~~~powershell
py -3.13 -m venv backend\.venv
.\Start-Buniyaad.cmd
~~~

If you already have the virtual environment, run the launcher alone. It installs Python extras for documents, voice and browser control, installs the desktop and web dependencies if missing, builds the frontend and opens Electron. Electron starts FastAPI on 127.0.0.1 port 18573. Its SQLite store lives in Electron userData. Keep that folder private. The older internal filenames preserve access to existing installations.

**First visit** Choose Hindi or English and review consent. Open **My businesses** in the 3D office menu. The browser interview also links to setup. A workspace is a local business record. Creating it does not register a company, open a bank account or post publicly.

**I have an idea** Speak or type one sentence. When live drafting is enabled, choose **Ask AI for a first offer**. Review the proposed customer, experiment and wording. Edit the private notes. Fill in one offer, available time, direct costs, monthly overhead, setup still to pay, remaining cash and units ready now. Use zero only when it accurately describes the business. Preview the numbers and confirm.

**I already sell** Enter a current offer and opening stock. Include only remaining setup expenses. Prior sales, customer lists, unpaid invoices and historic bank balances are not imported. Switch between businesses via **My businesses**. A business with existing work is never overwritten through this setup.

**Run the business** Select **Orders & cash**. Create a one-use pickup link for a separate local browser session or use Counter sale. Check stock, record the actual payment, then confirm handover. The sale also appears in Hisaab. Never enter that same sale manually. Use **Compare sales to plan** for tracked assumptions or **Test a change** before changing the plan.

### Optional Claude Code and Codex drafting

On a trusted single-user computer, sign in to the installed CLIs and check `claude auth status` and `codex login status`. Use the native executables on PATH. From the same PowerShell window, start the desktop app with the providers you want enabled.

~~~powershell
$env:FF_PLAN_PLUGINS = "claude,codex"
.\Start-Buniyaad.cmd
~~~

Choose a provider in **My businesses** and select **Ask AI for a first offer**. The researcher and planner each make one request. The selected CLI uses its existing authentication and billing arrangement. The app shows input and output tokens for each completed draft, including cached input in the input count. These are request totals. Account balances and subscription limits remain with the provider.

The description and research draft go to the selected provider. Keep personal details out of the description. The CLI runs in a temporary directory with no project tools requested. This setting only enables intake drafting. Clear `FF_PLAN_PLUGINS` and restart to turn it off. If an assistant fails, check its sign-in, network certificate chain and usage limits, or continue manually.

**Claude Code behind a TLS inspection proxy** Use the PEM CA bundle supplied by your network administrator. Set `$env:FF_CLAUDE_CA_BUNDLE = "C:\certs\company-ca.pem"` before starting the desktop app. This overrides `NODE_EXTRA_CA_CERTS` for Claude Code only. The app also passes through Claude Code's certificate store and proxy settings. Restart after changing settings. Keep certificate verification enabled and use only a CA verified by your administrator. See [Claude Code network configuration](https://code.claude.com/docs/en/network-config).

### Live office tools

Start FreeLLMAPI on the same computer and supply `FREELLMAPI_API_KEY` through the process environment. In the PowerShell window used to start Buniyaad, select the tool-capable route before launching.

~~~powershell
if (-not $env:FREELLMAPI_API_KEY) { throw "Missing gateway key" }
$env:FF_AGENT_PROVIDER = "openai_compat"
$env:FF_AGENT_LLM_URL = "http://127.0.0.1:31415/v1"
$env:FF_AGENT_LLM_API_KEY = $env:FREELLMAPI_API_KEY
$env:FF_AGENT_TOOL_MODE = "native"
$env:FF_AGENT_OPERATORS = ""
$env:FF_AGENT_MODEL_SMALL = "kilo:nvidia/nemotron-3.5-lightning:free"
$env:FF_AGENT_MODEL_CHEAP = $env:FF_AGENT_MODEL_SMALL
$env:FF_AGENT_MODEL_STRONG = $env:FF_AGENT_MODEL_SMALL
~~~

Open a business and assign a task to a permitted specialist. The role determines which summaries are available. Provider availability and quotas can change. The local gateway forwards requests to external models.

**Optional launch coach** Set `$env:FF_PLAN_PLUGINS = "claude,codex"` to offer installed CLIs. To route Claude Code drafts through the local gateway, also set `$env:FF_CLAUDE_FREELLM = "1"`. This uses `openrouter:nvidia/nemotron-3.5-super-vl:free` for text. Codex uses its own sign-in. The coach runs without office tools. Restart after changing provider settings.

### Sign in with ChatGPT for office drafts

This optional desktop integration is for a single user on a trusted local computer. Use the [official DevKit](https://github.com/openai/sign-in-with-chatgpt-devkit) only within its [license](https://github.com/openai/sign-in-with-chatgpt-devkit/blob/main/LICENSE). The DevKit is a separate installation. For a noncommercial local experiment, build its local package once in a trusted folder outside Buniyaad. Run these commands from the Buniyaad root in PowerShell.

~~~powershell
git clone https://github.com/openai/sign-in-with-chatgpt-devkit.git ..\sign-in-with-chatgpt-devkit
$env:FF_CHATGPT_DEVKIT = (Resolve-Path ..\sign-in-with-chatgpt-devkit).Path
npm ci --prefix $env:FF_CHATGPT_DEVKIT --ignore-scripts
npm run build --prefix $env:FF_CHATGPT_DEVKIT -w @siwc/local
.\Start-Buniyaad.cmd
~~~

Open **Office → Orders** and choose **Sign in with ChatGPT**. In your browser, choose your account and allow ChatGPT plan usage. Eligible accounts can use their plan without a separate API key. Select **Use my ChatGPT plan** for a post, email or launch. A launch can make two requests. The app sends the public business name, announcement and goal. The agent saves drafts to the Inbox for review. The desktop keeps credentials in OS-encrypted storage.

Use **Manage usage** for account limits. Local token counts are estimates for task budgets. **Disconnect** removes local credentials. For paid or remotely hosted deployments, check [OpenAI's integration options](https://developers.openai.com/siwc/token-sharing-open-source) before distributing.

## 2 · Local web and tests

Install the development dependencies once. The browser-only path uses a different database from Electron.

~~~powershell
backend\.venv\Scripts\python.exe -m pip install -e ".\backend[dev,docs,browser,voice]"
npm.cmd ci --prefix frontend
npm.cmd run build --prefix frontend
$env:FF_STATIC_DIR = (Resolve-Path frontend\dist).Path
$env:FF_DATABASE_URL = "sqlite:///buniyaad-local.db"
$env:FF_ENV = "production"
$env:FF_AGENT_OPERATORS = ""
backend\.venv\Scripts\python.exe -m uvicorn ff.api.app:create_app --factory --host 127.0.0.1 --port 8123
~~~

Visit [the local app](http://127.0.0.1:8123/), [interactive API reference](http://127.0.0.1:8123/docs) or [saved shift replay](http://127.0.0.1:8123/shift-replay.html). Stop the server with Ctrl+C. Session access depends on the local browser profile. There is no production account recovery. Use fictional data.

## 3 · Live AI, voice and fallback

The default build works without a provider for manual setup, arithmetic, inventory and simulated orders. The compiler’s default copy generator is scripted. To use live coaching, start your authorized FreeLLMAPI gateway on loopback port 31415. Enable the free route named in [the evidence guide](docs/Field-notes.md). Supply FREELLMAPI_API_KEY via your secret manager to the launching process before starting the app. Never paste it in the README, source, URLs, screenshots or terminal history. The coach sends the idea to the configured provider only when requested. Keep the idea free of private details.

For a **disposable** live office use Rehearse-Buniyaad.cmd after installing dev dependencies. Its hidden prompt accepts a gateway key when the environment variable is absent. Enter alone starts the offline fixture. Closing that browser deletes its working data. Normal launch and rehearsal have different provider settings. For the standard office, live task drafting requires FF_AGENT_PROVIDER=openai_compat, FF_AGENT_LLM_URL=http://127.0.0.1:31415/v1, FF_AGENT_LLM_API_KEY from the same secret manager and the free model ID for FF_AGENT_MODEL_SMALL, FF_AGENT_MODEL_CHEAP and FF_AGENT_MODEL_STRONG. Leave operator access disabled.

Microphone access needs a secure local origin and browser permission. The local faster-whisper model needs a first download. In the office approach a desk, hold T to talk, E to view its computer and Esc to leave. Use typing if recognition is uncertain. Test the actual microphone and Hindi pronunciation on the presentation computer.

## 4 · Verification

~~~powershell
npm.cmd test --prefix frontend -- --maxWorkers=4
backend\.venv\Scripts\python.exe -m pytest backend/tests/test_launch.py backend/tests/test_shop.py backend/tests/test_api.py backend/tests/test_flows_api.py backend/tests/test_compiler.py -k "not export and not zip" -o addopts="" -q
backend\.venv\Scripts\python.exe scripts/rehearse_forge.py --check --offline
backend\.venv\Scripts\python.exe scripts/replay_business.py --out local-check.json
~~~

The check opens headless Chromium and a temporary database. Use the extra --live switch on the last command only for an authorized live rerun. Keep fresh results separate from the evidence snapshot. Live text, latency and token totals vary. The offline path has zero model calls. A local shift replay contains simulation data, never credentials.

## Troubleshooting

| Symptom | Check |
|---|---|
| Launcher fails before opening | Verify Python version, Node, npm and port 18573. Reinstall with the commands above and run npm.cmd ci --prefix desktop. |
| No live assistant | Check gateway availability and inherited secret names. Restart the server after changing its environment. A failed call can be retried or the draft can be written manually. |
| Empty order menu | Confirm positive prices and add available stock. An invite expires in one hour and accepts a single order. Loopback links only work on the host computer. |
| 3D scene unavailable | Check WebGL 2 or open /launch directly after consent. |
| Old screens after edits | Rebuild frontend/dist, restart the backend and reload the page. |
| Unexpected cash figure | Compare sales against collection dates. A deposit, a delivered sale, a refund and an expense are separate events. |
