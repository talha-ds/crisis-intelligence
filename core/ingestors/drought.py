"""
Drought + Disease + Copernicus ingestors
Fixes: WHO 404 (new URL), Copernicus 301 (follow redirects), add timeout guards
"""
from __future__ import annotations
import logging, xml.etree.ElementTree as ET
from datetime import datetime, timezone
import httpx

log = logging.getLogger(__name__)

# US Drought Monitor - reliable, free weekly GeoJSON
DROUGHT_URL = "https://droughtmonitor.unl.edu/data/json/usdm_current.json"

# WHO Disease Outbreak News - correct 2025 URL
WHO_RSS = "https://www.who.int/feeds/entity/csr/don/en/rss.xml"
# Backup WHO URL
WHO_RSS2 = "https://www.who.int/rss-feeds/disease-outbreaks.xml"

# Copernicus EMS - with trailing slash (fixes 301)
CEMS_URL = "https://emergency.copernicus.eu/mapping/activations-rapid/feed/"


async def fetch_drought() -> list[dict]:
    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            r = await client.get(DROUGHT_URL)
            r.raise_for_status()
            data = r.json()

        events = []
        features = data.get("features") or []
        for feat in features:
            p   = feat.get("properties", {})
            cat = str(p.get("DM") or p.get("category") or "D0")
            if cat not in ("D2", "D3", "D4"):
                continue
            state = p.get("StateName") or p.get("state", "")
            geo   = feat.get("geometry", {})
            lat, lon = _poly_centroid(geo)
            if lat is None:
                continue
            sev   = "CRITICAL" if cat=="D4" else "HIGH" if cat=="D3" else "MODERATE"
            score = {"D4":82,"D3":65,"D2":45}.get(cat, 35)
            label = {"D0":"Abnormally Dry","D1":"Moderate Drought","D2":"Severe Drought",
                     "D3":"Extreme Drought","D4":"Exceptional Drought"}.get(cat,"Drought")
            events.append({
                "source_id":    f"drought_{state}_{cat}_{abs(hash(f'{lat:.2f}_{lon:.2f}'))%9999:04d}",
                "lat":          round(lat, 4),
                "lon":          round(lon, 4),
                "drought_cat":  cat,
                "drought_label":label,
                "state":        state,
                "area_desc":    f"{label} — {state}",
                "severity":     sev,
                "severity_color": {"CRITICAL":"#ef4444","HIGH":"#f97316","MODERATE":"#f59e0b"}.get(sev,"#f59e0b"),
                "severity_score": float(score),
                "source_name":  "US Drought Monitor",
                "headline":     f"{label} conditions in {state}",
            })
        log.info(f"Drought Monitor: {len(events)} D2+ zones")
        return events[:25]
    except Exception as e:
        log.warning(f"Drought Monitor: {e}")
        return []


async def fetch_disease_outbreaks() -> list[dict]:
    """WHO Disease Outbreak News - try multiple URLs."""
    for url in [WHO_RSS, WHO_RSS2]:
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                r = await client.get(url, headers={"User-Agent":"CrisisIntelV4/1.0"})
                if r.status_code != 200:
                    continue
                root = ET.fromstring(r.text)

            events = []
            outbreak_kws = ["outbreak","disease","virus","epidemic","cholera","ebola",
                            "mpox","dengue","plague","yellow fever","measles","typhoid"]
            for item in root.findall(".//item")[:20]:
                title = item.findtext("title","")
                desc  = (item.findtext("description","") or item.findtext("summary","") or "")
                link  = item.findtext("link","")
                date  = item.findtext("pubDate","")

                if not any(kw in title.lower() or kw in desc.lower() for kw in outbreak_kws):
                    continue

                lat, lon, country = _extract_location(title + " " + desc)
                events.append({
                    "source_id":   f"who_{abs(hash(title))%99999:05d}",
                    "lat":         lat, "lon": lon,
                    "disease_name":_extract_disease(title),
                    "country":     country,
                    "headline":    title[:150],
                    "description": desc[:400],
                    "severity":    "HIGH",
                    "severity_color":"#ec4899",
                    "severity_score":55.0,
                    "source_name": "WHO",
                    "source_url":  link,
                    "published_at":date,
                })
            log.info(f"WHO outbreaks: {len(events)} from {url}")
            return events[:10]
        except Exception as e:
            log.warning(f"WHO RSS {url}: {e}")

    log.warning("WHO: all URLs failed")
    return []


