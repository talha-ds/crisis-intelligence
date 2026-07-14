'use strict';
// ═══════════════════════════════════════════════════════════
// CRISIS INTELLIGENCE v4  —  Mapbox GL JS Map Engine
// Fixes: race condition, double-offset anchor, duplicate layers
// ═══════════════════════════════════════════════════════════

let map        = null;
let mapReady   = false;          // true after style.load fires
let pendingRender = null;        // queued render call waiting for map

let markersOnMap = [];
let popupRef     = null;
let ACTIVE_STYLE = 'dark';

const STYLES = {
  dark:      'mapbox://styles/mapbox/dark-v11',
  satellite: 'mapbox://styles/mapbox/satellite-streets-v12',
  terrain:   'mapbox://styles/mapbox/outdoors-v12',
  streets:   'mapbox://styles/mapbox/navigation-night-v1',
};

const SRC = {
  heat:  'src-heat',
  perim: 'src-perim',
  spread:'src-spread',
  tracks:'src-tracks',
};

const LYR = {
  heat:       'lyr-heat',
  perimFill:  'lyr-perim-fill',
  perim:      'lyr-perim',
  s24fill:    'lyr-s24-fill', s24line:'lyr-s24-line',
  s12fill:    'lyr-s12-fill', s12line:'lyr-s12-line',
  s6fill:     'lyr-s6-fill',  s6line: 'lyr-s6-line',
  trkGlow:    'lyr-trk-glow',
  trk:        'lyr-trk',
};

const VIS = { perimeters:true, spread:true, tracks:true, heatmap:true };


// ── INIT ──────────────────────────────────────────────────────

function initMap() {
  const token = window.MAPBOX_TOKEN || '';
  if (!token || token === 'pk.your_mapbox_token_here') {
    _noMapFallback(); return;
  }
  mapboxgl.accessToken = token;
  map = new mapboxgl.Map({
    container: 'map',
    style:      STYLES.dark,
    center:    [10, 20],
    zoom:       1.8,
    projection: 'globe',
    antialias:  true,
  });

  map.addControl(new mapboxgl.NavigationControl({ visualizePitch:true }), 'bottom-right');
  map.addControl(new mapboxgl.ScaleControl({ unit:'metric' }), 'bottom-left');

  // Single handler — only fires ONCE after style loads
  map.once('style.load', _onStyleReady);
}

function _onStyleReady() {
  // Add atmosphere/fog
  try { map.setFog({ color:'#020408','high-color':'#060d18','horizon-blend':.02,'space-color':'#000008','star-intensity':.25 }); } catch(_) {}

  // Add all sources
  const empty = { type:'FeatureCollection', features:[] };
  Object.entries(SRC).forEach(([, id]) => {
    if (!map.getSource(id)) map.addSource(id, { type:'geojson', data:empty });
  });

  // Add all layers
  _addLayers();

  mapReady = true;

  // If data arrived before map was ready, render it now
  if (pendingRender) {
    const { events, perim, tracks, fires } = pendingRender;
    pendingRender = null;
    _doRenderAll(events);
    if (perim)   _doRenderPerimeters(perim);
    if (tracks)  _doRenderTracks(tracks);
    if (fires)   _doRenderSpread(fires);
    _doRenderHeatmap(events);
  }
}

