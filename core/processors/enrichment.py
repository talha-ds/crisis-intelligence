"""
Enrichment processors:
  - weather()     → Open-Meteo current conditions
  - geocode()     → OSM Nominatim reverse geocoding
  - population()  → WorldPop REST API + density fallback
  - air_quality() → Open-Meteo AQ API (near fires)
  - analyse()     → Deterministic intelligence engine (all hazards)
"""
from __future__ import annotations
import asyncio, logging, math, os
from datetime import datetime, timezone
from typing import Optional
import httpx

log = logging.getLogger(__name__)

OM_WX_URL = "https://api.open-meteo.com/v1/forecast"
NOM_URL   = "https://nominatim.openstreetmap.org/reverse"
NOM_HDR   = {"User-Agent": "CrisisIntelV4/1.0 (open-source crisis monitor)"}
WP_URL    = "https://api.worldpop.org/v1/services/stats"
OM_AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"

WMO = {0:"Clear sky",1:"Mainly clear",2:"Partly cloudy",3:"Overcast",45:"Fog",48:"Rime fog",
       51:"Light drizzle",53:"Drizzle",55:"Dense drizzle",61:"Light rain",63:"Moderate rain",
       65:"Heavy rain",71:"Light snow",73:"Moderate snow",75:"Heavy snow",80:"Rain showers",
       81:"Moderate showers",82:"Violent showers",95:"Thunderstorm",99:"Severe thunderstorm"}

_DENS = {(5,35,60,100):400,(20,55,100,145):180,(35,70,-10,40):115,(15,38,-20,55):25,
         (-35,15,-20,55):45,(20,75,-170,-50):18,(-55,20,-85,-30):24,(-45,-10,110,155):3,
         (15,42,35,65):45,(50,80,60,170):2}


# ── Batch enrichment ──────────────────────────────────────────────────────────

async def enrich_all(events: list[dict], max_wx=15, max_geo=12, max_aq=8) -> list[dict]:
    sem_wx  = asyncio.Semaphore(8)
    sem_geo = asyncio.Semaphore(2)
    sem_aq  = asyncio.Semaphore(4)

    async with httpx.AsyncClient(timeout=4.0) as client:  # 4s hard timeout
        wx_tasks  = [_wx_b(e,client,sem_wx)  for e in events[:max_wx]]
        geo_tasks = [_geo_b(e,client,sem_geo) for e in events[:max_geo]]
        aq_tasks  = [_aq_b(e,client,sem_aq)  for e in events[:max_aq]
                     if e.get("hazard_type") in ("fire","volcano","air_quality")]

        wx_res,geo_res = await asyncio.gather(
            asyncio.gather(*wx_tasks,  return_exceptions=True),
            asyncio.gather(*geo_tasks, return_exceptions=True),
        )
        aq_res = await asyncio.gather(*aq_tasks, return_exceptions=True) if aq_tasks else []

    fire_aq_idx = 0
    for i,ev in enumerate(events):
        ev["weather"]  = wx_res[i]  if i<len(wx_res)  and not isinstance(wx_res[i],Exception)  else _def_wx()
        ev["location"] = geo_res[i] if i<len(geo_res) and not isinstance(geo_res[i],Exception) else {"name":"Unknown","country":"","country_code":""}
        if ev.get("hazard_type") in ("fire","volcano","air_quality") and fire_aq_idx<len(aq_res):
            ev["air_quality"] = aq_res[fire_aq_idx] if not isinstance(aq_res[fire_aq_idx],Exception) else {}
            fire_aq_idx+=1
    return events


async def _wx_b(ev,client,sem):
    async with sem:
        lat=ev.get("centroid_lat",ev.get("lat",0)); lon=ev.get("centroid_lon",ev.get("lon",0))
        return await _weather(lat,lon,client)

async def _geo_b(ev,client,sem):
    async with sem:
        await asyncio.sleep(.35)
        lat=ev.get("centroid_lat",ev.get("lat",0)); lon=ev.get("centroid_lon",ev.get("lon",0))
        return await _geocode(lat,lon,client)

