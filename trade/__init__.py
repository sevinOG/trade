"""Standalone read-only Trade monitor, AI picker server, and Waerhouse extension.

Reads status.json, events.jsonl, research_shadows.json, ai_picks.jsonl, ai_picks_state.json,
and ledger.jsonl. Writes only memecoin_pilot/ai_picker_settings.json (atomically).
No wallet keys, no orders, no buy/sell logic.
"""

__version__ = "1.0.0"