function _addLayers() {
  // Helper
  const add = (cfg) => { if (!map.getLayer(cfg.id)) try { map.addLayer(cfg); } catch(_){} };

  // Heatmap
  add({ id:LYR.heat, type:'heatmap', source:SRC.heat, maxzoom:14, paint:{
    'heatmap-weight':   ['interpolate',['linear'],['get','frp'],0,0,300,1],
    'heatmap-intensity':['interpolate',['linear'],['zoom'],0,.8,14,2.5],
    'heatmap-radius':   ['interpolate',['linear'],['zoom'],0,18,14,50],
    'heatmap-opacity':  ['interpolate',['linear'],['zoom'],0,.7,14,.12],
    'heatmap-color':    ['interpolate',['linear'],['heatmap-density'],
      0,'rgba(0,0,50,0)',.15,'rgba(0,20,100,.6)',.3,'rgba(100,0,50,.7)',
      .5,'rgba(200,30,0,.8)',.7,'rgba(255,80,0,.9)',.9,'rgba(255,180,0,1)',1,'rgba(255,255,200,1)'],
  }});

  // Perimeters
  add({ id:LYR.perimFill, type:'fill', source:SRC.perim, paint:{ 'fill-color':['get','severity_color'],'fill-opacity':.06 }});
  add({ id:LYR.perim, type:'line', source:SRC.perim, paint:{ 'line-color':['get','severity_color'],'line-width':1.6,'line-dasharray':[4,3],'line-opacity':.8 }});

  // Spread forecast layers (24h → 12h → 6h, each fill + line)
  const spreadLayers = [
    { fill:LYR.s24fill, line:LYR.s24line, h:'24h', fc:'#ef4444', fop:.055, lw:.9, ld:[3,5], lop:.5 },
    { fill:LYR.s12fill, line:LYR.s12line, h:'12h', fc:'#f97316', fop:.08,  lw:1.1, ld:[4,3], lop:.65 },
    { fill:LYR.s6fill,  line:LYR.s6line,  h:'6h',  fc:'#f59e0b', fop:.12,  lw:1.5, ld:[],    lop:.75 },
  ];
  spreadLayers.forEach(sl => {
    const f = ['==',['get','horizon'],sl.h];
    add({ id:sl.fill, type:'fill', source:SRC.spread, filter:f, paint:{ 'fill-color':sl.fc,'fill-opacity':sl.fop }});
    const lp = { 'line-color':sl.fc,'line-width':sl.lw,'line-opacity':sl.lop };
    if (sl.ld.length) lp['line-dasharray'] = sl.ld;
    add({ id:sl.line, type:'line', source:SRC.spread, filter:f, paint:lp });
  });

  // Storm tracks
  add({ id:LYR.trkGlow, type:'line', source:SRC.tracks, paint:{ 'line-color':'#8b5cf6','line-width':8,'line-opacity':.1,'line-blur':4 }});
  add({ id:LYR.trk,     type:'line', source:SRC.tracks, paint:{ 'line-color':'#8b5cf6','line-width':2,'line-dasharray':[6,4],'line-opacity':.72 }});
}


// ── PUBLIC RENDER API ─────────────────────────────────────────

function renderAll(events) {
  if (!mapReady) {
    // Queue for when map is ready — store whole context
    if (!pendingRender) pendingRender = { events:[], perim:null, tracks:null, fires:[] };
    pendingRender.events = events;
    return;
  }
  _doRenderAll(events);
}

function renderHeatmap(events) {
  if (!mapReady) { if (pendingRender) pendingRender.events = events; return; }
  _doRenderHeatmap(events);
}

function renderPerimeters(geojson) {
  if (!mapReady) { if (!pendingRender) pendingRender={events:[],perim:null,tracks:null,fires:[]}; pendingRender.perim=geojson; return; }
  _doRenderPerimeters(geojson);
}

function renderSpread(fires) {
  if (!mapReady) { if (!pendingRender) pendingRender={events:[],perim:null,tracks:null,fires:[]}; pendingRender.fires=fires; return; }
  _doRenderSpread(fires);
}

function renderTracks(geojson) {
  if (!mapReady) { if (!pendingRender) pendingRender={events:[],perim:null,tracks:null,fires:[]}; pendingRender.tracks=geojson; return; }
  _doRenderTracks(geojson);
}


// ── INTERNAL RENDER ───────────────────────────────────────────

function _doRenderAll(events) {
  _clearMarkers();
  events.forEach(ev => {
    const t = ev.hazard_type;
    if      (t==='fire')          _fireMk(ev);
    else if (t==='earthquake')    _quakeMk(ev);
    else if (t==='flood')         _floodMk(ev);
    else if (t==='hurricane')     _cycloneMk(ev);
    else if (t==='volcano')       _volcMk(ev);
    else if (t==='space_weather') _swMk(ev);
    else if (t==='drought')       _droughtMk(ev);
    else if (t==='disease')       _diseaseMk(ev);
  });
}

function _doRenderHeatmap(events) {
  if (!map.getSource(SRC.heat)) return;
  const fires = events.filter(e => e.hazard_type==='fire');
  const features = [];
  fires.forEach(ev => {
    const dets = ev.detections || [];
    if (dets.length) {
      dets.forEach(d => features.push({ type:'Feature', geometry:{ type:'Point', coordinates:[d.lon,d.lat] }, properties:{ frp:d.frp||10 }}));
    } else {
      features.push({ type:'Feature', geometry:{ type:'Point', coordinates:[ev.centroid_lon,ev.centroid_lat] }, properties:{ frp:ev.total_frp||10 }});
    }
  });
  map.getSource(SRC.heat).setData({ type:'FeatureCollection', features });
}

