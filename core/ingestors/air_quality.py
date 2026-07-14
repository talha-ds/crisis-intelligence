"""
Air Quality ingestor — Open-Meteo Air Quality API (free) + OpenAQ (free key)
Provides PM2.5, PM10, AQI near fire/disaster events.
This runs as enrichment, not standalone events — called per event lat/lon.
"""
from __future__ import annotations
import logging, os
from typing import Optional
import httpx

log = logging.getLogger(__name__)

OM_AQ_URL  = "https://air-quality-api.open-meteo.com/v1/air-quality"
OAQ_URL    = "https://api.openaq.org/v3/locations"


async def get_air_quality_forecast(lat: float, lon: float) -> dict:
    """
    Get PM2.5 forecast + current AQI near a coordinate.
    Uses Open-Meteo AQ API (free, no key) as primary.
    """
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            r = await client.get(OM_AQ_URL, params={
                "latitude":  lat,
                "longitude": lon,
                "current":   ["pm2_5","pm10","dust","carbon_monoxide","nitrogen_dioxide","ozone","european_aqi","us_aqi"],
                "hourly":    ["pm2_5","us_aqi"],
                "forecast_days": 1,
            })
            r.raise_for_status()
            data = r.json()
            cur  = data.get("current", {})

            pm25 = cur.get("pm2_5")
            pm10 = cur.get("pm10")
            us_aqi  = cur.get("us_aqi")
            eu_aqi  = cur.get("european_aqi")
            co   = cur.get("carbon_monoxide")
            dust = cur.get("dust")

            # 24hr max PM2.5 from hourly forecast
            hourly_pm25 = (data.get("hourly",{}).get("pm2_5") or [])[:24]
            pm25_24h_max = max(hourly_pm25) if hourly_pm25 else None

            aqi_label, aqi_color = _aqi_category(us_aqi or eu_aqi)

            return {
                "pm2_5":        round(pm25, 1)  if pm25 is not None else None,
                "pm10":         round(pm10, 1)  if pm10 is not None else None,
                "us_aqi":       int(us_aqi)     if us_aqi is not None else None,
                "eu_aqi":       int(eu_aqi)     if eu_aqi is not None else None,
                "co_ppb":       round(co, 1)    if co is not None else None,
                "dust":         round(dust, 1)  if dust is not None else None,
                "pm25_24h_max": round(pm25_24h_max, 1) if pm25_24h_max is not None else None,
                "aqi_label":    aqi_label,
                "aqi_color":    aqi_color,
                "source":       "Open-Meteo AQ",
            }
    except Exception as e:
        log.debug(f"Open-Meteo AQ ({lat},{lon}): {e}")
        return {}


async def get_openaq_nearest(lat: float, lon: float, api_key: Optional[str] = None) -> dict:
    """
    Get nearest ground-truth PM2.5 from OpenAQ monitoring stations.
    Requires a free OpenAQ API key (explore.openaq.org/register).
    """
    if not api_key or api_key == "your_openaq_key_here":
        return {}
    try:
        headers = {"X-API-Key": api_key}
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(OAQ_URL, params={
                "coordinates": f"{lat},{lon}",
                "radius":      50000,  # 50km
                "limit":       5,
                "order_by":    "distance",
            }, headers=headers)
            r.raise_for_status()
            results = r.json().get("results", [])

        if not results: return {}

        # Find most recent PM2.5 reading
        for loc in results:
            for sensor in loc.get("sensors", []):
                if sensor.get("name","").lower() in ("pm25","pm2.5"):
                    latest = sensor.get("latest", {})
                    val = latest.get("value")
                    if val is not None:
                        aqi_label, aqi_color = _pm25_to_aqi_label(float(val))
                        return {
                            "ground_pm25":    round(float(val), 1),
                            "station_name":   loc.get("name","Unknown station"),
                            "station_dist_km": round(loc.get("distance",0)/1000, 1),
                            "ground_aqi_label": aqi_label,
                            "ground_aqi_color": aqi_color,
                            "source": "OpenAQ",
                        }
    except Exception as e:
        log.debug(f"OpenAQ ({lat},{lon}): {e}")
    return {}


def _aqi_category(aqi: Optional[float]) -> tuple[str, str]:
    """US AQI categories."""
    if aqi is None: return "Unknown", "#6b7280"
    if aqi <= 50:  return "Good",            "#10b981"
    if aqi <= 100: return "Moderate",        "#f59e0b"
    if aqi <= 150: return "Unhealthy (Sensitive)", "#f97316"
    if aqi <= 200: return "Unhealthy",       "#ef4444"
    if aqi <= 300: return "Very Unhealthy",  "#7c3aed"
    return "Hazardous", "#4c1d95"


def _pm25_to_aqi_label(pm25: float) -> tuple[str, str]:
    """Convert PM2.5 µg/m³ to AQI label (EPA breakpoints)."""
    if pm25 <= 12.0:  return "Good",            "#10b981"
    if pm25 <= 35.4:  return "Moderate",        "#f59e0b"
    if pm25 <= 55.4:  return "Unhealthy (Sensitive)", "#f97316"
    if pm25 <= 150.4: return "Unhealthy",       "#ef4444"
    if pm25 <= 250.4: return "Very Unhealthy",  "#7c3aed"
    return "Hazardous", "#4c1d95"
