"""
Multi-hazard pipeline v4
- Running-lock prevents concurrent executions
- All 9 hazard types fetched concurrently
- Graceful per-stage failure handling
- AQ enrichment for fire/volcano events
- Population exposure top-20
- Spread forecast after weather enrichment
- Full intelligence assessment all types
"""
from __future__ import annotations
import asyncio, logging, os
from datetime import datetime, timezone

from core.ingestors.fires        import fetch_fires
from core.ingestors.earthquakes  import fetch_earthquakes
from core.ingestors.floods       import fetch_floods
from core.ingestors.hurricanes   import fetch_hurricanes
from core.ingestors.volcanoes    import fetch_volcanoes
from core.ingestors.space_weather import fetch_space_weather
from core.ingestors.drought      import fetch_drought, fetch_disease_outbreaks, fetch_copernicus_activations
from core.processors.fires       import process_fires, compute_spread
from core.processors.enrichment  import enrich_all, get_population, analyse
from core.state import state

log = logging.getLogger(__name__)


async def run_pipeline():
    # ── Running-lock ─────────────────────────────────────────────────────────
    if state.is_pipeline_running:
        log.warning("Pipeline already running — skipping")
        return
    state.set_pipeline_running(True)
    t0 = datetime.now(timezone.utc)
    log.info("━━━ Pipeline v4 start ━━━")

    try:
        await _execute(t0)
    except Exception as e:
        log.error(f"Pipeline fatal error: {e}", exc_info=True)
    finally:
        state.set_pipeline_running(False)


async def _execute(t0):
    firms_key  = os.getenv("NASA_FIRMS_API_KEY","")
    oaq_key    = os.getenv("OPENAQ_API_KEY","")
    is_demo    = not firms_key or firms_key=="your_firms_key_here"

    # ── 1. Fetch all sources concurrently ─────────────────────────────────────
    results = await asyncio.gather(
        _safe("fires",      fetch_fires(firms_key)),
        _safe("earthquakes",fetch_earthquakes()),
        _safe("floods",     fetch_floods()),
        _safe("hurricanes", fetch_hurricanes()),
        _safe("volcanoes",  fetch_volcanoes())   if os.getenv("ENABLE_VOLCANOES","true").lower()=="true"  else _noop([]),
        _safe("space_wx",   fetch_space_weather()) if os.getenv("ENABLE_SPACE_WEATHER","true").lower()=="true" else _noop([]),
        _safe("drought",    fetch_drought())     if os.getenv("ENABLE_DROUGHT","true").lower()=="true"    else _noop([]),
        _safe("disease",    fetch_disease_outbreaks()) if os.getenv("ENABLE_DISEASE","true").lower()=="true" else _noop([]),
        _safe("copernicus", fetch_copernicus_activations()),
    )
    fire_df, eq_l, fl_l, hu_l, vc_l, sw_l, dr_l, ds_l, cems_l = results

    all_events: list[dict] = []

    # ── 2. Process fires ──────────────────────────────────────────────────────
    if fire_df is not None and not fire_df.empty:
        hist  = state.history()
        fevs  = process_fires(fire_df, hist)
        all_events.extend(fevs)
        log.info(f"Fires: {len(fevs)} clusters")

    # ── 3. Normalise all other hazards ────────────────────────────────────────
    for eq in (eq_l or []):  all_events.append(_norm_eq(eq))
    for fl in (fl_l or []):  all_events.append(_norm_fl(fl))
    for hu in (hu_l or []):  all_events.append(_norm_hu(hu))
    for vc in (vc_l or []):  all_events.append(_norm_vc(vc))
    for sw in (sw_l or []):  all_events.append(_norm_sw(sw))
    for dr in (dr_l or []):  all_events.append(_norm_dr(dr))
    for ds in (ds_l or []):  all_events.append(_norm_ds(ds))
    # Copernicus activations — validate and add only if meaningful
    for cm in (cems_l or []):
        ev = _norm_cems(cm)
        if ev: all_events.append(ev)

    if not all_events:
        log.warning("No events from any source")
        state.update([], is_demo=is_demo, elapsed=_elapsed(t0))
        return

    log.info(f"Total events before enrichment: {len(all_events)}")

    # ── 4. Weather + geocoding ────────────────────────────────────────────────
    all_events = await enrich_all(all_events)

    # ── 5. Population exposure ────────────────────────────────────────────────
    if os.getenv("ENABLE_POPULATION","true").lower()=="true":
        pop_tasks = []
        for ev in all_events[:20]:
            lat = ev.get("centroid_lat", ev.get("lat",0))
            lon = ev.get("centroid_lon", ev.get("lon",0))
            pop_tasks.append(get_population(lat, lon))
        pop_res = await asyncio.gather(*pop_tasks, return_exceptions=True)
        for i, ev in enumerate(all_events[:20]):
            if i < len(pop_res) and not isinstance(pop_res[i], Exception):
                ev.update(pop_res[i])

    # ── 6. Spread forecast (fires, after weather available) ───────────────────
    if os.getenv("ENABLE_SPREAD_FORECAST","true").lower()=="true":
        for ev in all_events:
            if ev.get("hazard_type")=="fire" and ev.get("weather"):
                ev["spread_zones"] = compute_spread(
                    ev["centroid_lat"], ev["centroid_lon"],
                    ev.get("area_km2",10), ev["weather"], ev.get("is_anomalous",False))

    # ── 7. Intelligence assessments ───────────────────────────────────────────
    for ev in all_events:
        ev["explanation"] = analyse(ev)

    # ── 8. Sort by severity + recency ─────────────────────────────────────────
    from core.models import SEVERITY_RANK
    all_events.sort(key=lambda e: (
        SEVERITY_RANK.get(e.get("severity","LOW"),0),
        e.get("severity_score",0)
    ), reverse=True)

    # ── 9. Store ──────────────────────────────────────────────────────────────
    elapsed = _elapsed(t0)
    state.update(all_events, is_demo=is_demo, elapsed=elapsed)
    log.info(f"━━━ Pipeline complete: {len(all_events)} events in {elapsed:.1f}s ━━━")


