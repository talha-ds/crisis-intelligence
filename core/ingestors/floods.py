"""Flood ingestor — NOAA NWS + GDACS. All free, no key.
Fixes: NWS 400 error (wrong param), ReliefWeb 410 (dead), GDACS timeout reduced.
"""
from __future__ import annotations
import logging
from datetime import datetime, timezone
import httpx

log = logging.getLogger(__name__)

# NWS - use separate params, not comma-joined string (caused 400)
NWS_URL = "https://api.weather.gov/alerts/active"
NWS_HDR = {"User-Agent": "CrisisIntelV4/1.0 (github.com/crisis-intel)"}

# GDACS - reliable global flood data, limit to 30 to reduce timeout
GDACS_FL = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH?eventlist=FL&alertlevel=Green,Orange,Red&limit=30"

_FLOOD_EVS = {
    "Flood","Flash Flood","Flood Watch","Flash Flood Watch",
    "Flood Warning","Flash Flood Warning","Flood Advisory","Flood Statement"
}
_NWS_SEV = {
    "Extreme":  ("CRITICAL","#ef4444",88),
    "Severe":   ("HIGH",    "#f97316",65),
    "Moderate": ("MODERATE","#f59e0b",45),
    "Minor":    ("LOW",     "#10b981",22),
    "Unknown":  ("MODERATE","#f59e0b",35),
}

async def fetch_floods() -> list[dict]:
    events: dict[str,dict] = {}

    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:

        # ── NOAA NWS (US only, real-time, very reliable) ──────────────
        try:
            # Use separate requests for each urgency level to avoid 400
            for urgency in ["Immediate", "Expected"]:
                r = await client.get(NWS_URL, params={
                    "status":  "actual",
                    "urgency": urgency,
                    "limit":   "50"
                }, headers=NWS_HDR)
                if r.status_code == 200:
                    for f in r.json().get("features", []):
                        ev = _parse_nws(f)
                        if ev: events[ev["source_id"]] = ev
            log.info(f"NWS floods: {len(events)}")
        except Exception as e:
            log.warning(f"NWS floods: {e}")

        # ── GDACS (global, UN-backed) ─────────────────────────────────
        try:
            r = await client.get(GDACS_FL, headers={"Accept": "application/json"})
            r.raise_for_status()
            data = r.json()
            pre  = len(events)
            for feat in (data.get("features") or data.get("items") or []):
                ev = _parse_gdacs(feat)
                if ev and ev["source_id"] not in events:
                    events[ev["source_id"]] = ev
            log.info(f"GDACS floods: {len(events)-pre}")
        except Exception as e:
            log.warning(f"GDACS floods: {e}")

    return list(events.values())[:80]   # cap to avoid map clutter


def _parse_nws(feat):
    try:
        p = feat.get("properties", {})
        g = feat.get("geometry")
        if p.get("event") not in _FLOOD_EVS:
            return None
        lat = lon = None
        if g:
            if g.get("type") == "Polygon":
                cs  = g["coordinates"][0]
                lat = sum(c[1] for c in cs) / len(cs)
                lon = sum(c[0] for c in cs) / len(cs)
            elif g.get("type") == "Point":
                lon, lat = g["coordinates"][:2]
        if lat is None:
            return None
        sev, col, score = _NWS_SEV.get(p.get("severity","Unknown"), ("MODERATE","#f59e0b",35))
        is_flash = "Flash" in p.get("event","")
        score    = min(100, score + (12 if is_flash else 0))
        return {
            "source_id":    feat.get("id", f"nws_{lat:.3f}_{lon:.3f}"),
            "lat":          round(lat, 4),
            "lon":          round(lon, 4),
            "event_type":   p.get("event", "Flood"),
            "is_flash":     is_flash,
            "area_desc":    p.get("areaDesc", ""),
            "headline":     (p.get("headline") or "")[:200],
            "description":  (p.get("description") or "")[:500],
            "severity":     sev,
            "severity_color": col,
            "severity_score": score,
            "onset":        p.get("onset", ""),
            "expires":      p.get("expires", ""),
            "urgency":      p.get("urgency", ""),
            "certainty":    p.get("certainty", ""),
            "source_name":  "NOAA NWS",
        }
    except:
        return None


def _parse_gdacs(feat):
    try:
        p   = feat.get("properties") or feat
        g   = feat.get("geometry", {})
        lat = lon = None
        if g.get("type") == "Point":
            lon, lat = g["coordinates"][:2]
        else:
            lat = float(p.get("latitude") or p.get("lat") or 0)
            lon = float(p.get("longitude") or p.get("lon") or 0)
        if not lat or not lon:
            return None
        al    = str(p.get("alertlevel","") or p.get("AlertLevel","")).lower()
        sev, col, score = {"red":("CRITICAL","#ef4444",82),"orange":("HIGH","#f97316",60),"green":("MODERATE","#f59e0b",38)}.get(al, ("MODERATE","#f59e0b",38))
        name  = str(p.get("eventname") or p.get("name") or "Flood Event")
        eid   = str(p.get("eventid", abs(hash(name)) % 99999))
        return {
            "source_id":    f"gdacs_{eid}",
            "lat":          round(float(lat), 4),
            "lon":          round(float(lon), 4),
            "event_type":   "Flood",
            "is_flash":     False,
            "area_desc":    name,
            "headline":     name,
            "description":  str(p.get("htmldescription",""))[:300],
            "severity":     sev,
            "severity_color": col,
            "severity_score": score,
            "onset":        str(p.get("fromdate","") or ""),
            "expires":      str(p.get("todate","") or ""),
            "urgency":      "Expected",
            "certainty":    "Observed",
            "source_name":  "GDACS",
        }
    except:
        return None
