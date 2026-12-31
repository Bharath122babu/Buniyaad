# Local prototype verification

30 December 2026

## What was exercised

- The real backend used a temporary SQLite database, loopback HTTP, production configuration and the scripted provider. Chromium entered the office via the fallback without WebGL. The test created a session and business through the API, then set department goals in the UI, launched the paced order, checked subprocess events and downloaded the delivery. Reloading restored the run. The Python monitor paired and read the command and exit status.
- The sample delivery in Evidence comes from that process. The nested inventory app opened on disk with a file URL. Chromium added twelve units of Cotton shirt, reloaded and exported the saved quantity to CSV. The sample finance report shows 17200.00 INR net.
- The backend runtime and tools selection initially reported 360 passes, two failures and nine skips. The failures were the saved model draft and the pause notification race. After changes to brief persistence and checkpoint transactions, the focused set passed all 36 tests, including both failures. A further five checks passed after tightening the monitor filter. These are overlapping test selections. The entire suite was not repeated after every change.
- The model test uses a fake provider and checks two public draft requests. It rejects private notes, finance figures and tool access in those requests. The photo test covers invalid input and a valid small PNG. The desktop runner test uses stub commands. The production frontend build completed.

## Reproduction

Install the development dependencies with scripts/setup.sh. From the project root on Linux, activate the backend environment and install a Chromium browser for Playwright if needed.

```sh
source backend/.venv/bin/activate
python -m playwright install chromium
(cd backend && python -m pytest -o addopts= -q tests/v101/runtime tests/v5/runtime tests/v101/tools)
(cd frontend && npm test -- src/features/office --maxWorkers=1 --testTimeout=60000)
(cd desktop && npm test)
python scripts/test_floor.py
python scripts/check_delivery.py
```

The browser scripts use floor-checks by default. ASTRA_OUTPUT changes the output folder. FF_SCREENSHOT_BROWSER can point to a compatible Chromium executable. Use synthetic data only.

## Open release gates

Test Windows startup on the presentation laptop. Verify WebGL performance, headset input and the camera path there. Exercise installed and authenticated coding CLIs, live model usage and provider failures before relying on them. The VS Code task displays the local stream and cannot execute arbitrary commands. The GUI of VS Code was not exercised. The screenshot set is the browser fallback and generated app. The office renderer is covered separately by component tests.

Do not expose this server publicly. Local operator tools have device privileges. Separate accounts, isolation of untrusted projects, secret storage, restore drills, data retention and deletion, production authentication and privacy review remain release gates. No live publishing, deployment or mail sending was attempted.

## Office checks

The initial office test run had 242 passes and three failures. Reruns covered all three affected files. The 8 scene tests and 14 feed tests passed, followed by all 3 fallback tests after correcting English and Hindi string registration. The scene fix keeps seated characters at chair height. Retry timing uses simulated time so host load cannot distort the expected backoff intervals. The fallback checks include language and navigation. These were targeted reruns, not a second full run.