function _doRenderPerimeters(geojson) {
  if (!map.getSource(SRC.perim)) return;
  map.getSource(SRC.perim).setData(geojson || { type:'FeatureCollection', features:[] });
}

function _doRenderSpread(fires) {
  if (!map.getSource(SRC.spread)) return;
  const features = [];
  (fires||[]).forEach(ev => { (ev.spread_zones?.features||[]).forEach(f => features.push(f)); });
  map.getSource(SRC.spread).setData({ type:'FeatureCollection', features });
}

function _doRenderTracks(geojson) {
  if (!map.getSource(SRC.tracks)) return;
  map.getSource(SRC.tracks).setData(geojson || { type:'FeatureCollection', features:[] });
}


// ── MARKERS ────────────────────────────────────────────────────
// FIX: Use anchor:'top-left' with NO offset, OR anchor:'center' with NO offset
// The previous code used anchor:'center' + offset[-sz/2,-sz/2] = markers placed off-screen

function _fireMk(ev) {
  const { centroid_lat:lat, centroid_lon:lon, severity_color:col,
          detection_count:cnt=1, event_id:eid, total_frp:frp=10,
          is_growing, is_anomalous, severity:sev, severity_score:score=30 } = ev;

  if (!lat || !lon) return;

  const r = Math.round(Math.min(32, Math.max(8, Math.log1p(frp) * 4.0)));
  const sz = r * 2;

  const wrap = document.createElement('div');
  wrap.style.cssText = `position:relative;width:${sz}px;height:${sz}px;cursor:pointer`;

  // Pulsing rings for active/anomalous fires
  if (is_growing || is_anomalous) {
    const rc = is_anomalous ? '#ef4444' : '#00c8e8';
    for (let i = 0; i < 2; i++) {
      const ring = document.createElement('div');
      const ext = r * 0.5 + i * r * 0.3;
      ring.style.cssText = `position:absolute;
        left:${-ext}px;top:${-ext}px;
        width:${sz + ext*2}px;height:${sz + ext*2}px;
        border-radius:50%;border:1.5px solid ${rc};
        animation:ringPulse ${1.6+i*.6}s ease-out ${i*.65}s infinite;
        pointer-events:none`;
      wrap.appendChild(ring);
    }
  }

  // Core glow circle
  const core = document.createElement('div');
  core.style.cssText = `
    width:${sz}px;height:${sz}px;border-radius:50%;
    background:radial-gradient(circle at 38% 38%,${col} 0%,${_rgba(col,.85)} 30%,${_rgba(col,.5)} 60%,${_rgba(col,0)} 100%);
    box-shadow:0 0 ${r*1.4}px ${_rgba(col,.6)},0 0 ${r*3}px ${_rgba(col,.22)},0 0 ${r*5}px ${_rgba(col,.08)};
    animation:${is_anomalous?'anomalousGlow 1.1s':'fireGlow 2.2s'} ease-in-out infinite`;
  wrap.appendChild(core);

  // Severity badge
  if (sev === 'CRITICAL') {
    const b = document.createElement('div');
    b.style.cssText = `position:absolute;top:-5px;right:-6px;
      background:${col};color:rgba(0,0,0,.85);
      font-family:'JetBrains Mono',monospace;font-size:7px;font-weight:700;
      padding:1px 3px;border-radius:2px;line-height:1.3;pointer-events:none;
      box-shadow:0 0 6px ${_rgba(col,.7)}`;
    b.textContent = 'CRIT';
    wrap.appendChild(b);
  }

  // anchor:'center' with NO offset — Mapbox centers the element on the coordinate
  _addMk(eid, lat, lon, wrap, _popFire(ev));
}