async def _aq_b(ev,client,sem):
    async with sem:
        lat=ev.get("centroid_lat",ev.get("lat",0)); lon=ev.get("centroid_lon",ev.get("lon",0))
        return await _air_quality(lat,lon,client)


# ── Weather ───────────────────────────────────────────────────────────────────

async def _weather(lat,lon,client):
    try:
        r=await client.get(OM_WX_URL,params={"latitude":lat,"longitude":lon,
            "current":["temperature_2m","relative_humidity_2m","wind_speed_10m","wind_direction_10m",
                       "weather_code","precipitation","apparent_temperature","surface_pressure"],
            "wind_speed_unit":"kmh","timezone":"auto"})
        r.raise_for_status(); cur=r.json().get("current",{})
        wnd=cur.get("wind_speed_10m",0) or 0; hum=cur.get("relative_humidity_2m",50) or 50
        tmp=cur.get("temperature_2m",20); prc=cur.get("precipitation",0) or 0
        wdr=cur.get("wind_direction_10m",0) or 0; wmo=cur.get("weather_code",0)
        return {"temperature_c":round(tmp,1),"feels_like_c":round(cur.get("apparent_temperature",tmp),1),
                "humidity_pct":round(hum,1),"wind_speed_kmh":round(wnd,1),"wind_direction_deg":round(wdr,0),
                "wind_direction_label":_compass(wdr),"precipitation_mm":round(prc,1),
                "pressure_mb":round(cur.get("surface_pressure",1013),1),
                "condition":WMO.get(wmo,"Unknown"),"fire_weather_risk":_fwr(wnd,hum,tmp,prc)}
    except: return _def_wx()


# ── Geocoding ─────────────────────────────────────────────────────────────────

async def _geocode(lat,lon,client):
    try:
        r=await client.get(NOM_URL,params={"lat":lat,"lon":lon,"format":"json","zoom":8,"addressdetails":1},headers=NOM_HDR)
        r.raise_for_status(); d=r.json(); a=d.get("address",{})
        parts=[]; 
        for k in ["county","state","country"]:
            v=a.get(k)
            if v: parts.append(v)
            if len(parts)>=2: break
        return {"name":", ".join(parts) or d.get("display_name","Unknown")[:60],
                "country":a.get("country",""),"country_code":a.get("country_code","").upper()}
    except: return {"name":"Unknown","country":"","country_code":""}


# ── Air Quality ───────────────────────────────────────────────────────────────

async def _air_quality(lat,lon,client):
    try:
        r=await client.get(OM_AQ_URL,params={"latitude":lat,"longitude":lon,
            "current":["pm2_5","pm10","us_aqi","european_aqi","carbon_monoxide","dust"]})
        r.raise_for_status(); cur=r.json().get("current",{})
        pm25=cur.get("pm2_5"); us_aqi=cur.get("us_aqi"); pm10=cur.get("pm10")
        lbl,col=_aqi_cat(us_aqi)
        return {"pm2_5":round(pm25,1) if pm25 is not None else None,
                "pm10":round(pm10,1) if pm10 is not None else None,
                "us_aqi":int(us_aqi) if us_aqi is not None else None,
                "aqi_label":lbl,"aqi_color":col,
                "co_ppb":round(cur.get("carbon_monoxide",0),1),"source":"Open-Meteo AQ"}
    except: return {}


# ── Population ────────────────────────────────────────────────────────────────

async def get_population(lat,lon):
    try:
        r10,r50=await asyncio.gather(_wp(lat,lon,.09),_wp(lat,lon,.45))
        if r10 is not None:
            return {"pop_10km":int(r10),"pop_50km":int(r50 or 0),"pop_source":"WorldPop"}
    except: pass
    dens=_density(lat,lon)
    return {"pop_10km":int(dens*math.pi*100),"pop_50km":int(dens*math.pi*2500),"pop_source":"density-estimate"}

async def _wp(lat,lon,deg):
    params={"dataset":"wpgpas","year":2020,"bbox[xmin]":lon-deg,"bbox[ymin]":lat-deg,"bbox[xmax]":lon+deg,"bbox[ymax]":lat+deg}
    async with httpx.AsyncClient(timeout=5.0) as c:
        r=await c.get(WP_URL,params=params); r.raise_for_status()
        for item in r.json().get("data",[]):
            v=item.get("statistics",{}).get("sum") or item.get("statistics",{}).get("total")
            if v: return float(v)
    return None

