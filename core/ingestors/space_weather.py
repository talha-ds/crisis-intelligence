"""
Space Weather ingestor — NOAA Space Weather Prediction Center
Free, no key. Updates every few minutes.
Fetches active geomagnetic storms G3+ (Strong/Extreme — can knock out power grids).
Also fetches solar flare alerts (X-class = most powerful).
"""
from __future__ import annotations
import logging
from datetime import datetime, timezone
import httpx

log = logging.getLogger(__name__)

# NOAA SWPC JSON products — all public
NOAA_ALERTS_URL = "https://services.swpc.noaa.gov/products/alerts.json"
NOAA_3DAY_URL   = "https://services.swpc.noaa.gov/text/3-day-forecast.txt"
NOAA_STORM_URL  = "https://services.swpc.noaa.gov/json/planetary_k_index_1m.json"

# Kp index thresholds:  G1=5, G2=6, G3=7, G4=8, G5=9
KP_TO_GSCALE = {5:"G1",6:"G2",7:"G3",8:"G4",9:"G5"}
G_SEVERITY   = {"G1":"LOW","G2":"LOW","G3":"MODERATE","G4":"HIGH","G5":"CRITICAL"}
G_SCORE      = {"G1":20,"G2":30,"G3":50,"G4":75,"G5":95}
G_COLOR      = {"G1":"#10b981","G2":"#f59e0b","G3":"#f97316","G4":"#ef4444","G5":"#7c3aed"}


async def fetch_space_weather() -> list[dict]:
    events = []

    async with httpx.AsyncClient(timeout=15.0) as client:
        # Active NOAA alerts (geomagnetic storms, solar flares, radiation)
        try:
            r = await client.get(NOAA_ALERTS_URL)
            r.raise_for_status()
            for alert in r.json():
                ev = _parse_alert(alert)
                if ev: events.append(ev)
            log.info(f"SWPC alerts: {len(events)} relevant events")
        except Exception as e:
            log.warning(f"SWPC alerts: {e}")

        # Current Kp index (planetary geomagnetic activity)
        try:
            r = await client.get(NOAA_STORM_URL)
            r.raise_for_status()
            data = r.json()
            if data:
                latest = data[-1]
                kp = float(latest.get("kp_index") or 0)
                if kp >= 5:  # G1 or higher
                    ev = _kp_to_event(kp, latest.get("time_tag",""))
                    if ev and not any(e["source_id"] == ev["source_id"] for e in events):
                        events.append(ev)
        except Exception as e:
            log.warning(f"Kp index: {e}")

    # Deduplicate by event type, cap at 3 significant events
    seen = set()
    deduped = []
    for e in events:
        key = e.get("event_type","other")
        if key not in seen:
            seen.add(key)
            deduped.append(e)
    return deduped[:3]


def _parse_alert(alert: dict):
    """Parse a NOAA SWPC alert into a space weather event."""
    try:
        msg     = alert.get("message","") or ""
        prod    = alert.get("product_id","") or ""
        issued  = alert.get("issue_datetime","") or ""

        # Filter to only geomagnetic storm and solar flare alerts
        relevant = any(k in msg.upper() for k in [
            "GEOMAGNETIC STORM", "SOLAR FLARE", "X-CLASS", "M-CLASS",
            "G3 STORM", "G4 STORM", "G5 STORM", "G3 WATCH", "G4 WATCH", "G5 WATCH", "SEVERE GEOMAGNETIC", "X-CLASS", "X1.", "X2.", "R3", "R4", "R5"
        ])
        if not relevant: return None

        # Extract G-scale from message
        import re
        g_match = re.search(r"G(\d)\s*(Storm|Watch|Warning)?", msg, re.I)
        g_scale = f"G{g_match.group(1)}" if g_match else "G2"

        sev   = G_SEVERITY.get(g_scale, "MODERATE")
        score = G_SCORE.get(g_scale, 35)
        color = G_COLOR.get(g_scale, "#f59e0b")

        # Space weather has global impact — place at 0,0 (map marker handled differently)
        return {
            "source_id":    f"swpc_{abs(hash(msg[:50]))%99999:05d}",
            "lat":          0.0,
            "lon":          0.0,
            "event_type":   _classify(msg),
            "g_scale":      g_scale,
            "headline":     _extract_headline(msg),
            "description":  msg[:500],
            "severity":     sev,
            "severity_color": color,
            "severity_score": float(score),
            "issued_at":    issued,
            "source_name":  "NOAA SWPC",
            "is_global":    True,
        }
    except Exception as e:
        log.debug(f"SWPC parse: {e}"); return None


def _kp_to_event(kp: float, time_tag: str):
    kp_int  = int(kp)
    g_scale = KP_TO_GSCALE.get(kp_int) or ("G5" if kp_int > 9 else "G1")
    if g_scale in ("G1","G2"): return None  # Skip minor storms

    sev   = G_SEVERITY[g_scale]
    score = G_SCORE[g_scale]
    color = G_COLOR[g_scale]
    return {
        "source_id":    f"kp_{int(kp*10)}",
        "lat":          0.0, "lon": 0.0,
        "event_type":   "Geomagnetic Storm",
        "g_scale":      g_scale,
        "kp_index":     round(kp, 1),
        "headline":     f"{g_scale} Geomagnetic Storm — Kp={kp:.1f}",
        "description":  f"Active geomagnetic storm at Kp={kp:.1f} ({g_scale} level). Power grid fluctuations possible at high latitudes. GPS, radio, and satellite operations may be affected.",
        "severity":     sev,
        "severity_color": color,
        "severity_score": float(score),
        "issued_at":    time_tag,
        "source_name":  "NOAA SWPC",
        "is_global":    True,
    }


def _classify(msg: str) -> str:
    msg_u = msg.upper()
    if "SOLAR FLARE" in msg_u or "X-CLASS" in msg_u or "M-CLASS" in msg_u:
        return "Solar Flare"
    if "GEOMAGNETIC" in msg_u:
        return "Geomagnetic Storm"
    if "RADIATION" in msg_u:
        return "Solar Radiation"
    return "Space Weather"


def _extract_headline(msg: str) -> str:
    lines = [l.strip() for l in msg.split("\n") if l.strip()]
    return lines[0][:120] if lines else "Space weather alert"
