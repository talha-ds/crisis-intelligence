"""Earthquake ingestor — USGS + EMSC (European). Both free, no key."""
from __future__ import annotations
import logging, math
from datetime import datetime, timezone
from typing import Optional
import httpx

log = logging.getLogger(__name__)

USGS_FEEDS = [
    "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_week.geojson",
    "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_week.geojson",
]
EMSC_URL = "https://www.seismicportal.eu/fdsnws/event/1/query?format=json&minmagnitude=2.5&limit=200&orderby=time"

async def fetch_earthquakes() -> list[dict]:
    events: dict[str,dict] = {}
    async with httpx.AsyncClient(timeout=20.0) as client:
        for url in USGS_FEEDS:
            try:
                r = await client.get(url); r.raise_for_status()
                for f in r.json().get("features",[]):
                    ev = _parse_usgs(f)
                    if ev: events[ev["source_id"]] = ev
            except Exception as e: log.warning(f"USGS {url}: {e}")
        try:
            r = await client.get(EMSC_URL); r.raise_for_status()
            for f in r.json().get("features",[]):
                ev = _parse_emsc(f)
                if ev and ev["source_id"] not in events: events[ev["source_id"]] = ev
        except Exception as e: log.warning(f"EMSC: {e}")
    log.info(f"Earthquakes: {len(events)}")
    return list(events.values())

def _parse_usgs(feat):
    try:
        p = feat["properties"]; c = feat["geometry"]["coordinates"]
        mag,lon,lat,dep = p.get("mag"),c[0],c[1],c[2] or 10
        if None in (mag,lat,lon) or mag<2.0: return None
        dt = datetime.fromtimestamp(p["time"]/1000,tz=timezone.utc)
        sc = _score(mag,dep); sev,col = _sev(sc)
        return {"source_id":feat.get("id",f"usgs_{lat:.3f}_{lon:.3f}"),"lat":round(lat,4),"lon":round(lon,4),
                "magnitude":round(mag,1),"depth_km":round(dep,1),"place":p.get("place","Unknown"),
                "occurred_at":dt.isoformat(),"severity":sev,"severity_color":col,"severity_score":round(sc,1),
                "tsunami_risk":mag>=7.0 and dep<=70,"mmi":_mmi(mag,dep),"felt":p.get("felt") or 0,
                "alert":p.get("alert") or "","status":p.get("status","automatic"),"url":p.get("url",""),"source_name":"USGS"}
    except: return None

def _parse_emsc(feat):
    try:
        p = feat.get("properties",{}); c = feat.get("geometry",{}).get("coordinates",[None,None,None])
        mag = p.get("mag") or p.get("magnitude"); lon,lat = c[0],c[1]; dep = c[2] or p.get("depth") or 10
        if None in (mag,lat,lon) or mag<2.0: return None
        try: dt = datetime.fromisoformat(str(p.get("time","")).replace("Z","+00:00"))
        except: dt = datetime.now(timezone.utc)
        sc = _score(mag,dep); sev,col = _sev(sc)
        return {"source_id":f"emsc_{feat.get('id',f'{lat:.3f}_{lon:.3f}')}","lat":round(lat,4),"lon":round(lon,4),
                "magnitude":round(mag,1),"depth_km":round(float(dep),1),"place":p.get("place") or p.get("flynn_region","Unknown"),
                "occurred_at":dt.isoformat(),"severity":sev,"severity_color":col,"severity_score":round(sc,1),
                "tsunami_risk":mag>=7.0 and float(dep)<=70,"mmi":_mmi(mag,float(dep)),
                "felt":0,"alert":"","status":"reviewed","url":"","source_name":"EMSC"}
    except: return None

def _score(mag,dep):
    return min(100., min(70,max(0,(mag-2)/7*70)) + max(0,(70-min(dep,70))/70*15) + (15 if mag>=7 else 8 if mag>=6 else 0))

def _sev(s):
    if s>=70: return "CRITICAL","#ef4444"
    if s>=38: return "HIGH","#f97316"
    if s>=22: return "MODERATE","#f59e0b"
    return "LOW","#10b981"

def _mmi(mag,dep):
    val = max(1,min(12,int(1.5*mag-dep*.003-1.4)))
    lbls = {1:"I Not felt",2:"II Weak",3:"III Weak",4:"IV Light",5:"V Moderate",
            6:"VI Strong",7:"VII Very Strong",8:"VIII Severe",9:"IX Violent",10:"X Extreme",11:"XI",12:"XII"}
    return lbls.get(val,f"MMI {val}")