def _density(lat,lon):
    for (la0,la1,lo0,lo1),d in _DENS.items():
        if la0<=lat<=la1 and lo0<=lon<=lo1: return d
    return 30.


# ════════════════════════════════════════════════════════════════════════════
# INTELLIGENCE ENGINE — deterministic expert analysis (no API key needed)
# ════════════════════════════════════════════════════════════════════════════

def analyse(event: dict) -> dict:
    try:
        ht = event.get("hazard_type","fire")
        if ht=="fire":          return _fire(event)
        elif ht=="earthquake":  return _quake(event)
        elif ht=="flood":       return _flood(event)
        elif ht=="hurricane":   return _hurricane(event)
        elif ht=="volcano":     return _volcano(event)
        elif ht=="space_weather": return _space(event)
        elif ht=="drought":     return _drought(event)
        elif ht=="disease":     return _disease(event)
        elif ht=="air_quality": return _airqual(event)
        return _generic(event)
    except Exception as e:
        log.error(f"Intel error: {e}")
        return {"summary":"Analysis unavailable.","significance":"Monitor official sources.","confidence":50,"alternatives":[],"tags":[]}


def _fire(e):
    sev=e.get("severity","MODERATE"); frp=e.get("total_frp",0); cnt=e.get("detection_count",0)
    area=e.get("area_km2",0); rate=e.get("growth_rate",0); anom=e.get("is_anomalous",False); grow=e.get("is_growing",False)
    srcs=e.get("data_sources",[]); loc=e.get("location",{}).get("name","unknown area")
    wx=e.get("weather",{}); fwr=wx.get("fire_weather_risk","UNKNOWN")
    wnd=wx.get("wind_speed_kmh") or 0; hum=wx.get("humidity_pct") or 50; tmp=wx.get("temperature_c") or 20
    p10=e.get("pop_10km"); p50=e.get("pop_50km"); aq=e.get("air_quality",{})
    has_g16="GOES-16 ABI" in srcs
    intensity={"LOW":"minor fire activity","MODERATE":"active fire event","HIGH":"significant wildfire","CRITICAL":"major wildfire emergency"}.get(sev,"fire activity")
    obs="High-frequency GOES-16 ABI data confirms active burning." if has_g16 else "Confirmed by polar-orbiting VIIRS satellite."
    bhvr=(f"Anomalous explosive growth detected (+{rate:.0f} MW/hr) — consistent with wind-driven crown fire or spotfire behaviour." if anom
          else f"Active spread in progress (+{rate:.1f} MW/hr)." if grow else "Behaviour appears stable or declining.")
    summary=f"Satellite sensors detected {intensity} near {loc}, covering ~{area:.0f} km² with {cnt} thermal anomalies and {frp:.0f} MW FRP. {obs} {bhvr}"
    aq_note=""
    if aq.get("us_aqi") and aq["us_aqi"]>150: aq_note=f" Air quality: {aq.get('aqi_label')} (AQI {aq['us_aqi']}) — health risk to nearby communities."
    elif aq.get("pm2_5") and aq["pm2_5"]>55: aq_note=f" PM2.5 at {aq['pm2_5']} µg/m³ — unhealthy air quality."
    pop_note=(f" {_fp(p10)} people within 10 km." if p10 and p10>5000 else "")
    wx_note=(f" Fire weather EXTREME: {wnd:.0f} km/h winds, {hum:.0f}% RH at {tmp:.0f}°C." if fwr=="EXTREME"
             else f" HIGH fire weather risk — elevated wind and low humidity." if fwr=="HIGH" else "")
    if sev=="CRITICAL": sig=f"Immediate threat to life and property. Emergency response required.{pop_note}{wx_note}{aq_note}"
    elif sev=="HIGH":   sig=f"Major fire requiring coordinated suppression resources.{pop_note}{wx_note}{aq_note}"
    elif fwr in("HIGH","EXTREME"): sig=f"Moderate fire with dangerous weather conditions — escalation risk.{wx_note}{aq_note}"
    else: sig=f"Monitor for escalation.{pop_note}{aq_note}"
    conf=int(min(95,e.get("avg_confidence",70)+(5 if has_g16 else 0)+(5 if anom else 0)))
    alts=[]
    if frp<30: alts.append("Agricultural burning or controlled prescribed fire")
    if cnt<4:  alts.append("Industrial heat source or gas flaring")
    if not alts: alts.append("Possible volcanic activity if in geologically active zone")
    tags=[sev.lower()]+(["`rapid-growth`"] if anom else [])+(["`active-spread`"] if grow else [])+(["goes-16"] if has_g16 else [])+(["fire-wx-extreme"] if fwr=="EXTREME" else ["fire-wx-high"] if fwr=="HIGH" else [])+(["populated-zone"] if p10 and p10>10000 else [])+(["hazardous-aq"] if aq.get("us_aqi",0)>200 else [])
    return {"summary":summary,"significance":sig,"confidence":conf,"alternatives":alts,"tags":[t.strip("`") for t in tags[:6]]}


