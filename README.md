# Crisis Intelligence System

**A real-time, multi-hazard global monitoring platform** — aggregating live data from NASA, USGS, NOAA, EMSC, GDACS, and UN sources into a single situational-awareness dashboard.

![Python](https://img.shields.io/badge/Python-3.10+-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.111-teal)
![License](https://img.shields.io/badge/License-MIT-green)

---

## What it does

Nine hazard types, tracked continuously and pushed live to the browser: **wildfires, earthquakes, floods, hurricanes, volcanoes, space weather, air quality, drought, and disease outbreaks.**

- **Async ingestion pipeline** pulling from 12+ live public data sources in parallel
- **Fire cluster detection** using DBSCAN + alpha-shape perimeter generation, with spread forecasting
- **Enrichment engine** — weather context, geocoding, and population-exposure estimates layered onto every event
- **Real-time push** to the frontend via Server-Sent Events (SSE) — no polling
- **Interactive dashboard** built on Leaflet.js with hazard filters, layer toggles, and a detail drawer per event

## Live Data Sources

| Source | Hazard | Update Frequency | Key Required |
|--------|--------|-------------------|---------------|
| NASA FIRMS (GOES-16 + VIIRS) | Fire | ~10 min - 12 hrs | Free key |
| USGS Earthquake Feed | Seismic | 1-5 min | None |
| EMSC Seismic Portal | Seismic | Real-time | None |
| NOAA NWS Alerts | Flood (US) | Minutes | None |
| ReliefWeb / UNOCHA / GDACS | Flood (Global) | Hours | None |
| NOAA NHC / JTWC | Hurricane/Cyclone | 6 hrs | None |
| Smithsonian GVP | Volcanoes | -- | None |
| NOAA Space Weather Center | Space Weather | -- | None |
| Open-Meteo | Weather context | Hourly | None |
| OpenAQ | Air Quality | -- | Free key |
| OSM Nominatim | Geocoding | On demand | None |
| WorldPop | Population | Static | None |

## Architecture

```
Ingestors (async, parallel)
  fires.py       -> NASA FIRMS GOES-16 + VIIRS + synthetic fallback
  earthquakes.py -> USGS M2.5+ weekly + EMSC real-time
  floods.py      -> NOAA NWS + ReliefWeb + GDACS
  hurricanes.py  -> NOAA NHC + GDACS TC + JTWC RSS
         |
         v
Processors
  fires.py      -> DBSCAN cluster -> alpha-shape perimeter -> spread forecast
  enrichment.py -> Open-Meteo weather + OSM geocoding + WorldPop population
                   + deterministic intelligence analysis engine
         |
         v
State Manager (SQLite + in-memory)
         |
         v
FastAPI REST API + SSE stream
         |
         v
Leaflet.js Dashboard
  Dark precision UI - Hazard filters - Layer toggles - Intel drawer
```

## Getting Started

### Prerequisites
- Python 3.10+
- pip

### 1. Clone and install
```bash
git clone https://github.com/talha-ds/crisis-intelligence.git
cd crisis-intelligence
pip install -r requirements.txt
```

### 2. Configure (optional but recommended)
```bash
cp .env.example .env
```
The system runs out of the box on free, keyless data (USGS, NOAA, GDACS, etc.). For live satellite fire data (NASA FIRMS) and air quality (OpenAQ), add free API keys to `.env` -- both take about 2 minutes to obtain, links included in `.env.example`.

### 3. Run
```bash
python main.py
```
Then open **http://localhost:8000**. API docs live at **http://localhost:8000/docs**.

<details>
<summary><strong>Windows-specific setup (Anaconda)</strong></summary>

If you're on Windows with Anaconda:
```
Start Menu -> Anaconda Prompt
cd path\to\crisis-intelligence
pip install -r requirements.txt
python main.py
```
Or double-click `install_windows.bat`. In VS Code, select the Anaconda interpreter via `Ctrl+Shift+P` -> "Python: Select Interpreter".
</details>

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | Dashboard |
| `/api/events` | GET | All events (`?hazard=fire\|earthquake\|flood\|hurricane`) |
| `/api/events/{id}` | GET | Full event including detections |
| `/api/geojson` | GET | GeoJSON FeatureCollection |
| `/api/perimeters` | GET | Fire burn perimeter polygons |
| `/api/spread/{id}` | GET | Spread forecast for fire event |
| `/api/tracks` | GET | Hurricane track LineStrings |
| `/api/summary` | GET | Aggregate statistics |
| `/api/stream` | GET | SSE real-time push |
| `/api/refresh` | POST | Trigger pipeline manually |
| `/docs` | GET | Swagger UI |

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `Escape` | Close detail drawer |
| `Ctrl+R` | Trigger data refresh |

## Troubleshooting

**No fire data showing** -> System is in synthetic fallback mode. Add a NASA FIRMS key to `.env` for live satellite data.

**Port 8000 already in use** -> Set `PORT=8001` in `.env`.

## License

MIT
