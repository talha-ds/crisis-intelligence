"""Fire processor: DBSCAN → severity → alpha perimeter → spread forecast."""
from __future__ import annotations
import logging, math
from datetime import datetime, timezone
from typing import Optional
import numpy as np, pandas as pd
from sklearn.cluster import DBSCAN

log = logging.getLogger(__name__)
EARTH_R = 6371.0; CLUST_KM = 15.0; MIN_PTS = 2

def process_fires(df: pd.DataFrame, history: list[dict]) -> list[dict]:
    if df.empty: return []
    coords = np.radians(df[["latitude","longitude"]].values)
    labels = DBSCAN(eps=CLUST_KM/EARTH_R, min_samples=MIN_PTS, algorithm="ball_tree", metric="haversine").fit_predict(coords)
    df = df.copy(); df["_cl"] = labels
    nxt = int(df["_cl"].max())+1
    for idx in df[(df["_cl"]==-1)&(df["frp"]>25)].index: df.at[idx,"_cl"]=nxt; nxt+=1
    events = []
    for lbl in sorted(df["_cl"].unique()):
        if lbl<0: continue
        ev = _build(df[df["_cl"]==lbl], history)
        if ev: events.append(ev)
    events.sort(key=lambda e: e["severity_score"], reverse=True)
    log.info(f"Fire processor: {len(df)} det → {len(events)} events")
    return events

def _build(g, history):
    try:
        lat=float(g["latitude"].mean()); lon=float(g["longitude"].mean())
        frp=float(g["frp"].sum()); brig=float(g["brightness"].max())
        conf=float(g["conf_pct"].mean()); cnt=len(g)
        first=g["acquired_at"].min(); last=g["acquired_at"].max()
        if pd.isna(first): first=datetime.now(timezone.utc)
        if pd.isna(last):  last =datetime.now(timezone.utc)
        if hasattr(first,"tz_localize") and first.tzinfo is None: first=first.tz_localize("UTC")
        if hasattr(last,"tz_localize")  and last.tzinfo  is None: last =last.tz_localize("UTC")
        lat_km=(g["latitude"].max()-g["latitude"].min())*111
        lon_km=(g["longitude"].max()-g["longitude"].min())*111*abs(math.cos(math.radians(lat)))
        area=max(0.5,lat_km*lon_km)
        score=_sev_score(frp,cnt,brig,conf)
        rate,grow,anom=_growth(lat,lon,frp,history)
        if anom: score=min(100,score*1.25)
        sev,col=_sev(score)
        srcs=list(g["data_src"].unique()) if "data_src" in g.columns else ["VIIRS SNPP"]
        # Stable event ID based on geographic 0.25° grid cell + day
        cell_lat=round(lat*4)/4; cell_lon=round(lon*4)/4
        day=last.strftime("%Y%m%d") if hasattr(last,"strftime") else "today"
        event_id=f"fire_{abs(hash(f'{cell_lat:.2f}_{cell_lon:.2f}_{day}'))%100000:05d}"
        return {
            "event_id":      event_id,"hazard_type":"fire",
            "centroid_lat":  round(lat,5),"centroid_lon": round(lon,5),
            "severity":      sev,"severity_score":round(score,1),"severity_color":col,
            "first_detected":first.isoformat() if hasattr(first,"isoformat") else str(first),
            "last_updated":  last.isoformat()  if hasattr(last,"isoformat")  else str(last),
            "detection_count":cnt,"total_frp":round(frp,1),"max_brightness":round(brig,1),
            "avg_confidence":round(conf,1),"area_km2":round(area,1),
            "growth_rate":   round(rate,2),"is_growing":grow,"is_anomalous":anom,
            "data_sources":  srcs,"perimeter":_perimeter(g),"spread_zones":None,"track":None,
            "detections":    _sample(g),"location":{},"weather":{},"air_quality":{},"explanation":{},
            "pop_10km":None,"pop_50km":None,"pop_source":"","source_name":" + ".join(srcs),"source_url":"","is_live":True,
        }
    except Exception as e: log.error(f"Fire build: {e}",exc_info=True); return None

def _sev_score(frp,cnt,brig,conf):
    return (min(60,math.log1p(frp)/math.log1p(500)*60)+min(20,math.log1p(cnt)/math.log1p(50)*20)+
            min(10,max(0,(brig-300)/100*10))+conf/100*10)

def _sev(s):
    if s>=75: return "CRITICAL","#ef4444"
    if s>=50: return "HIGH","#f97316"
    if s>=25: return "MODERATE","#f59e0b"
    return "LOW","#10b981"