def _quake(e):
    mag=e.get("magnitude",0); dep=e.get("depth_km",30); pl=e.get("place","Unknown")
    ts=e.get("tsunami_risk",False); mmi=e.get("mmi",""); felt=e.get("felt",0); alert=e.get("alert",""); sev=e.get("severity","MODERATE")
    p10=e.get("pop_10km"); p50=e.get("pop_50km")
    dep_d=("shallow, high surface impact" if dep<70 else "intermediate depth" if dep<300 else "deep, limited surface damage")
    summary=f"A magnitude {mag} earthquake struck {pl} at {dep:.0f} km depth ({dep_d}). Estimated intensity: {mmi}."
    if felt>100: summary+=f" {felt:,} felt reports confirm broad impact."
    if ts: summary+=" TSUNAMI POTENTIAL: shallow high-magnitude event — monitor PTWC advisories immediately."
    pop=f" {_fp(p10)} within 10 km, {_fp(p50)} within 50 km." if p10 else ""
    if sev=="CRITICAL": sig=f"Potentially destructive earthquake.{pop} Casualty risk elevated."
    elif sev=="HIGH": sig=f"Strong earthquake likely causing structural damage.{pop}"
    else: sig=f"Moderate seismic event.{pop} Minor damage possible near epicentre."
    if alert and alert!="none": sig+=f" PAGER alert: {alert.upper()}."
    tags=[sev.lower(),f"m{mag:.1f}"]+["tsunami-risk"]*ts+["very-shallow"]*(dep<30)+["widely-felt"]*(felt>500)
    return {"summary":summary,"significance":sig,"confidence":92 if e.get("status","")=="reviewed" else 76,
            "alternatives":["Mine collapse or quarry blast" if mag<4 else "Deep slab — limited surface effect" if dep>500 else "Check local seismic network for confirmation"],"tags":tags[:5]}


def _flood(e):
    fl=e.get("is_flash",False); urg=e.get("urgency","Expected"); area=e.get("area_desc","Unknown")
    src=e.get("source_name",""); sev=e.get("severity","MODERATE"); p10=e.get("pop_10km")
    ft="flash flood" if fl else "riverine flood"; ud={"Immediate":"— immediate action required","Expected":"— action within hours","Future":"— conditions developing"}.get(urg,urg)
    summary=f"A {e.get('event_type','flood').lower()} alert ({ud}) has been issued for {area} by {src}. "
    summary+=("Rapid life-threatening inundation possible with little warning." if fl else "Rising water levels anticipated in low-lying areas.")
    pop=f" Estimated {_fp(p10)} residents in flood zone." if p10 else ""
    if sev=="CRITICAL": sig=f"Life-threatening flooding. Immediate evacuation warranted.{pop}"
    elif sev=="HIGH": sig=f"Significant flood risk. Pre-position emergency resources.{pop}"
    else: sig=f"Monitor river gauges and emergency broadcasts.{pop}"
    return {"summary":summary,"significance":sig,"confidence":{"Observed":95,"Likely":80,"Possible":60,"Unknown":50}.get(e.get("certainty",""),70),
            "alternatives":["Localised drainage overflow rather than major inundation"],
            "tags":[sev.lower(),"flood"]+["flash-flood"]*fl+["immediate"*(urg=="Immediate")]}


