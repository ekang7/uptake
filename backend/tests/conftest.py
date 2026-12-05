import os

# Tests never make paid model calls unless asked: `UPTAKE_LLM_MODE=record pytest` to re-record.
os.environ.setdefault("UPTAKE_LLM_MODE", "replay")