function _quakeMk(ev) {
  const { centroid_lat:lat, centroid_lon:lon, magnitude:mag=3,
          severity_color:col, event_id:eid, tsunami_risk, depth_km=30, severity_score:score=30 } = ev;
  if (!lat || !lon) return;
  const s = Math.round(Math.min(34, Math.max(10, (mag-1.5)*5.8)));
  const el = document.createElement('div');
  el.style.cssText = `
    width:${s}px;height:${s}px;background:${col};
    transform:rotate(45deg);
    box-shadow:0 0 ${s*.8}px ${_rgba(col,.6)},0 0 ${s*2}px ${_rgba(col,.2)};
    cursor:pointer;opacity:.9;
    display:flex;align-items:center;justify-content:center;
    animation:quakePulse 3s ease-in-out infinite`;
  const lbl = document.createElement('div');
  lbl.style.cssText = `transform:rotate(-45deg);font-family:'JetBrains Mono',monospace;font-size:${s>24?9:7}px;font-weight:700;color:rgba(0,0,0,.85);pointer-events:none;white-space:nowrap`;
  lbl.textContent = `M${mag}`;
  el.appendChild(lbl);
  _addMk(eid, lat, lon, el, _popQuake(ev));

  // Depth influence circle via GeoJSON source
  if (tsunami_risk) _addCircle(lat, lon, 180000, '#00c8e8', .045, '#00c8e8', 1.2, .55, [6,5]);
  const depR = Math.max(18000, 200000 - depth_km*1800);
  _addCircle(lat, lon, depR, col, .025, col, .8, .2, [2,7]);
}

function _floodMk(ev) {
  const { centroid_lat:lat, centroid_lon:lon, severity_color:col, event_id:eid, is_flash } = ev;
  if (!lat || !lon) return;
  const sz = is_flash ? 28 : 22;
  const waves = is_flash
    ? `<path d="M10 8L18 14L14 14L22 24" stroke="rgba(255,255,255,.9)" stroke-width="2.2" stroke-linecap="round" fill="none"/>`
    : `<path d="M7 12 Q11 9 15 12 Q19 15 23 12" stroke="rgba(255,255,255,.85)" stroke-width="1.7" fill="none" stroke-linecap="round"/>
       <path d="M7 17 Q11 14 15 17 Q19 20 23 17" stroke="rgba(255,255,255,.6)" stroke-width="1.5" fill="none" stroke-linecap="round"/>`;
  const el = document.createElement('div');
  el.style.cssText = `cursor:pointer;filter:drop-shadow(0 0 ${sz*.3}px ${col})`;
  el.innerHTML = `<svg xmlns="http://www.w3.org/2000/svg" width="${sz}" height="${sz}" viewBox="0 0 30 30">
    <circle cx="15" cy="15" r="13" fill="${col}" fill-opacity=".88"/>${waves}</svg>`;
  _addMk(eid, lat, lon, el, _popFlood(ev));
}

function _cycloneMk(ev) {
  const { centroid_lat:lat, centroid_lon:lon, severity_color:col,
          category:cat='TS', event_id:eid, max_wind_kt:wkt=35 } = ev;
  if (!lat || !lon) return;
  const major = ['3','4','5'].includes(String(cat));
  const sz = major ? 50 : 34; const sw = major ? 2.6 : 1.8;
  const el = document.createElement('div');
  el.style.cssText = `cursor:pointer;filter:drop-shadow(0 0 ${sz*.15}px ${col}) drop-shadow(0 0 ${sz*.35}px ${_rgba(col,.4)})`;
  el.innerHTML = `<svg xmlns="http://www.w3.org/2000/svg" width="${sz}" height="${sz}" viewBox="0 0 50 50">
    <circle cx="25" cy="25" r="22" fill="${col}" fill-opacity=".07" stroke="${col}" stroke-width="${sw}" opacity=".65"/>
    <circle cx="25" cy="25" r="5" fill="${col}" fill-opacity=".8"/>
    <circle cx="25" cy="25" r="2" fill="rgba(255,255,255,.85)"/>
    <g style="animation:cycloneSpin ${major?2.2:4}s linear infinite;transform-origin:25px 25px">
      <path d="M25 4 A21 21 0 0 1 44 21" fill="none" stroke="${col}" stroke-width="${sw}" stroke-linecap="round" opacity=".95"/>
      <path d="M46 25 A21 21 0 0 1 25 46" fill="none" stroke="${col}" stroke-width="${sw*.75}" stroke-linecap="round" opacity=".6"/>
      <path d="M25 46 A21 21 0 0 1 4 29" fill="none" stroke="${col}" stroke-width="${sw*.5}" stroke-linecap="round" opacity=".35"/>
    </g>
  </svg>`;
  _addMk(eid, lat, lon, el, _popCyclone(ev));
  _addCircle(lat, lon, Math.max(50000,wkt*3600), col, .04, col, .9, .28, [4,7]);
}