def _hurricane(e):
    name=e.get("name","TC"); cat=e.get("category","TS"); wkt=e.get("max_wind_kt",35); wmph=e.get("max_wind_mph",40)
    pres=e.get("pressure_mb"); bas=e.get("basin",""); sev=e.get("severity","HIGH"); p50=e.get("pop_50km")
    cl={"TD":"Tropical Depression","TS":"Tropical Storm","1":"Category 1","2":"Category 2","3":"Category 3 Major","4":"Category 4 Major","5":"Category 5 Major"}.get(cat,f"Cat {cat}")
    summary=f"{name} is an active {cl} Hurricane in the {bas} basin. Max winds {wkt:.0f} kt ({wmph:.0f} mph)."
    if pres: summary+=f" Min pressure {pres} mb."
    trk=e.get("track_points",[])
    if trk:
        t24=[p for p in trk if p.get("tau",999)<=24]
        if t24: p=t24[-1]; summary+=f" 24h forecast: {p.get('lat',0):.1f}N, {p.get('lon',0):.1f} at {p.get('wind_kt',wkt):.0f} kt."
    pop=f" {_fp(p50)} within 50 km." if p50 else ""
    if cat in("3","4","5"): sig=f"Catastrophic wind, surge and flooding near landfall. Coastal evacuation required.{pop}"
    elif cat in("1","2"): sig=f"Destructive hurricane. Structural damage and storm surge expected.{pop}"
    else: sig=f"Tropical cyclone with heavy rain and gusty winds. Monitor for intensification.{pop}"
    tags=[sev.lower(),f"cat-{cat.lower()}"]+["major-hurricane"]*(cat in("3","4","5"))
    return {"summary":summary,"significance":sig,"confidence":85,
            "alternatives":["May weaken before landfall if encountering wind shear or cooler SSTs","Track uncertainty grows significantly beyond 72h"],"tags":tags[:5]}


def _volcano(e):
    name=e.get("name","volcano"); alert=e.get("alert_level","Yellow"); loc=e.get("location",""); activity=e.get("activity","Volcanic activity")
    sev=e.get("severity","MODERATE"); p50=e.get("pop_50km")
    summary=f"Volcanic activity reported at {name} ({loc}). Alert level: {alert}. {activity[:200]}"
    pop=f" {_fp(p50)} people within 50 km." if p50 else ""
    if sev=="CRITICAL": sig=f"Red alert eruption — major ashfall, lava flows or pyroclastic density currents possible.{pop} Evacuate exclusion zones."
    elif sev=="HIGH": sig=f"Orange alert — heightened unrest or ongoing eruption.{pop} Monitor official volcano observatory."
    else: sig=f"Ongoing volcanic activity at background levels.{pop} Follow local authority guidance."
    return {"summary":summary,"significance":sig,"confidence":80,
            "alternatives":["Intermittent activity that may subside without major eruption","Phreatic (steam-driven) activity only, limited lava hazard"],"tags":[sev.lower(),"volcano",f"alert-{alert.lower()}"]}


def _space(e):
    gs=e.get("g_scale","G1"); kp=e.get("kp_index",""); hl=e.get("headline","Space weather event"); et=e.get("event_type","Geomagnetic Storm")
    sev=e.get("severity","MODERATE")
    summary=f"NOAA SWPC reports a {gs} {et}. {hl}."
    if sev=="CRITICAL": sig="Extreme geomagnetic storm (G4-G5). Widespread power grid disruption possible. Satellite operations and GPS navigation severely affected. Aurora visible at mid-latitudes."
    elif sev=="HIGH": sig="Strong geomagnetic storm. Power grid fluctuations at high latitudes. Spacecraft operations affected. HF radio propagation degraded."
    else: sig="Moderate space weather event. Minor power grid fluctuations. Increased aurora activity. Some GPS degradation possible."
    return {"summary":summary,"significance":sig,"confidence":90,
            "alternatives":["Activity may be brief (hours) and subside without major infrastructure impact"],"tags":[sev.lower(),gs.lower(),"space-weather","global"]}


