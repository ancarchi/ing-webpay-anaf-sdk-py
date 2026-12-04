"""ANAF timeout policy, expressed in milliseconds."""
import math
import os


def anaf_timeout_ms() -> float:
    try:
        raw = float(os.getenv("ANAF_TIMEOUT_MS", "0"))
    except ValueError:
        raw = 0
    return raw if math.isfinite(raw) and raw > 0 else 30_000
