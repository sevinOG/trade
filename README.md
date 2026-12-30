# Trade (Standalone App & Waerhouse Extension)

Read-only trading feed monitor, research shadows viewer, and memecoin-pilot AI picker server.
**No wallet keys, no orders, no buy/sell logic.**

## Why standalone?
Trade runs its own HTTP server (`http://127.0.0.1:18421` by default) and its own AI picker loop,
completely independent of Waerhouse uptime. Restarting Waerhouse never interrupts Trading Boss
or the AI picker.

## Endpoints (same paths as before)
- `GET /api/v1/health`
- `GET /api/v1/trading/status`
- `GET /api/v1/trading/events`
- `GET /api/v1/trading/ai-picker`
- `GET /api/v1/trading/ai-picker/models`
- `POST /api/v1/trading/ai-picker` (writes only `memecoin_pilot/ai_picker_settings.json` atomically)

## Running
- Headless server (windowless on Windows): `pythonw launch_trade_server.pyw` or `trade-server`
- Standalone GUI (windowless on Windows): `pythonw launch_trade.pyw` or `trade-gui`
- Windows autostart (hidden): `powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1`
- Plug into Waerhouse: `pip install -e .` inside Waerhouse's venv (registers the `waerhouse.extensions` entry point), or drop `extension.json.example` as `%LOCALAPPDATA%\Waerhouse\extensions\trade\extension.json`.
