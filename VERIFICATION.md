# Buniyaad · verification record

## 30 December 2026

[Earlier local prototype record](docs/Dec30.md). This historical note covers the office, department goals and a scripted workflow. It is not an execution record for the later business replay.

## 31 December 2026

| Check | Result |
|---|---|
| Frontend production build | TypeScript and Vite completed |
| Frontend unit and UI suite | 432 passed, one skipped |
| Backend selection | 82 passed, one export test deselected |
| Desktop runner | One passed on Windows after replacing the Unix-only stub with a platform-specific fixture |
| Headless Chrome | Office, customer checkout, partial payment, handover, reload, final collection, replay, second business and return to original stock passed |
| Standalone replay | Play and pause, role selection, closing balances, event count and mobile width checked |
| Live inference | Four completed role outputs on one free model, 7,801 reported tokens and 153.8 seconds in the saved run |

[Raw output](docs/replay.json) · [Run notes](docs/Field-notes.md) · [Installation](START-HERE.md)

### Exact backend selection

Run from the backend folder after installing development extras.

~~~powershell
.venv\Scripts\python.exe -m pytest tests/test_launch.py tests/test_shop.py tests/test_api.py tests/test_flows_api.py tests/test_compiler.py tests/v101/tools/test_voice_device.py tests/v101/runtime/test_controls_goals.py tests/v101/runtime/test_office.py tests/test_incremental_property.py -k "not export and not zip" -o addopts="" -q --tb=short
~~~

### Interpretation

The live report and the headless UI check are separate runs. The latter uses an offline model fixture. A synthetic transaction replay tests bookkeeping logic. It does not establish real sales, founder outcomes, bank integration, model accuracy across languages or production capacity. The desktop runner test checks approved command execution against a stub. It does not certify a clean installation. The browser tests do not verify the presentation microphone. The full backend suite was not run.
