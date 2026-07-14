"""Fire ingestor — NASA FIRMS GOES-16 ABI + VIIRS SNPP + synthetic fallback."""
from __future__ import annotations
import io, logging
from datetime import datetime, timedelta, timezone
import httpx, numpy as np, pandas as pd

log = logging.getLogger(__name__)
FIRMS_BASE = "https://firms.modaps.eosdis.nasa.gov/api/area/csv"
PRODUCTS   = [
    ("GOES_NRT",       1, "GOES-16 ABI"),
    ("VIIRS_SNPP_NRT", 2, "VIIRS SNPP"),
    ("MODIS_NRT",      2, "MODIS NRT"),
]

_SEEDS = [
    (36.58,-119.31,"Sierra Nevada CA",       360,11),
    (34.22,-118.60,"Los Angeles County CA",   345, 8),
    (47.85,-120.48,"Okanogan WA",             318, 5),
    (40.72,-122.30,"Shasta County CA",        332, 6),
    (-33.82,151.21,"New South Wales AU",      325, 6),
    (-3.51, -62.78,"Amazonas Brazil",         292, 9),
    (51.24, 105.41,"Irkutsk Russia",          311, 5),
    (38.52,  22.14,"Central Greece",          315, 4),
    (37.80,-107.60,"San Juan Mountains CO",   305, 4),
    (32.50,  36.50,"Azraq Jordan",            290, 3),
    (-10.2, -55.40,"Mato Grosso Brazil",      285, 7),
    (60.82, 118.30,"Sakha Republic Russia",   296, 4),
]

async def fetch_fires(api_key: str) -> pd.DataFrame:
    if not api_key or api_key == "your_firms_key_here":
        return _synthetic()
    frames = []
    async with httpx.AsyncClient(timeout=35.0) as client:
        for product, days, label in PRODUCTS:
            df = await _fetch(client, api_key, product, days, label)
            if df is not None and not df.empty:
                frames.append(df)
                log.info(f"  FIRMS {label}: {len(df)} det")
    if not frames:
        log.warning("FIRMS failed — synthetic fallback")
        return _synthetic()
    combined = pd.concat(frames, ignore_index=True)
    return combined.drop_duplicates(subset=["lat2","lon2","acq_date"], keep="first").reset_index(drop=True)

async def _fetch(client, key, product, days, label):
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    url = f"{FIRMS_BASE}/{key}/{product}/World/{days}/{date_str}"
    try:
        r = await client.get(url); r.raise_for_status()
        if len(r.text) < 100 or r.text.strip().startswith("<"): return None
        return _norm(pd.read_csv(io.StringIO(r.text)), label)
    except Exception as e:
        log.warning(f"FIRMS {product}: {e}"); return None

def _norm(df, label):
    df = df.copy(); df.columns = [c.lower().strip() for c in df.columns]
    for old, new in [("bright_ti4","brightness"),("temp_kelvin","brightness")]:
        if old in df.columns and "brightness" not in df.columns:
            df.rename(columns={old:new}, inplace=True)
    for col, val in {"latitude":0.,"longitude":0.,"brightness":310.,"frp":8.,"confidence":"n","acq_date":"","acq_time":"0000","satellite":"N","daynight":"D"}.items():
        if col not in df.columns: df[col] = val
    df["acq_time_s"] = df["acq_time"].astype(str).str.zfill(4)
    df["acquired_at"] = pd.to_datetime(df["acq_date"].astype(str)+" "+df["acq_time_s"], format="%Y-%m-%d %H%M", errors="coerce", utc=True).fillna(pd.Timestamp.now(tz="UTC"))
    cmap = {"l":30,"n":60,"h":90}
    df["conf_pct"] = df["confidence"].apply(lambda v: cmap.get(str(v).strip().lower(), float(v) if str(v).strip().lower().replace(".","").isdigit() else 60))
    for col in ("frp","brightness","latitude","longitude"): df[col] = pd.to_numeric(df[col], errors="coerce")
    df["frp"] = df["frp"].fillna(5.).clip(0,10000); df["brightness"] = df["brightness"].fillna(310.)
    df = df.dropna(subset=["latitude","longitude"])
    df = df[df["latitude"].between(-90,90) & df["longitude"].between(-180,180)]
    df["lat2"] = df["latitude"].round(2); df["lon2"] = df["longitude"].round(2); df["data_src"] = label
    return df.reset_index(drop=True)

def _synthetic():
    rng = np.random.default_rng(seed=int(datetime.now(timezone.utc).timestamp())//3600)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    yest  = (datetime.now(timezone.utc)-timedelta(days=1)).strftime("%Y-%m-%d")
    rows  = []
    for lat, lon, lbl, base_frp, count in _SEEDS:
        for _ in range(count):
            frp = float(max(5, base_frp*rng.uniform(.5,1.7)))
            hhmm = f"{rng.integers(0,24):02d}{rng.integers(0,60):02d}"
            rows.append({
                "latitude":   round(float(lat+rng.normal(0,.07)),5),
                "longitude":  round(float(lon+rng.normal(0,.07)),5),
                "brightness": round(295+frp*.12+float(rng.normal(0,4)),1),
                "frp":        round(frp,1),
                "conf_pct":   float(rng.choice([60,90],p=[.3,.7])),
                "acq_date":   today if rng.random()>.25 else yest,
                "acq_time":   hhmm, "acq_time_s": hhmm,
                "satellite":  str(rng.choice(["N","G16"])),
                "daynight":   "D" if 6<=int(hhmm[:2])<=20 else "N",
                "lat2": round(float(lat),2), "lon2": round(float(lon),2),
                "data_src": str(rng.choice(["GOES-16 ABI","VIIRS SNPP"])),
            })
    df = pd.DataFrame(rows)
    df["acquired_at"] = pd.to_datetime(df["acq_date"]+" "+df["acq_time_s"], format="%Y-%m-%d %H%M", utc=True, errors="coerce").fillna(pd.Timestamp.now(tz="UTC"))
    log.info(f"Synthetic fires: {len(df)} rows ({len(_SEEDS)} regions)")
    return df