function _volcMk(ev) {
  const { centroid_lat:lat, centroid_lon:lon, severity_color:col, event_id:eid } = ev;
  if (!lat || !lon) return;
  const sz = 26;
  const el = document.createElement('div');
  el.style.cssText = `cursor:pointer;filter:drop-shadow(0 0 7px ${col})`;
  el.innerHTML = `<svg xmlns="http://www.w3.org/2000/svg" width="${sz}" height="${sz}" viewBox="0 0 26 26">
    <polygon points="13,2 24,23 2,23" fill="${col}" fill-opacity=".88" stroke="${col}" stroke-width=".8"/>
    <circle cx="13" cy="5.5" r="2.2" fill="rgba(255,210,80,.9)"/>
    <polygon points="13,7 20,21 6,21" fill="${_rgba(col,.35)}"/>
  </svg>`;
  _addMk(eid, lat, lon, el, _popVolc(ev));
}

function _swMk(ev) {
  const col = '#00c8e8'; const sz = 30;
  const el = document.createElement('div');
  el.style.cssText = `cursor:pointer;animation:swPulse 2.2s ease-in-out infinite;--sw:rgba(0,200,232,.5)`;
  el.innerHTML = `<svg xmlns="http://www.w3.org/2000/svg" width="${sz}" height="${sz}" viewBox="0 0 30 30">
    <circle cx="15" cy="15" r="13" fill="rgba(0,200,232,.08)" stroke="${col}" stroke-width="1.4" opacity=".8"/>
    <path d="M15 5 L18.5 12 L26 12 L20 16.5 L22.5 24 L15 20 L7.5 24 L10 16.5 L4 12 L11.5 12Z" fill="${col}" fill-opacity=".75"/>
  </svg>`;
  // Place near north pole as global event
  _addMk(ev.source_id||ev.event_id, 72, -15, el, _popSW(ev));
}

function _droughtMk(ev) {
  const { centroid_lat:lat, centroid_lon:lon, severity_color:col, event_id:eid } = ev;
  if (!lat || !lon) return;
  const sz = 20;
  const el = document.createElement('div');
  el.style.cssText = `cursor:pointer`;
  el.innerHTML = `<svg xmlns="http://www.w3.org/2000/svg" width="${sz}" height="${sz}" viewBox="0 0 20 20">
    <circle cx="10" cy="10" r="9" fill="${col}" fill-opacity=".75" stroke="${col}" stroke-width=".8"/>
    <path d="M6 13 Q10 7 14 13" fill="${_rgba(col,.3)}" stroke="rgba(255,255,255,.7)" stroke-width="1.1" fill-rule="evenodd"/>
    <line x1="10" y1="6" x2="10" y2="4" stroke="rgba(255,255,255,.8)" stroke-width="1.4" stroke-linecap="round"/>
    <line x1="5.5" y1="7" x2="4.5" y2="6" stroke="rgba(255,255,255,.55)" stroke-width="1.1" stroke-linecap="round"/>
    <line x1="14.5" y1="7" x2="15.5" y2="6" stroke="rgba(255,255,255,.55)" stroke-width="1.1" stroke-linecap="round"/>
  </svg>`;
  _addMk(eid, lat, lon, el, _popDrought(ev));
}

function _diseaseMk(ev) {
  const col = ev.severity_color || '#ec4899'; const sz = 20;
  if (!ev.centroid_lat || !ev.centroid_lon) return;
  const el = document.createElement('div');
  el.style.cssText = `cursor:pointer`;
  el.innerHTML = `<svg xmlns="http://www.w3.org/2000/svg" width="${sz}" height="${sz}" viewBox="0 0 20 20">
    <circle cx="10" cy="10" r="9" fill="${col}" fill-opacity=".8" stroke="${col}" stroke-width=".8"/>
    <circle cx="10" cy="10" r="3.5" fill="rgba(255,255,255,.8)"/>
    <circle cx="10" cy="10" r="1.5" fill="${col}"/>
    <circle cx="5.5" cy="6.5" r="1.3" fill="rgba(255,255,255,.55)"/>
    <circle cx="14.5" cy="6.5" r="1.3" fill="rgba(255,255,255,.55)"/>
    <circle cx="5.5" cy="13.5" r="1.3" fill="rgba(255,255,255,.55)"/>
    <circle cx="14.5" cy="13.5" r="1.3" fill="rgba(255,255,255,.55)"/>
  </svg>`;
  _addMk(ev.event_id, ev.centroid_lat, ev.centroid_lon, el, _popDisease(ev));
}


