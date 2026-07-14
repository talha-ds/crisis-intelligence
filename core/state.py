"""
State Manager v4
- Pipeline running-lock (prevents concurrent runs)
- Staleness tracking with auto-alert threshold
- Stable event IDs across pipeline runs
- Full history for growth rate computation
- SQLite persistence across restarts
"""
from __future__ import annotations
import asyncio, json, logging, sqlite3, threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)
DB = Path("data/crisis_v4.db")

STALE_THRESHOLD_MINUTES = 25  # alert after 25 min without update


class StateManager:
    def __init__(self):
        self._lock       = threading.RLock()
        self._events:    list[dict] = []
        self._history:   list[dict] = []
        self._run_count  = 0
        self._last_run:  Optional[datetime] = None
        self._is_demo    = True
        self._running    = False          # pipeline running-lock
        self._run_log:   list[dict] = []  # last 20 pipeline results
        self._init_db()

    # ── Public ────────────────────────────────────────────────────────────────

    @property
    def is_pipeline_running(self) -> bool:
        with self._lock: return self._running

    def set_pipeline_running(self, v: bool):
        with self._lock: self._running = v

    def update(self, events: list[dict], is_demo: bool = True, elapsed: float = 0):
        with self._lock:
            self._archive(self._events)
            self._events    = events
            self._last_run  = datetime.now(timezone.utc)
            self._run_count += 1
            self._is_demo   = is_demo
            self._run_log.append({
                "time":    self._last_run.isoformat(),
                "count":   len(events),
                "elapsed": round(elapsed,1),
                "demo":    is_demo,
            })
            self._run_log = self._run_log[-20:]
        self._persist(events)
        log.info(f"State updated: {len(events)} events (run #{self._run_count}, {elapsed:.1f}s)")

    def events(self, hazard: Optional[str] = None) -> list[dict]:
        with self._lock:
            return [e for e in self._events if e.get("hazard_type")==hazard] if hazard else list(self._events)

    def event(self, eid: str) -> Optional[dict]:
        with self._lock:
            return next((e for e in self._events if e.get("event_id")==eid), None)

    def history(self) -> list[dict]:
        with self._lock: return list(self._history)

    def is_stale(self) -> bool:
        with self._lock:
            if not self._last_run: return True
            age = (datetime.now(timezone.utc) - self._last_run).total_seconds() / 60
            return age > STALE_THRESHOLD_MINUTES

    def staleness_minutes(self) -> Optional[float]:
        with self._lock:
            if not self._last_run: return None
            return round((datetime.now(timezone.utc) - self._last_run).total_seconds() / 60, 1)

    def status(self) -> dict:
        with self._lock:
            by_type = {}
            for e in self._events:
                t = e.get("hazard_type","?"); by_type[t] = by_type.get(t,0)+1
            stale_mins = self.staleness_minutes()
            return {
                "last_updated":  self._last_run.isoformat() if self._last_run else None,
                "run_count":     self._run_count,
                "total_events":  len(self._events),
                "by_type":       by_type,
                "is_demo":       self._is_demo,
                "is_stale":      self.is_stale(),
                "stale_minutes": stale_mins,
                "pipeline_running": self._running,
                "run_log":       self._run_log[-5:],
            }

    def summary(self) -> dict:
        with self._lock:
            ev    = self._events
            fires = [e for e in ev if e.get("hazard_type")=="fire"]
            eqs   = [e for e in ev if e.get("hazard_type")=="earthquake"]
            fls   = [e for e in ev if e.get("hazard_type")=="flood"]
            hus   = [e for e in ev if e.get("hazard_type")=="hurricane"]
            volcs = [e for e in ev if e.get("hazard_type")=="volcano"]
            sw    = [e for e in ev if e.get("hazard_type")=="space_weather"]
            dr    = [e for e in ev if e.get("hazard_type")=="drought"]
            ds    = [e for e in ev if e.get("hazard_type")=="disease"]

            def cs(lst,s): return sum(1 for e in lst if e.get("severity")==s)

            stale_mins = self.staleness_minutes()
            return {
                "total_events":       len(ev),
                "critical_events":    cs(ev,"CRITICAL"),
                "high_events":        cs(ev,"HIGH"),
                "fires_total":        len(fires),
                "fires_growing":      sum(1 for e in fires if e.get("is_growing")),
                "fires_anomalous":    sum(1 for e in fires if e.get("is_anomalous")),
                "total_frp_mw":       round(sum(e.get("total_frp",0) for e in fires),1),
                "earthquakes_total":  len(eqs),
                "earthquakes_max_mag": round(max((e.get("magnitude",0) for e in eqs),default=0),1),
                "floods_total":       len(fls),
                "hurricanes_total":   len(hus),
                "volcanoes_total":    len(volcs),
                "space_weather_total":len(sw),
                "drought_total":      len(dr),
                "disease_total":      len(ds),
                "last_updated":       self._last_run.isoformat() if self._last_run else None,
                "is_demo":            self._is_demo,
                "is_stale":           self.is_stale(),
                "stale_minutes":      stale_mins,
                "pipeline_running":   self._running,
            }

    def load_history(self):
        try:
            conn = sqlite3.connect(str(DB))
            cut  = (datetime.now(timezone.utc)-timedelta(hours=24)).isoformat()
            rows = conn.execute("SELECT lat,lon,frp,ts FROM fire_hist WHERE ts>? ORDER BY ts DESC",(cut,)).fetchall()
            conn.close()
            with self._lock:
                self._history = [{"lat":r[0],"lon":r[1],"frp":r[2],"ts":r[3]} for r in rows]
            log.info(f"Loaded {len(self._history)} fire history snapshots")
        except Exception as e: log.debug(f"History load: {e}")

    # ── Private ───────────────────────────────────────────────────────────────

    def _archive(self, events):
        now = datetime.now(timezone.utc); cut = now - timedelta(hours=48)
        self._history = [h for h in self._history if _pts(h.get("ts"))>cut]
        for e in events:
            if e.get("hazard_type")=="fire":
                self._history.append({"lat":e.get("centroid_lat",0),"lon":e.get("centroid_lon",0),"frp":e.get("total_frp",0),"ts":now.isoformat()})

    def _init_db(self):
        try:
            DB.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(DB))
            conn.execute("CREATE TABLE IF NOT EXISTS fire_hist(id INTEGER PRIMARY KEY AUTOINCREMENT,lat REAL,lon REAL,frp REAL,ts TEXT)")
            conn.execute("CREATE TABLE IF NOT EXISTS events_log(id INTEGER PRIMARY KEY AUTOINCREMENT,event_id TEXT,hazard TEXT,severity TEXT,lat REAL,lon REAL,ts TEXT,json TEXT)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_fh ON fire_hist(ts)")
            conn.commit(); conn.close()
        except Exception as e: log.warning(f"DB init: {e}")

    def _persist(self, events):
        try:
            conn=sqlite3.connect(str(DB)); now=datetime.now(timezone.utc).isoformat()
            cut=(datetime.now(timezone.utc)-timedelta(hours=72)).isoformat()
            for e in events:
                if e.get("hazard_type")=="fire":
                    conn.execute("INSERT INTO fire_hist(lat,lon,frp,ts) VALUES(?,?,?,?)",
                                 (e.get("centroid_lat",0),e.get("centroid_lon",0),e.get("total_frp",0),now))
                light={k:v for k,v in e.items() if k not in("detections","perimeter","spread_zones","track")}
                conn.execute("INSERT INTO events_log(event_id,hazard,severity,lat,lon,ts,json) VALUES(?,?,?,?,?,?,?)",
                             (e.get("event_id",""),e.get("hazard_type",""),e.get("severity",""),
                              e.get("centroid_lat",e.get("lat",0)),e.get("centroid_lon",e.get("lon",0)),now,json.dumps(light)))
            conn.execute("DELETE FROM fire_hist WHERE ts<?", (cut,))
            conn.execute("DELETE FROM events_log WHERE ts<?", (cut,))
            conn.commit(); conn.close()
        except Exception as e: log.debug(f"DB persist: {e}")


def _pts(ts):
    if not ts: return datetime.min.replace(tzinfo=timezone.utc)
    try:
        dt=datetime.fromisoformat(str(ts).replace("Z","+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except: return datetime.min.replace(tzinfo=timezone.utc)


state = StateManager()
