"""FastAPI v4 — REST + SSE + static + full filter support."""
from __future__ import annotations
import asyncio, json, logging, os
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv

from core.pipeline import run_pipeline
from core.state import state

load_dotenv()
logging.basicConfig(level=getattr(logging,os.getenv("LOG_LEVEL","INFO")),
    format="%(asctime)s %(levelname)-8s %(name)s — %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger(__name__)
INTERVAL = int(os.getenv("UPDATE_INTERVAL_MINUTES",10))


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Crisis Intelligence System v4 starting…")
    state.load_history()
    asyncio.create_task(_boot())
    sched = AsyncIOScheduler(timezone="UTC")
    sched.add_job(run_pipeline,"interval",minutes=INTERVAL,id="pipeline",max_instances=1,coalesce=True)
    sched.start()
    yield
    sched.shutdown()

async def _boot():
    await asyncio.sleep(1)
    await run_pipeline()

app = FastAPI(title="Crisis Intelligence System v4", version="4.0.0", lifespan=lifespan)
templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")

# ── HTML ───────────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def index(req: Request):
    mapbox_token = os.getenv("MAPBOX_TOKEN","")
    return templates.TemplateResponse("index.html", {"request":req,"mapbox_token":mapbox_token})

# ── Status / Summary ───────────────────────────────────────────────────────────
@app.get("/api/status")
async def api_status(): return state.status()

@app.get("/api/summary")
async def api_summary(): return state.summary()

# ── Events with filters ────────────────────────────────────────────────────────
@app.get("/api/events")
async def api_events(
    hazard:   str   = Query(None, description="Filter by hazard type"),
    severity: str   = Query(None, description="MIN severity: LOW|MODERATE|HIGH|CRITICAL"),
    search:   str   = Query(None, description="Search location name"),
    growing:  bool  = Query(None, description="Only growing fires"),
    anomalous:bool  = Query(None, description="Only anomalous fires"),
    sort:     str   = Query("severity", description="Sort: severity|recent|frp"),
    limit:    int   = Query(200, ge=1, le=500),
):
    from core.models import SEVERITY_RANK
    evs = state.events(hazard)

    # Severity filter
    if severity:
        min_rank = SEVERITY_RANK.get(severity.upper(), 0)
        evs = [e for e in evs if SEVERITY_RANK.get(e.get("severity","LOW"),0) >= min_rank]

    # Text search on location
    if search:
        s = search.lower()
        evs = [e for e in evs if s in (e.get("location",{}).get("name","") + " " + e.get("place","") + " " + e.get("area_desc","")).lower()]

    # Fire-specific filters
    if growing  is True:  evs = [e for e in evs if e.get("is_growing")]
    if anomalous is True: evs = [e for e in evs if e.get("is_anomalous")]

    # Sort
    if sort == "recent":
        evs = sorted(evs, key=lambda e: e.get("last_updated",""), reverse=True)
    elif sort == "frp":
        evs = sorted(evs, key=lambda e: e.get("total_frp",0), reverse=True)
    else:  # severity (default)
        evs = sorted(evs, key=lambda e: (SEVERITY_RANK.get(e.get("severity","LOW"),0), e.get("severity_score",0)), reverse=True)

    # Strip heavy payload for list view
    light = [{k:v for k,v in e.items() if k not in("detections","perimeter","spread_zones","track")} for e in evs[:limit]]
    return {"events":light,"count":len(light),"total":len(evs),"at":datetime.now(timezone.utc).isoformat()}

@app.get("/api/events/{eid}")
async def api_event(eid: str):
    ev = state.event(eid)
    if not ev: raise HTTPException(404, f"Event {eid} not found")
    return ev

# ── GeoJSON ────────────────────────────────────────────────────────────────────
@app.get("/api/geojson")
async def api_geojson(hazard: str = None):
    evs = state.events(hazard)
    features = []
    for e in evs:
        props = {k:v for k,v in e.items() if k not in("detections","perimeter","spread_zones","track") and not isinstance(v,(dict,list))}
        props["loc_name"]  = e.get("location",{}).get("name","")
        props["summary"]   = (e.get("explanation",{}) or {}).get("summary","")[:180]
        props["tags"]      = ",".join((e.get("explanation",{}) or {}).get("tags",[]))
        props["aqi_label"] = (e.get("air_quality",{}) or {}).get("aqi_label","")
        props["pm25"]      = (e.get("air_quality",{}) or {}).get("pm2_5")
        features.append({"type":"Feature","geometry":{"type":"Point","coordinates":[e.get("centroid_lon",e.get("lon",0)),e.get("centroid_lat",e.get("lat",0))]},"properties":props})
    return {"type":"FeatureCollection","features":features}

# ── Geometry layers ────────────────────────────────────────────────────────────
@app.get("/api/perimeters")
async def api_perimeters():
    feats=[]
    for e in state.events("fire"):
        p=e.get("perimeter")
        if p:
            pf=dict(p); pf.setdefault("properties",{})
            pf["properties"].update({"event_id":e.get("event_id"),"severity_color":e.get("severity_color"),"severity_score":e.get("severity_score"),"total_frp":e.get("total_frp")})
            feats.append(pf)
    return {"type":"FeatureCollection","features":feats}

@app.get("/api/spread/{eid}")
async def api_spread(eid: str):
    ev=state.event(eid)
    if not ev: raise HTTPException(404)
    sz=ev.get("spread_zones")
    if not sz: raise HTTPException(404,"No spread forecast for this event")
    return sz

@app.get("/api/tracks")
async def api_tracks():
    return {"type":"FeatureCollection","features":[e["track"] for e in state.events("hurricane") if e.get("track")]}

# ── SSE ────────────────────────────────────────────────────────────────────────
@app.get("/api/stream")
async def api_stream(req: Request):
    async def gen():
        prev=-1
        while True:
            if await req.is_disconnected(): break
            st=state.status(); cur=st.get("run_count",0)
            if cur!=prev:
                prev=cur; yield f"data: {json.dumps(state.summary())}\n\n"
            await asyncio.sleep(5)
    return StreamingResponse(gen(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})

# ── Actions ────────────────────────────────────────────────────────────────────
@app.post("/api/refresh")
async def api_refresh():
    if state.is_pipeline_running:
        return {"ok":False,"message":"Pipeline already running","at":datetime.now(timezone.utc).isoformat()}
    asyncio.create_task(run_pipeline())
    return {"ok":True,"message":"Refresh triggered","at":datetime.now(timezone.utc).isoformat()}

# ── Data export ────────────────────────────────────────────────────────────────
@app.get("/api/export/csv")
async def api_export_csv(hazard: str = None):
    """Export current events as CSV."""
    import io, csv
    evs = state.events(hazard)
    buf = io.StringIO()
    fields = ["event_id","hazard_type","severity","severity_score","centroid_lat","centroid_lon",
              "first_detected","last_updated","source_name","pop_10km","pop_50km"]
    # Add type-specific fields
    extra_fields = {"fire":["total_frp","detection_count","area_km2","is_growing","is_anomalous"],
                    "earthquake":["magnitude","depth_km","place","tsunami_risk"],
                    "flood":["event_type","is_flash","area_desc","urgency"],
                    "hurricane":["name","category","max_wind_kt","basin"],
                    "volcano":["name","alert_level","activity"]}.get(hazard,[])
    all_fields = fields + extra_fields + ["location_name","summary"]
    w = csv.DictWriter(buf, fieldnames=all_fields, extrasaction="ignore")
    w.writeheader()
    for e in evs:
        row = {k:e.get(k,"") for k in fields+extra_fields}
        row["location_name"] = e.get("location",{}).get("name","")
        row["summary"] = (e.get("explanation",{}) or {}).get("summary","")[:200]
        w.writerow(row)
    from fastapi.responses import Response
    return Response(content=buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition":f"attachment; filename=crisis_intel_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"})

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api.app:app",host="0.0.0.0",port=int(os.getenv("PORT",8000)),reload=False)