# ── Helpers ────────────────────────────────────────────────────────────────────

async def _safe(name, coro):
    try: return await coro
    except Exception as e:
        log.error(f"Fetch '{name}': {e}")
        import pandas as pd
        return pd.DataFrame() if name=="fires" else []

async def _noop(val): return val

def _elapsed(t0):
    return (datetime.now(timezone.utc)-t0).total_seconds()


# ── Normalisers ────────────────────────────────────────────────────────────────

def _now(): return datetime.now(timezone.utc).isoformat()

def _norm_eq(eq):
    return {**_base(f"eq_{eq.get('source_id','')}","earthquake",eq.get("lat",0),eq.get("lon",0),eq),
            "magnitude":eq.get("magnitude"),"depth_km":eq.get("depth_km"),"place":eq.get("place",""),
            "tsunami_risk":eq.get("tsunami_risk",False),"mmi":eq.get("mmi",""),
            "felt":eq.get("felt",0),"alert":eq.get("alert",""),"status":eq.get("status","automatic"),"source_url":eq.get("url","")}

def _norm_fl(fl):
    return {**_base(f"fl_{fl.get('source_id','')}","flood",fl.get("lat",0),fl.get("lon",0),fl),
            "event_type":fl.get("event_type","Flood"),"is_flash":fl.get("is_flash",False),
            "area_desc":fl.get("area_desc",""),"headline":fl.get("headline",""),
            "description":fl.get("description",""),"urgency":fl.get("urgency",""),"certainty":fl.get("certainty",""),
            "onset":fl.get("onset",""),"expires":fl.get("expires","")}

def _norm_hu(hu):
    pts=hu.get("track_points",[])
    track=None
    if pts:
        coords=[[p["lon"],p["lat"]] for p in pts if "lon" in p and "lat" in p]
        if coords: track={"type":"Feature","geometry":{"type":"LineString","coordinates":coords},"properties":{"waypoints":pts,"name":hu.get("name","")}}
    return {**_base(f"hu_{hu.get('source_id','')}","hurricane",hu.get("lat",0),hu.get("lon",0),hu),
            "name":hu.get("name",""),"category":hu.get("category","TS"),
            "max_wind_kt":hu.get("max_wind_kt"),"max_wind_mph":hu.get("max_wind_mph"),
            "pressure_mb":hu.get("pressure_mb"),"basin":hu.get("basin",""),"track_points":pts,"track":track}

def _norm_vc(vc):
    return {**_base(f"vc_{vc.get('source_id','')}","volcano",vc.get("lat",0),vc.get("lon",0),vc),
            "name":vc.get("name",""),"alert_level":vc.get("alert_level","Yellow"),
            "activity":vc.get("activity",""),"vei":vc.get("vei"),"elevation_m":vc.get("elevation_m"),
            "location_str":vc.get("location","")}

def _norm_sw(sw):
    return {**_base(f"sw_{sw.get('source_id','')}","space_weather",0,0,sw),
            "event_type":sw.get("event_type","Geomagnetic Storm"),"g_scale":sw.get("g_scale",""),
            "headline":sw.get("headline",""),"description":sw.get("description",""),
            "kp_index":sw.get("kp_index"),"is_global":True,"issued_at":sw.get("issued_at","")}

def _norm_dr(dr):
    return {**_base(f"dr_{dr.get('source_id','')}","drought",dr.get("lat",0),dr.get("lon",0),dr),
            "drought_cat":dr.get("drought_cat","D2"),"drought_label":dr.get("drought_label","Drought"),
            "state":dr.get("state",""),"area_desc":dr.get("area_desc","")}

def _norm_ds(ds):
    return {**_base(f"ds_{ds.get('source_id','')}","disease",ds.get("lat",0),ds.get("lon",0),ds),
            "disease_name":ds.get("disease_name","Disease Outbreak"),"country":ds.get("country",""),
            "headline":ds.get("headline",""),"description":ds.get("description",""),
            "source_url":ds.get("source_url",""),"published_at":ds.get("published_at","")}

def _norm_cems(cm):
    lat=cm.get("lat",0); lon=cm.get("lon",0)
    if lat==0 and lon==0: return None
    return {**_base(f"cems_{cm.get('source_id','')}","flood",lat,lon,cm),
            "headline":cm.get("title",""),"description":cm.get("description",""),
            "country":cm.get("country",""),"source_url":cm.get("source_url",""),
            "activated_at":cm.get("activated_at","")}

def _base(eid, hazard, lat, lon, src):
    return {
        "event_id":      eid, "hazard_type": hazard,
        "centroid_lat":  round(float(lat),5), "centroid_lon": round(float(lon),5),
        "severity":      src.get("severity","MODERATE"),
        "severity_score":float(src.get("severity_score",35)),
        "severity_color":src.get("severity_color","#f59e0b"),
        "first_detected":src.get("occurred_at",src.get("onset",_now())),
        "last_updated":  _now(), "source_name": src.get("source_name",""),
        "is_live":       True, "location":{}, "weather":{}, "air_quality":{}, "explanation":{},
        "pop_10km":None, "pop_50km":None, "pop_source":"",
        "perimeter":None, "spread_zones":None, "track":None, "detections":[],
    }