async def fetch_copernicus_activations() -> list[dict]:
    """Copernicus EMS - with redirect following."""
    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            r = await client.get(CEMS_URL, headers={"User-Agent":"CrisisIntelV4/1.0"})
            r.raise_for_status()
            root = ET.fromstring(r.text)

        events = []
        for item in root.findall(".//item")[:12]:
            title = item.findtext("title","")
            desc  = item.findtext("description","") or ""
            link  = item.findtext("link","")
            date  = item.findtext("pubDate","")

            lat, lon, country = _extract_location(title + " " + desc)
            hazard = _classify_cems(title + desc)

            events.append({
                "source_id":   f"cems_{abs(hash(title))%99999:05d}",
                "lat":         lat, "lon": lon,
                "title":       title[:120],
                "description": desc[:300],
                "hazard_hint": hazard,
                "country":     country,
                "severity":    "HIGH",
                "severity_color":"#f97316",
                "severity_score":60.0,
                "source_name": "Copernicus EMS",
                "source_url":  link,
                "activated_at":date,
            })
        log.info(f"Copernicus EMS: {len(events)}")
        return events[:8]
    except Exception as e:
        log.warning(f"Copernicus EMS: {e}")
        return []


# ── Helpers ─────────────────────────────────────────────────────

_COUNTRY_LOCS = {
    "afghanistan":(33.9,67.7),"angola":(-11.2,17.9),"bangladesh":(23.7,90.4),
    "brazil":(-14.2,-51.9),"cameroon":(3.8,11.5),"chad":(15.5,18.7),
    "china":(35.9,104.2),"colombia":(4.6,-74.3),"congo":(0.2,25.5),
    "dr congo":(-4.0,21.8),"ethiopia":(9.1,40.5),"guinea":(11.0,-10.9),
    "haiti":(18.9,-72.3),"india":(20.6,79.0),"indonesia":(-0.8,113.9),
    "iraq":(33.2,43.7),"kenya":(0.0,37.9),"madagascar":(-18.8,46.9),
    "mali":(17.6,-2.0),"mozambique":(-18.7,35.5),"myanmar":(16.9,96.2),
    "nepal":(28.4,84.1),"niger":(17.6,8.1),"nigeria":(9.1,8.7),
    "pakistan":(30.4,69.3),"peru":(-9.2,-75.0),"philippines":(12.9,121.8),
    "somalia":(5.2,46.2),"south sudan":(7.9,30.2),"sudan":(12.9,30.2),
    "syria":(35.0,38.0),"thailand":(15.9,101.0),"uganda":(1.4,32.3),
    "ukraine":(49.0,32.0),"venezuela":(6.4,-66.6),"vietnam":(14.1,108.3),
    "yemen":(15.6,48.5),"zambia":(-13.1,27.8),"zimbabwe":(-19.0,29.8),
}

def _extract_location(text):
    t = text.lower()
    for country, (lat,lon) in _COUNTRY_LOCS.items():
        if country in t:
            return lat, lon, country.title()
    return 0.0, 0.0, "Global"

def _extract_disease(title):
    diseases = ["Ebola","Mpox","Cholera","Dengue","Yellow Fever","Measles",
                "Plague","Marburg","COVID","Influenza","Hepatitis","Meningitis","Typhoid"]
    for d in diseases:
        if d.lower() in title.lower():
            return d
    return "Disease Outbreak"

def _classify_cems(text):
    t = text.lower()
    if any(w in t for w in ["flood","inundation"]): return "flood"
    if any(w in t for w in ["fire","wildfire"]): return "fire"
    if any(w in t for w in ["earthquake","seismic"]): return "earthquake"
    if any(w in t for w in ["cyclone","hurricane","typhoon"]): return "hurricane"
    return "other"

def _poly_centroid(geo):
    try:
        if geo.get("type") == "Polygon":
            coords = geo["coordinates"][0]
            return (sum(c[1] for c in coords)/len(coords),
                    sum(c[0] for c in coords)/len(coords))
        if geo.get("type") == "MultiPolygon":
            all_c = [c for ring in geo["coordinates"] for c in ring[0]]
            return (sum(c[1] for c in all_c)/len(all_c),
                    sum(c[0] for c in all_c)/len(all_c))
    except:
        pass
    return None, None