def _growth(lat,lon,frp,history):
    if not history: return 0.,False,False
    nearby=[h for h in history if _hd(lat,lon,h.get("lat",0),h.get("lon",0))<25]
    if not nearby: return 0.,False,False
    nearby.sort(key=lambda x:x.get("ts",""),reverse=True); prev=nearby[0]
    try:
        pd_=datetime.fromisoformat(str(prev.get("ts","")).replace("Z","+00:00"))
        if pd_.tzinfo is None: pd_=pd_.replace(tzinfo=timezone.utc)
        hrs=max(.1,(datetime.now(timezone.utc)-pd_).total_seconds()/3600)
        rate=(frp-prev.get("frp",frp))/hrs
        return rate,rate>5,rate>50
    except: return 0.,False,False

def _hd(la1,lo1,la2,lo2):
    r=EARTH_R; a=math.sin(math.radians((la2-la1)/2))**2+math.cos(math.radians(la1))*math.cos(math.radians(la2))*math.sin(math.radians((lo2-lo1)/2))**2
    return 2*r*math.asin(math.sqrt(max(0,a)))

def _perimeter(g):
    pts=g[["longitude","latitude"]].values; n=len(pts)
    if n<3: return _circle(float(pts[0][1]),float(pts[0][0])) if n else None
    try:
        import alphashape; from shapely.geometry import mapping,MultiPolygon
        shape=alphashape.alphashape(pts.tolist(),.008)
        if shape and not shape.is_empty:
            if isinstance(shape,MultiPolygon): shape=max(shape.geoms,key=lambda g:g.area)
            return {"type":"Feature","geometry":mapping(shape.simplify(.005,True)),"properties":{}}
    except: pass
    try:
        from scipy.spatial import ConvexHull; hull=ConvexHull(pts)
        v=pts[hull.vertices].tolist(); v.append(v[0])
        return {"type":"Feature","geometry":{"type":"Polygon","coordinates":[v]},"properties":{}}
    except: return None

def _circle(lat,lon,r=.08):
    n=24; c=[[lon+r*math.cos(2*math.pi*i/n),lat+r*math.sin(2*math.pi*i/n)] for i in range(n)]; c.append(c[0])
    return {"type":"Feature","geometry":{"type":"Polygon","coordinates":[c]},"properties":{}}

def _sample(g):
    return [{"lat":round(float(r["latitude"]),5),"lon":round(float(r["longitude"]),5),
             "frp":round(float(r.get("frp",0)),1),"brightness":round(float(r.get("brightness",300)),1),
             "conf":round(float(r.get("conf_pct",60)),0),
             "at":r["acquired_at"].isoformat() if hasattr(r["acquired_at"],"isoformat") else str(r["acquired_at"]),
             "src":str(r.get("data_src","VIIRS"))} for _,r in g.head(30).iterrows()]

def compute_spread(lat,lon,area,wx,anom):
    wnd=wx.get("wind_speed_kmh") or 15; wdr=wx.get("wind_direction_deg") or 0
    hum=wx.get("humidity_pct") or 50;  tmp=wx.get("temperature_c") or 25
    rate=min(0.3*(1+(wnd/40)**1.5)*max(.3,1-hum/100)*(1+max(0,(tmp-20)/30))*(1.8 if anom else 1.),8.)
    fire_dir=math.radians((wdr+180)%360); r0=math.sqrt(area/math.pi)
    feats=[]
    for hrs,lbl in [(6,"6h"),(12,"12h"),(24,"24h")]:
        spread=rate*hrs; maj=r0+spread; mn=r0+spread*.38
        feats.append({"type":"Feature","geometry":{"type":"Polygon","coordinates":[_ellipse(lat,lon,maj,mn,fire_dir)]},
                      "properties":{"horizon":lbl,"hours":hrs,"spread_km":round(spread,1),"rate_kmh":round(rate,2)}})
    return {"type":"FeatureCollection","features":feats}

def _ellipse(lat,lon,maj,mn,dr,n=36):
    kpl=111.; kplo=111.*abs(math.cos(math.radians(lat))) or 1; off=maj*.3
    cx=lat+(off/kpl)*math.sin(dr); cy=lon+(off/kplo)*math.cos(dr)
    coords=[]
    for i in range(n+1):
        a=2*math.pi*i/n; xk=maj*math.cos(a); yk=mn*math.sin(a)
        rx=xk*math.cos(dr)-yk*math.sin(dr); ry=xk*math.sin(dr)+yk*math.cos(dr)
        coords.append([round(cy+ry/kplo,6),round(cx+rx/kpl,6)])
    return coords
