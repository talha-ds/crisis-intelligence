"""
Canonical data models for all hazard types.
Single schema that every ingestor normalises to.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

# ── Hazard types ──────────────────────────────────────────────────────────────
HAZARD_TYPES = {
    "fire":          {"label": "WILDFIRE",        "color": "#ff4d1c"},
    "earthquake":    {"label": "EARTHQUAKE",       "color": "#f59e0b"},
    "flood":         {"label": "FLOOD",            "color": "#3b82f6"},
    "hurricane":     {"label": "TROPICAL CYCLONE", "color": "#8b5cf6"},
    "volcano":       {"label": "VOLCANIC ERUPTION","color": "#f97316"},
    "space_weather": {"label": "SPACE WEATHER",    "color": "#06b6d4"},
    "air_quality":   {"label": "AIR QUALITY",      "color": "#84cc16"},
    "drought":       {"label": "DROUGHT",          "color": "#a16207"},
    "disease":       {"label": "DISEASE OUTBREAK", "color": "#ec4899"},
}

SEVERITY_COLORS = {
    "LOW":      "#10b981",
    "MODERATE": "#f59e0b",
    "HIGH":     "#f97316",
    "CRITICAL": "#ef4444",
}

SEVERITY_RANK = {"LOW": 0, "MODERATE": 1, "HIGH": 2, "CRITICAL": 3}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_event(
    event_id: str,
    hazard_type: str,
    lat: float,
    lon: float,
    severity: str,
    severity_score: float,
    title: str = "",
    source_name: str = "",
    source_url: str = "",
    first_detected: str = "",
    last_updated: str = "",
    **extra,
) -> dict:
    """
    Factory: creates a complete event dict with all required keys.
    Extra kwargs merge into the metrics dict.
    """
    return {
        # Identity
        "event_id":       event_id,
        "hazard_type":    hazard_type,
        "title":          title,

        # Position
        "centroid_lat":   round(float(lat), 5),
        "centroid_lon":   round(float(lon), 5),

        # Severity
        "severity":       severity,
        "severity_score": round(float(severity_score), 1),
        "severity_color": SEVERITY_COLORS.get(severity, "#f59e0b"),

        # Timing
        "first_detected": first_detected or now_iso(),
        "last_updated":   last_updated   or now_iso(),

        # Source
        "source_name":    source_name,
        "source_url":     source_url,
        "is_live":        True,

        # Enrichment (filled by processors)
        "location":       {},
        "weather":        {},
        "air_quality":    {},
        "explanation":    {},

        # Population
        "pop_10km":       None,
        "pop_50km":       None,
        "pop_source":     "",

        # Geometry
        "perimeter":      None,
        "spread_zones":   None,
        "track":          None,

        # Detections (fires)
        "detections":     [],

        # Type-specific metrics
        **extra,
    }