// ── LAYER / STYLE CONTROLS ────────────────────────────────────

function toggleMapLayer(name, visible) {
  if (!mapReady) return;
  VIS[name] = visible;
  const v = visible ? 'visible' : 'none';
  const map_lyr = {
    perimeters: [LYR.perim, LYR.perimFill],
    spread:     [LYR.s6fill,LYR.s6line,LYR.s12fill,LYR.s12line,LYR.s24fill,LYR.s24line],
    tracks:     [LYR.trk, LYR.trkGlow],
    heatmap:    [LYR.heat],
  };
  (map_lyr[name]||[]).forEach(id => {
    try { if (map.getLayer(id)) map.setLayoutProperty(id,'visibility',v); } catch(_){}
  });
}

function toggle3DTerrain(on) {
  if (!mapReady) return;
  if (on) {
    if (!map.getSource('mapbox-dem')) map.addSource('mapbox-dem',{ type:'raster-dem',url:'mapbox://mapbox.mapbox-terrain-dem-v1',tileSize:512,maxzoom:14 });
    map.setTerrain({ source:'mapbox-dem', exaggeration:1.5 });
    map.easeTo({ pitch:45, duration:600 });
  } else {
    map.setTerrain(null);
    map.easeTo({ pitch:0, duration:500 });
  }
}

function setMapStyle(name) {
  if (!map || name === ACTIVE_STYLE) return;
  ACTIVE_STYLE = name;
  mapReady = false;

  document.querySelectorAll('.ms-btn').forEach(b => b.classList.remove('active'));
  const btn = document.getElementById(`ms-${name}`);
  if (btn) btn.classList.add('active');

  const center = map.getCenter(); const zoom = map.getZoom();
  map.setStyle(STYLES[name]);
  map.once('style.load', () => {
    map.setCenter(center); map.setZoom(zoom);
    _onStyleReady();
    // Re-render with cached data
    if (window._lastEvents) _doRenderAll(window._lastEvents);
  });
}


// ── NAVIGATION ────────────────────────────────────────────────

function flyTo(lat, lon) {
  if (!mapReady) return;
  map.flyTo({ center:[lon,lat], zoom:Math.max(map.getZoom(),5), duration:900, essential:true });
}

function fitAll(events) {
  if (!mapReady || !events.length) return;
  const good = events.filter(e => e.centroid_lat && e.centroid_lon && !(e.centroid_lat===0 && e.centroid_lon===0));
  if (!good.length) return;
  if (good.length === 1) { map.flyTo({ center:[good[0].centroid_lon,good[0].centroid_lat], zoom:4 }); return; }
  const lons = good.map(e => e.centroid_lon);
  const lats = good.map(e => e.centroid_lat);
  map.fitBounds([[Math.min(...lons)-5,Math.min(...lats)-5],[Math.max(...lons)+5,Math.max(...lats)+5]],{ padding:50, maxZoom:4, duration:800 });
}


// ── POPUPS ────────────────────────────────────────────────────

