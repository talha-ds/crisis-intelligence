"""Hurricane ingestor — NOAA NHC + GDACS + JTWC. All free, no key."""
from __future__ import annotations
import logging, re, xml.etree.ElementTree as ET
from datetime import datetime, timezone
import httpx

log = logging.getLogger(__name__)
NHC_URL  = "https://www.nhc.noaa.gov/CurrentStorms.json"
GDACS_TC = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH?eventlist=TC&alertlevel=Green,Orange,Red&limit=30"
JTWC_URL = "https://www.metoc.navy.mil/jtwc/rss/jtwc.rss"
_SAFFIR  = {"TD":(15,"#94a3b8"),"TS":(30,"#0ea5e9"),"1":(45,"#10b981"),"2":(58,"#f59e0b"),"3":(72,"#f97316"),"4":(85,"#ef4444"),"5":(95,"#7c3aed")}

async def fetch_hurricanes() -> list[dict]:
    storms: dict[str,dict] = {}
    async with httpx.AsyncClient(timeout=20.0) as client:
        try:
            r = await client.get(NHC_URL); r.raise_for_status()
            for meta in r.json().get("activeStorms",[]):
                s = await _nhc_detail(client, meta.get("id",""))
                if s: storms[s["source_id"]] = s
        except Exception as e: log.warning(f"NHC: {e}")
        try:
            r = await client.get(GDACS_TC, headers={"Accept":"application/json"}); r.raise_for_status()
            for feat in (r.json().get("features") or r.json().get("items") or []):
                s = _parse_gdacs(feat)
                if s and s["source_id"] not in storms: storms[s["source_id"]] = s
        except Exception as e: log.warning(f"GDACS TC: {e}")
        try:
            r = await client.get(JTWC_URL, timeout=12.0); r.raise_for_status()
            for s in _parse_jtwc(r.text):
                if s["source_id"] not in storms: storms[s["source_id"]] = s
        except Exception as e: log.warning(f"JTWC: {e}")
    log.info(f"Tropical cyclones: {len(storms)}")
    return list(storms.values())

async def _nhc_detail(client, sid):
    try:
        r = await client.get(f"https://www.nhc.noaa.gov/json/ATCF_{sid}_latest.json", timeout=10.)
        if r.status_code!=200: return None
        d=r.json(); cur=d.get("currentAdvisory",{})
        cat=str(cur.get("category","TS")); lat=float(cur.get("lat",0)); lon=float(cur.get("lon",0))
        wkt=float(cur.get("maxWinds",35)); score,col=_wind_score(wkt)
        track=[{"lat":float(p.get("lat",0)),"lon":float(p.get("lon",0)),"tau":int(p.get("tau",0)),"wind_kt":float(p.get("maxWinds",wkt))}
               for p in d.get("forecastTrack",[]) if p.get("lat") and p.get("lon")]
        return {"source_id":f"nhc_{sid}","name":d.get("stormName",sid),"category":cat,"lat":round(lat,3),"lon":round(lon,3),
                "max_wind_kt":int(wkt),"max_wind_mph":int(wkt*1.15078),"pressure_mb":cur.get("minPressure"),
                "severity":_score_sev(score),"severity_color":col,"severity_score":float(score),
                "basin":"Atlantic / East Pacific","source_name":"NOAA NHC","track_points":track}
    except Exception as e: log.debug(f"NHC {sid}: {e}"); return None

def _parse_gdacs(feat):
    try:
        p=feat.get("properties") or feat; g=feat.get("geometry",{})
        lat=lon=None
        if g.get("type")=="Point": lon,lat=g["coordinates"][:2]
        else: lat=float(p.get("latitude") or 0); lon=float(p.get("longitude") or 0)
        if not lat or not lon: return None
        wkt=float(p.get("maxwind") or p.get("wind") or 50)
        score,col=_wind_score(wkt); name=str(p.get("eventname") or p.get("name") or "Tropical Cyclone")
        return {"source_id":f"gdacs_tc_{p.get('eventid',abs(hash(name))%99999)}","name":name,"category":_wind_cat(wkt),
                "lat":round(float(lat),3),"lon":round(float(lon),3),"max_wind_kt":int(wkt),"max_wind_mph":int(wkt*1.15078),
                "pressure_mb":p.get("minpressure"),"severity":_score_sev(score),"severity_color":col,"severity_score":float(score),
                "basin":"Global (GDACS)","source_name":"GDACS","track_points":[]}
    except: return None

def _parse_jtwc(xml_text):
    storms=[]
    try:
        root=ET.fromstring(xml_text); ns={"georss":"http://www.georss.org/georss"}
        for item in root.findall(".//item"):
            title=item.findtext("title",""); pt=item.findtext("georss:point","",ns)
            if not pt or "Tropical" not in title: continue
            try: lat_s,lon_s=pt.split(); lat,lon=float(lat_s),float(lon_s)
            except: continue
            wkt=_extract_wind(item.findtext("description",""))
            score,col=_wind_score(wkt); name=title.split("—")[0].strip()[:40] if "—" in title else title[:40]
            storms.append({"source_id":f"jtwc_{abs(hash(title))%99999}","name":name,"category":_wind_cat(wkt),
                           "lat":round(lat,3),"lon":round(lon,3),"max_wind_kt":int(wkt),"max_wind_mph":int(wkt*1.15078),
                           "pressure_mb":None,"severity":_score_sev(score),"severity_color":col,"severity_score":float(score),
                           "basin":"W. Pacific / Indian Ocean","source_name":"US Navy JTWC","track_points":[]})
    except Exception as e: log.debug(f"JTWC parse: {e}")
    return storms

def _extract_wind(text):
    m=re.search(r"(\d{2,3})\s*(?:kt|knot)",text,re.I); return float(m.group(1)) if m else 35.
def _wind_cat(kt):
    if kt<34: return "TD"
    if kt<64: return "TS"
    if kt<83: return "1"
    if kt<96: return "2"
    if kt<113: return "3"
    if kt<137: return "4"
    return "5"
def _wind_score(kt): cat=_wind_cat(kt); s,c=_SAFFIR.get(cat,(15,"#94a3b8")); return float(s),c
def _score_sev(s):
    if s>=72: return "CRITICAL"
    if s>=50: return "HIGH"
    if s>=30: return "MODERATE"
    return "LOW"