def _drought(e):
    cat=e.get("drought_cat","D2"); lbl=e.get("drought_label","Severe Drought"); state=e.get("state",""); sev=e.get("severity","MODERATE")
    summary=f"{lbl} conditions are active in {state} (Category {cat}). Extended dry conditions are increasing wildfire risk and stressing water resources."
    if cat=="D4": sig="Exceptional drought — crop failures, water supply shortages, and extreme wildfire danger. Long-term recovery required."
    elif cat=="D3": sig="Extreme drought — significant agricultural and hydrological impacts. Wildfire risk critically elevated."
    else: sig="Severe drought — crop stress, reduced streamflow, and elevated fire danger across the region."
    return {"summary":summary,"significance":sig,"confidence":88,
            "alternatives":["Conditions may improve rapidly with significant precipitation events"],"tags":[sev.lower(),"drought",cat.lower(),"fire-risk"]}


def _disease(e):
    disease=e.get("disease_name","Disease Outbreak"); country=e.get("country",""); hl=e.get("headline","")
    summary=f"WHO Disease Outbreak News: {hl[:150]}"
    sig=f"{disease} outbreak reported in {country}. Monitor WHO updates and local health authority advisories. Follow standard infection prevention measures."
    return {"summary":summary,"significance":sig,"confidence":70,
            "alternatives":["Single cluster may not indicate sustained transmission","Preliminary reports — full epidemiological investigation pending"],
            "tags":["disease",disease.lower().replace(" ","-"),"who"]}


def _airqual(e):
    aq=e.get("air_quality",{}); pm25=aq.get("pm2_5"); aqi=aq.get("us_aqi"); lbl=aq.get("aqi_label","Unknown")
    summary=f"Air quality monitoring indicates {lbl} conditions." + (f" PM2.5: {pm25} µg/m³." if pm25 else "") + (f" US AQI: {aqi}." if aqi else "")
    sig="Hazardous air quality — avoid all outdoor exertion. Close windows and use air purifiers." if aqi and aqi>300 else "Very unhealthy air — sensitive groups should stay indoors." if aqi and aqi>200 else "Unhealthy air quality — limit prolonged outdoor activity."
    return {"summary":summary,"significance":sig,"confidence":75,"alternatives":[],"tags":["air-quality",lbl.lower().replace(" ","-")]}


def _generic(e): return {"summary":f"{e.get('hazard_type','Unknown').upper()} event.","significance":"Monitor official sources.","confidence":60,"alternatives":[],"tags":[]}

def _fwr(w,h,t,p):
    if p>5: return "LOW"
    s=(3 if w>50 else 2 if w>30 else 1 if w>15 else 0)+(3 if h<20 else 2 if h<35 else 1 if h<50 else 0)+(2 if t>35 else 1 if t>25 else 0)
    return "EXTREME" if s>=6 else "HIGH" if s>=4 else "MODERATE" if s>=2 else "LOW"

def _compass(d): return ["N","NNE","NE","ENE","E","ESE","SE","SSE","S","SSW","SW","WSW","W","WNW","NW","NNW"][round(d/22.5)%16]

def _aqi_cat(aqi):
    if aqi is None: return "Unknown","#6b7280"
    if aqi<=50: return "Good","#10b981"
    if aqi<=100: return "Moderate","#f59e0b"
    if aqi<=150: return "Unhealthy (Sensitive)","#f97316"
    if aqi<=200: return "Unhealthy","#ef4444"
    if aqi<=300: return "Very Unhealthy","#7c3aed"
    return "Hazardous","#4c1d95"

def _def_wx(): return {"temperature_c":None,"humidity_pct":None,"wind_speed_kmh":None,"wind_direction_deg":None,"wind_direction_label":"—","precipitation_mm":None,"pressure_mb":None,"condition":"Unavailable","fire_weather_risk":"UNKNOWN"}

def _fp(n):
    if not n: return "unknown"
    if n>=1e6: return f"{n/1e6:.1f}M"
    if n>=1000: return f"{n//1000}K"
    return str(n)