function _popFire(ev) {
  const wx=ev.weather||{}; const aq=ev.air_quality||{};
  return `<div><div class="popup-name">${_e(ev.location?.name||'Fire Event')}</div>
    <div class="popup-row">FRP: <b>${Math.round(ev.total_frp||0)} MW</b> · ${ev.detection_count||0} detections</div>
    <div class="popup-row">Area: <b>~${Math.round(ev.area_km2||0)} km²</b> · ${ev.severity}</div>
    ${wx.wind_speed_kmh!=null?`<div class="popup-row">Wind: <b>${Math.round(wx.wind_speed_kmh)} km/h ${wx.wind_direction_label||''}</b></div>`:''}
    ${aq.aqi_label?`<div class="popup-row">AQI: <b style="color:${aq.aqi_color}">${aq.aqi_label}</b></div>`:''}
    ${ev.is_anomalous?'<div class="popup-warn">⚠ ANOMALOUS GROWTH DETECTED</div>':''}
    <button class="popup-action" onclick="window._openDetail('${ev.event_id}')">VIEW INTEL REPORT</button></div>`;
}
function _popQuake(ev) {
  return `<div><div class="popup-name">M${ev.magnitude} Earthquake</div>
    <div class="popup-row">${_e(ev.place||'')}</div>
    <div class="popup-row">Depth: <b>${ev.depth_km} km</b> · ${ev.mmi||'—'}</div>
    ${ev.tsunami_risk?'<div class="popup-warn">⚠ TSUNAMI POTENTIAL</div>':''}
    <button class="popup-action" onclick="window._openDetail('${ev.event_id}')">VIEW DETAILS</button></div>`;
}
function _popFlood(ev) {
  return `<div><div class="popup-name">${_e(ev.event_type||'Flood')}</div>
    <div class="popup-row">${_e(ev.area_desc||ev.location?.name||'')}</div>
    <div class="popup-row"><b>${ev.severity}</b> · ${ev.urgency||''} · ${ev.source_name||''}</div>
    <button class="popup-action" onclick="window._openDetail('${ev.event_id}')">VIEW DETAILS</button></div>`;
}
function _popCyclone(ev) {
  return `<div><div class="popup-name">${_e(ev.name||'Tropical Cyclone')} — Cat ${ev.category}</div>
    <div class="popup-row">Winds: <b>${ev.max_wind_kt||'?'} kt (${ev.max_wind_mph||'?'} mph)</b></div>
    ${ev.pressure_mb?`<div class="popup-row">Pressure: <b>${ev.pressure_mb} mb</b></div>`:''}
    <button class="popup-action" onclick="window._openDetail('${ev.event_id}')">VIEW DETAILS</button></div>`;
}
function _popVolc(ev) {
  return `<div><div class="popup-name">${_e(ev.name||'Volcano')}</div>
    <div class="popup-row">${_e(ev.location_str||ev.location?.name||'')}</div>
    <div class="popup-row">Alert: <b>${ev.alert_level||'—'}</b> · ${ev.severity}</div>
    <button class="popup-action" onclick="window._openDetail('${ev.event_id}')">VIEW DETAILS</button></div>`;
}
function _popSW(ev) {
  return `<div><div class="popup-name">${_e(ev.event_type||'Space Weather')}</div>
    <div class="popup-row">${_e(ev.headline||'')}</div>
    <div class="popup-row">Scale: <b>${ev.g_scale||'—'}</b> · Global impact</div>
    <button class="popup-action" onclick="window._openDetail('${ev.event_id||ev.source_id}')">VIEW DETAILS</button></div>`;
}
function _popDrought(ev) {
  return `<div><div class="popup-name">${_e(ev.drought_label||'Drought')}</div>
    <div class="popup-row">${_e(ev.state||ev.area_desc||'')}</div>
    <div class="popup-row">Category: <b>${ev.drought_cat||'—'}</b> · ${ev.severity}</div>
    <button class="popup-action" onclick="window._openDetail('${ev.event_id}')">VIEW DETAILS</button></div>`;
}
function _popDisease(ev) {
  return `<div><div class="popup-name">${_e(ev.disease_name||'Disease Outbreak')}</div>
    <div class="popup-row">${_e(ev.country||ev.location?.name||'')}</div>
    <div class="popup-row">Source: <b>WHO</b></div>
    <button class="popup-action" onclick="window._openDetail('${ev.event_id}')">VIEW DETAILS</button></div>`;
}


// ── HELPERS ───────────────────────────────────────────────────

// FIXED: anchor:'center', zero offset — element is perfectly centered on coordinate
function _addMk(id, lat, lon, el, popupHtml) {
  if (!mapReady || !map) return;
  if (isNaN(lat) || isNaN(lon)) return;
  const marker = new mapboxgl.Marker({ element:el, anchor:'center' })
    .setLngLat([lon, lat])
    .addTo(map);
  el.addEventListener('click', e => { e.stopPropagation(); _mkClick(id, lat, lon, popupHtml); });
  markersOnMap.push({ id, el, marker });
}

function _mkClick(id, lat, lon, html) {
  if (popupRef) { popupRef.remove(); popupRef = null; }
  popupRef = new mapboxgl.Popup({ closeButton:true, maxWidth:'285px', offset:8 })
    .setLngLat([lon,lat]).setHTML(html).addTo(map);
  document.querySelectorAll('.ev-card').forEach(c => c.classList.remove('selected'));
  const card = document.getElementById(`card-${id}`);
  if (card) { card.classList.add('selected'); card.scrollIntoView({ behavior:'smooth', block:'nearest' }); }
  window._openDetail(id);
}

