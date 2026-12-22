"""Summaries of detector output for display and the JSON API."""
from __future__ import annotations

DEFAULT_CONF = 0.25


def summarize(detections: list[dict], conf_threshold: float = DEFAULT_CONF) -> dict:
    """Keep detections with confidence >= conf_threshold.

    Returns {"detections": highest confidence first, "counts": {class: n} with
    the most frequent class first, "total": n, "conf_threshold": t}. Ties are
    broken by class name and box so the output order is deterministic.
    """
    kept = [d for d in detections if float(d["confidence"]) >= conf_threshold]
    kept.sort(key=lambda d: (-float(d["confidence"]), d["name"], list(d["box"])))
    counts: dict[str, int] = {}
    for d in kept:
        counts[d["name"]] = counts.get(d["name"], 0) + 1
    counts = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    return {"detections": kept, "counts": counts, "total": len(kept), "conf_threshold": conf_threshold}