// Add circle as a one-off GeoJSON source/layer
function _addCircle(lat, lon, radiusM, fillCol, fillOp, lineCol, lineW, lineOp, dash) {
  if (!mapReady) return;
  const uid = `c_${lat.toFixed(2)}_${lon.toFixed(2)}_${radiusM}`;
  if (map.getSource(uid)) return;
  const pts = 48; const km = radiusM/1000;
  const kpLat = 111.32; const kpLon = 111.32*Math.abs(Math.cos(lat*Math.PI/180))||1;
  const coords = Array.from({length:pts+1},(_,i)=>{
    const a=2*Math.PI*i/pts;
    return [lon+(km/kpLon)*Math.cos(a), lat+(km/kpLat)*Math.sin(a)];
  });
  try {
    map.addSource(uid, { type:'geojson', data:{ type:'Feature', geometry:{ type:'Polygon', coordinates:[coords] }, properties:{} }});
    map.addLayer({ id:`${uid}_f`, type:'fill', source:uid, paint:{ 'fill-color':fillCol,'fill-opacity':fillOp }});
    const lp = { 'line-color':lineCol,'line-width':lineW,'line-opacity':lineOp };
    if (dash?.length) lp['line-dasharray'] = dash;
    map.addLayer({ id:`${uid}_l`, type:'line', source:uid, paint:lp });
  } catch(_) {}
}

function _clearMarkers() {
  markersOnMap.forEach(({ marker }) => marker.remove());
  markersOnMap = [];
  if (popupRef) { popupRef.remove(); popupRef = null; }
  // Remove per-event circle layers/sources
  if (!mapReady) return;
  const style = map.getStyle();
  if (!style) return;
  (style.layers||[]).filter(l=>l.id.startsWith('c_')).forEach(l=>{ try{map.removeLayer(l.id);}catch(_){} });
  Object.keys(style.sources||{}).filter(s=>s.startsWith('c_')).forEach(s=>{ try{map.removeSource(s);}catch(_){} });
}

function _rgba(hex, a) {
  const h = hex.replace('#','');
  return `rgba(${parseInt(h.slice(0,2),16)},${parseInt(h.slice(2,4),16)},${parseInt(h.slice(4,6),16)},${a})`;
}
function _e(s) { const d=document.createElement('div'); d.textContent=s||''; return d.innerHTML; }

function _noMapFallback() {
  const el = document.getElementById('map');
  el.style.background = '#04060a';
  el.innerHTML = `<div style="position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);text-align:center;font-family:'JetBrains Mono',monospace;color:#3a5470;font-size:10px;letter-spacing:.12em;line-height:2.2">
    <div style="font-size:15px;color:#00c8e8;margin-bottom:10px">MAP REQUIRES MAPBOX TOKEN</div>
    <div>Add MAPBOX_TOKEN=pk... to your .env file</div>
    <div>Free account at <span style="color:#00c8e8">mapbox.com</span></div>
  </div>`;
}

// CSS keyframes injected at runtime for animated markers
const _kf = document.createElement('style');
_kf.textContent = `
@keyframes fireGlow      { 0%,100%{opacity:.92;transform:scale(1)}    50%{opacity:.6;transform:scale(.9)}  }
@keyframes anomalousGlow { 0%,100%{opacity:1;transform:scale(1)}      40%{opacity:.45;transform:scale(.84)} 80%{opacity:.9;transform:scale(1.06)} }
@keyframes ringPulse     { 0%{transform:scale(.7);opacity:.9}          100%{transform:scale(2.2);opacity:0}  }
@keyframes quakePulse    { 0%,100%{transform:rotate(45deg) scale(1)}   50%{transform:rotate(45deg) scale(1.14)} }
@keyframes cycloneSpin   { from{transform:rotate(0deg)} to{transform:rotate(360deg)} }
@keyframes swPulse       { 0%,100%{box-shadow:0 0 12px 4px var(--sw,rgba(0,200,232,.5))} 50%{box-shadow:0 0 28px 10px var(--sw,rgba(0,200,232,.3))} }
`;
document.head.appendChild(_kf);
