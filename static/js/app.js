'use strict';
// ═══════════════════════════════════════════════════════════
// CRISIS INTELLIGENCE v4  —  Application Core
// Fixes: OFFLINE status, SSE race, render timing
// ═══════════════════════════════════════════════════════════

let ALL_EVENTS    = [];
let SHOWN_EVENTS  = [];
let ACTIVE_HAZARD = 'all';
let ACTIVE_SORT   = 'severity';
let SEARCH_TERM   = '';
let CHIPS_ACTIVE  = { growing:false, critical:false, populated:false };
let FIRST_LOAD    = true;
let DRAWER_EID    = null;
let DRAWER_IDX    = 0;
let DATA_LOADED   = false;    // has first load succeeded?

const HZ_LABELS = {
  fire:'WILDFIRE', earthquake:'SEISMIC EVENT', flood:'FLOOD ALERT',
  hurricane:'TROPICAL CYCLONE', volcano:'VOLCANIC ERUPTION',
  space_weather:'SPACE WEATHER', drought:'DROUGHT', disease:'DISEASE OUTBREAK',
};
const SEV_RANK = { LOW:0, MODERATE:1, HIGH:2, CRITICAL:3 };

// ── BOOT ──────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  initMap();
  // Small delay to let Mapbox start loading before firing first data request
  setTimeout(loadData, 500);
  setInterval(loadData, 10 * 60 * 1000);
  connectSSE();
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape')  closeDrawer();
    if ((e.ctrlKey||e.metaKey) && e.key==='r') { e.preventDefault(); triggerRefresh(); }
    if (e.key === 'ArrowRight' && DRAWER_EID) navigateDrawer(1);
    if (e.key === 'ArrowLeft'  && DRAWER_EID) navigateDrawer(-1);
  });
});


// ── DATA LOADING ──────────────────────────────────────────────

async function loadData() {
  try {
    const [evRes, perimRes, trackRes, summRes] = await Promise.all([
      fetch('/api/events'),
      fetch('/api/perimeters'),
      fetch('/api/tracks'),
      fetch('/api/summary'),
    ]);

    if (!evRes.ok) throw new Error(`API ${evRes.status}`);

    const evData   = await evRes.json();
    const perim    = perimRes.ok  ? await perimRes.json()  : null;
    const tracks   = trackRes.ok  ? await trackRes.json()  : null;
    const summ     = summRes.ok   ? await summRes.json()   : {};

    ALL_EVENTS     = evData.events || [];
    window._lastEvents = ALL_EVENTS;
    DATA_LOADED    = true;

    updateMetrics(summ);
    applyFilters();

    // Feed map layers
    renderPerimeters(perim);
    renderTracks(tracks);
    renderHeatmap(ALL_EVENTS);
    renderSpread(ALL_EVENTS.filter(e => e.hazard_type==='fire'));

    // First load: fit map to all events
    if (FIRST_LOAD && ALL_EVENTS.length) {
      FIRST_LOAD = false;
      setTimeout(() => fitAll(ALL_EVENTS), 800);
    }

    // Show LIVE or STARTING status
    const mins = summ.last_updated
      ? Math.floor((Date.now() - new Date(summ.last_updated)) / 60000)
      : null;
    if (ALL_EVENTS.length === 0 && summ.pipeline_running) {
      _setLive(true, null);
      document.getElementById('liveLabel').textContent = 'STARTING';
    } else {
      _setLive(true, mins);
    }

    // Staleness warning
    const sw = document.getElementById('staleWarn');
    const sm = document.getElementById('staleMin');
    if (sw) {
      const stale = summ.is_stale && !summ.pipeline_running;
      sw.style.display = stale ? 'flex' : 'none';
      if (stale && summ.stale_minutes) sm.textContent = Math.round(summ.stale_minutes);
    }

  } catch (err) {
    console.error('[loadData]', err);
    // Only show OFFLINE if we've never gotten data
    // Don't show OFFLINE on first load - pipeline takes time
    // Don't spam notification on routine poll failures
    if (!DATA_LOADED) notify('Connecting to data pipeline…', false);
  }
}

function connectSSE() {
  const es = new EventSource('/api/stream');

  es.onmessage = e => {
    try {
      const s = JSON.parse(e.data);
      updateMetrics(s);
      // SSE says new data available — reload
      loadData();
    } catch(_) {}
  };

  // Don't set OFFLINE on SSE error — SSE disconnects are normal
  // The polling interval will keep data fresh
  es.onerror = () => {
    // Silently reconnect — browser handles this automatically
    // Only show offline if loadData also fails
  };
}


// ── METRICS BAR ───────────────────────────────────────────────

function updateMetrics(s) {
  _txt('mCrit',   s.critical_events ?? '—');
  _txt('mFires',  s.fires_total      ?? '—');
  _txt('mQuakes', s.earthquakes_total ?? '—');
  _txt('mFloods', s.floods_total      ?? '—');
  _txt('mHurr',   s.hurricanes_total  ?? '—');
  _txt('mVolc',   s.volcanoes_total   ?? '—');
  _txt('mFRP',    s.total_frp_mw != null ? Math.round(s.total_frp_mw) : '—');
  _txt('mMag',    s.earthquakes_max_mag > 0 ? `M${s.earthquakes_max_mag}` : '—');
  _txt('ftFRP',   s.total_frp_mw != null ? `${Math.round(s.total_frp_mw)} MW` : '— MW');

  if (s.last_updated) {
    const mins = Math.floor((Date.now() - new Date(s.last_updated)) / 60000);
    _txt('updTime', mins < 1 ? 'LIVE' : `${mins}m AGO`);
  }
}

function _setLive(ok, mins) {
  const dot   = document.getElementById('liveDot');
  const label = document.getElementById('liveLabel');
  if (dot)   dot.classList.toggle('off', !ok);
  if (!label) return;
  if (!ok)    { label.textContent = 'OFFLINE'; return; }
  label.textContent = (mins === null || mins === undefined) ? 'LIVE'
                    : mins < 1 ? 'LIVE'
                    : `LIVE · ${mins}m`;
}


// ── FILTERS ───────────────────────────────────────────────────

function setHazard(type) {
  ACTIVE_HAZARD = type;
  document.querySelectorAll('.hz-tab').forEach(b => b.classList.toggle('active', b.dataset.h === type));
  applyFilters();
}

function setSort(sort) {
  ACTIVE_SORT = sort;
  document.querySelectorAll('.sort-btn').forEach(b => b.classList.toggle('active', b.dataset.s === sort));
  applyFilters();
}

function onSearch(val) {
  SEARCH_TERM = (val||'').toLowerCase().trim();
  const clr = document.getElementById('searchClear');
  if (clr) clr.style.display = SEARCH_TERM ? 'block' : 'none';
  applyFilters();
}

function clearSearch() {
  const inp = document.getElementById('searchInput');
  if (inp) inp.value = '';
  onSearch('');
}

function toggleChip(name) {
  CHIPS_ACTIVE[name] = !CHIPS_ACTIVE[name];
  const el = document.getElementById(`chip${name[0].toUpperCase()+name.slice(1)}`);
  if (el) el.classList.toggle('active', CHIPS_ACTIVE[name]);
  applyFilters();
}

function applyFilters() {
  let ev = ALL_EVENTS;

  if (ACTIVE_HAZARD !== 'all') ev = ev.filter(e => e.hazard_type === ACTIVE_HAZARD);

  if (SEARCH_TERM) {
    ev = ev.filter(e => {
      const txt = [
        e.location?.name, e.place, e.area_desc, e.name,
        e.location_str, e.country, e.disease_name,
        ...(e.explanation?.tags||[])
      ].filter(Boolean).join(' ').toLowerCase();
      return txt.includes(SEARCH_TERM);
    });
  }

  if (CHIPS_ACTIVE.growing)   ev = ev.filter(e => e.is_growing || e.is_anomalous);
  if (CHIPS_ACTIVE.critical)  ev = ev.filter(e => e.severity==='CRITICAL' || e.severity==='HIGH');
  if (CHIPS_ACTIVE.populated) ev = ev.filter(e => (e.pop_10km||0) > 5000);

  // Sort
  if (ACTIVE_SORT === 'recent') {
    ev = [...ev].sort((a,b) => (b.last_updated||'').localeCompare(a.last_updated||''));
  } else if (ACTIVE_SORT === 'frp') {
    ev = [...ev].sort((a,b) => (b.total_frp||0) - (a.total_frp||0));
  } else {
    ev = [...ev].sort((a,b) => {
      const d = SEV_RANK[b.severity||'LOW'] - SEV_RANK[a.severity||'LOW'];
      return d !== 0 ? d : (b.severity_score||0) - (a.severity_score||0);
    });
  }

  SHOWN_EVENTS = ev;
  _txt('epCount', ev.length);
  renderSidebar(ev);
  renderAll(ev);
  renderSpread(ev.filter(e => e.hazard_type==='fire'));
  renderHeatmap(ACTIVE_HAZARD==='all' || ACTIVE_HAZARD==='fire' ? ALL_EVENTS : []);
}


// ── SIDEBAR ───────────────────────────────────────────────────

function renderSidebar(events) {
  const scroll = document.getElementById('epScroll');
  if (!scroll) return;
  if (!events.length) {
    scroll.innerHTML = `<div class="ep-empty"><p>No events match current filters</p></div>`;
    return;
  }
  scroll.innerHTML = events.map(_cardHTML).join('');
}

function _cardHTML(ev) {
  const type = ev.hazard_type;
  const loc  = ev.location?.name || ev.place || ev.area_desc || ev.name || ev.location_str || 'Unknown';
  const tags = (ev.explanation?.tags||[]).slice(0,4);
  const lat  = ev.centroid_lat || 0;
  const lon  = ev.centroid_lon || 0;
  const aq   = ev.air_quality  || {};

  let data = '';
  if (type==='fire') {
    const wx = ev.weather||{};
    data = `<div class="ev-datum"><small>FRP</small>${Math.round(ev.total_frp||0)} MW</div>
            <div class="ev-datum"><small>DET</small>${ev.detection_count||0}</div>
            <div class="ev-datum"><small>AREA</small>${Math.round(ev.area_km2||0)} km²</div>
            ${wx.wind_speed_kmh!=null?`<div class="ev-datum"><small>WIND</small>${Math.round(wx.wind_speed_kmh)} km/h</div>`:''}
            ${aq.aqi_label?`<div class="ev-datum"><small>AQI</small><span style="color:${aq.aqi_color}">${aq.aqi_label}</span></div>`:''}`;
  } else if (type==='earthquake') {
    data = `<div class="ev-datum"><small>MAG</small>M${ev.magnitude||'?'}</div>
            <div class="ev-datum"><small>DEPTH</small>${ev.depth_km||'?'} km</div>
            <div class="ev-datum"><small>MMI</small>${(ev.mmi||'—').split(' ')[0]}</div>
            ${ev.felt?`<div class="ev-datum"><small>FELT</small>${(ev.felt||0).toLocaleString()}</div>`:''}`;
  } else if (type==='flood') {
    data = `<div class="ev-datum"><small>TYPE</small>${ev.is_flash?'FLASH':'RIVER'}</div>
            <div class="ev-datum"><small>URGENCY</small>${(ev.urgency||'—').toUpperCase()}</div>
            <div class="ev-datum"><small>SRC</small>${ev.source_name||'—'}</div>`;
  } else if (type==='hurricane') {
    data = `<div class="ev-datum"><small>CAT</small>${_catLbl(ev.category)}</div>
            <div class="ev-datum"><small>WIND</small>${ev.max_wind_kt||'?'} kt</div>
            <div class="ev-datum"><small>BASIN</small>${(ev.basin||'').split('/')[0].trim()}</div>`;
  } else if (type==='volcano') {
    data = `<div class="ev-datum"><small>ALERT</small>${ev.alert_level||'—'}</div>
            <div class="ev-datum"><small>LOC</small>${(ev.location_str||ev.location?.name||'—').slice(0,18)}</div>`;
  } else if (type==='space_weather') {
    data = `<div class="ev-datum"><small>SCALE</small>${ev.g_scale||'—'}</div>
            <div class="ev-datum"><small>TYPE</small>${(ev.event_type||'—').split(' ')[0]}</div>`;
  } else if (type==='drought') {
    data = `<div class="ev-datum"><small>CAT</small>${ev.drought_cat||'—'}</div>
            <div class="ev-datum"><small>AREA</small>${(ev.state||ev.area_desc||'—').slice(0,16)}</div>`;
  } else if (type==='disease') {
    data = `<div class="ev-datum"><small>DISEASE</small>${(ev.disease_name||'Outbreak').slice(0,14)}</div>
            <div class="ev-datum"><small>COUNTRY</small>${(ev.country||'—').slice(0,14)}</div>`;
  }

  const tagBadges = tags.map(t =>
    `<span class="ev-tag ${t.replace(/[^a-z0-9-]/g,'')}">${_esc(t)}</span>`
  ).join('');

  return `<div class="ev-card ${ev.severity}" id="card-${ev.event_id}"
    onclick="onCard('${ev.event_id}',${lat},${lon})">
    <div class="ev-top">
      <div>
        <div class="ev-hz">${HZ_LABELS[type]||type.toUpperCase()}</div>
        <div class="ev-loc">${_esc(loc)}</div>
      </div>
      <span class="ev-sev ${ev.severity}">${ev.severity}</span>
    </div>
    <div class="ev-data">${data}</div>
    ${tagBadges ? `<div class="ev-tags">${tagBadges}</div>` : ''}
  </div>`;
}

function onCard(id, lat, lon) {
  document.querySelectorAll('.ev-card').forEach(c => c.classList.remove('selected'));
  document.getElementById(`card-${id}`)?.classList.add('selected');
  if (lat !== 0 || lon !== 0) flyTo(lat, lon);
  openDrawer(id);
}


// ── INTEL DRAWER ──────────────────────────────────────────────

window._openDetail = function(id) { openDrawer(id); };

async function openDrawer(id) {
  let ev = ALL_EVENTS.find(e => e.event_id === id);
  try {
    const r = await fetch(`/api/events/${id}`);
    if (r.ok) ev = await r.json();
  } catch(_) {}
  if (!ev) return;

  DRAWER_EID = id;
  DRAWER_IDX = SHOWN_EVENTS.findIndex(e => e.event_id === id);

  _txt('railType', (HZ_LABELS[ev.hazard_type]||ev.hazard_type||'').slice(0,8));
  document.getElementById('drawerBody').innerHTML = _drawerHTML(ev);
  document.getElementById('drawerScrim').classList.add('open');
  document.getElementById('intelDrawer').classList.add('open');
  _updateNavArrows();

  document.querySelectorAll('.ev-card').forEach(c => c.classList.remove('selected'));
  document.getElementById(`card-${id}`)?.classList.add('selected');
}

function navigateDrawer(dir) {
  const ni = DRAWER_IDX + dir;
  if (ni < 0 || ni >= SHOWN_EVENTS.length) return;
  const e = SHOWN_EVENTS[ni];
  flyTo(e.centroid_lat||0, e.centroid_lon||0);
  openDrawer(e.event_id);
}

function _updateNavArrows() {
  const p = document.getElementById('railPrev');
  const n = document.getElementById('railNext');
  if (p) p.style.opacity = DRAWER_IDX > 0 ? '1' : '0.25';
  if (n) n.style.opacity = DRAWER_IDX < SHOWN_EVENTS.length-1 ? '1' : '0.25';
}

function closeDrawer() {
  document.getElementById('drawerScrim')?.classList.remove('open');
  document.getElementById('intelDrawer')?.classList.remove('open');
  document.querySelectorAll('.ev-card').forEach(c => c.classList.remove('selected'));
  DRAWER_EID = null;
}


// ── DRAWER CONTENT ─────────────────────────────────────────────

function _drawerHTML(ev) {
  const type = ev.hazard_type;
  const loc  = ev.location?.name||ev.place||ev.area_desc||ev.name||ev.location_str||'Unknown';
  const lat  = ev.centroid_lat||0; const lon = ev.centroid_lon||0;
  const expl = ev.explanation||{};

  let html = `
  <div class="d-hdr">
    <div class="d-sev-row">
      <span class="ev-sev ${ev.severity}">${ev.severity}</span>
      <span class="d-score">${(ev.severity_score||0).toFixed(0)} / 100</span>
      <div class="d-sev-bar"><div class="d-sev-fill" style="width:${ev.severity_score||0}%;background:${ev.severity_color}"></div></div>
    </div>
    <div class="d-title">${_esc(loc)}</div>
    <div class="d-meta">${lat.toFixed(4)}°N ${lon.toFixed(4)}° · ${ev.location?.country||''} · ${ev.source_name||''}</div>
    <div class="d-time">Updated: ${_fmtTime(ev.last_updated)} · Detected: ${_fmtTime(ev.first_detected)}</div>
  </div>`;

  if (type==='fire')          html += _sFire(ev);
  else if (type==='earthquake') html += _sQuake(ev);
  else if (type==='flood')    html += _sFlood(ev);
  else if (type==='hurricane') html += _sHurricane(ev);
  else if (type==='volcano')  html += _sVolcano(ev);
  else if (type==='space_weather') html += _sSW(ev);
  else if (type==='drought')  html += _sDrought(ev);
  else if (type==='disease')  html += _sDisease(ev);

  const aq = ev.air_quality||{};
  if (['fire','volcano'].includes(type) && aq.pm2_5 != null) html += _sAQ(aq);

  const wx = ev.weather||{};
  if (['fire','hurricane','volcano'].includes(type) && wx.temperature_c != null) html += _sWx(wx);

  if (ev.pop_10km != null) html += _sPop(ev);
  if (type==='fire' && ev.spread_zones?.features?.length) html += _sSpread(ev.spread_zones);
  if (type==='hurricane' && ev.track_points?.length) html += _sTrack(ev.track_points);
  if (expl.summary) html += _sIntel(expl);

  return html;
}

function _sFire(ev) {
  return `<div class="d-sec"><div class="d-sec-hd">FIRE INTELLIGENCE</div>
    <div class="d-grid">
      <div class="d-cell"><span class="d-cell-lbl">TOTAL FRP</span><span class="d-cell-val v-fire">${Math.round(ev.total_frp||0)} MW</span></div>
      <div class="d-cell"><span class="d-cell-lbl">DETECTIONS</span><span class="d-cell-val">${ev.detection_count||0}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">AREA</span><span class="d-cell-val">${Math.round(ev.area_km2||0)} km²</span></div>
      <div class="d-cell"><span class="d-cell-lbl">BRIGHTNESS</span><span class="d-cell-val">${Math.round(ev.max_brightness||0)} K</span></div>
      <div class="d-cell"><span class="d-cell-lbl">GROWTH</span><span class="d-cell-val ${ev.is_growing?'v-amber':''}">${ev.growth_rate>0?'+':''}${(ev.growth_rate||0).toFixed(1)} MW/h</span></div>
      <div class="d-cell"><span class="d-cell-lbl">CONFIDENCE</span><span class="d-cell-val">${Math.round(ev.avg_confidence||0)}%</span></div>
      ${ev.is_anomalous?'<div class="d-cell"><span class="d-cell-lbl">STATUS</span><span class="d-cell-val sm" style="color:#ef4444">ANOMALOUS GROWTH</span></div>':''}
      ${(ev.data_sources||[]).length?`<div class="d-cell" style="grid-column:1/-1"><span class="d-cell-lbl">DATA SOURCES</span><span class="d-cell-val sm">${_esc((ev.data_sources||[]).join(' · '))}</span></div>`:''}
    </div></div>`;
}

function _sQuake(ev) {
  const ts = ev.tsunami_risk?`<div class="tsunami-alert">TSUNAMI POTENTIAL — Shallow high-magnitude event. Monitor PTWC advisories.</div>`:'';
  const url = ev.source_url?`<div style="margin-top:8px"><a href="${ev.source_url}" target="_blank" class="src-link">OPEN USGS / EMSC PAGE</a></div>`:'';
  return `<div class="d-sec">${ts}<div class="d-sec-hd">SEISMIC DATA</div>
    <div class="d-grid">
      <div class="d-cell"><span class="d-cell-lbl">MAGNITUDE</span><span class="d-cell-val v-fire">M${ev.magnitude}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">DEPTH</span><span class="d-cell-val">${ev.depth_km} km</span></div>
      <div class="d-cell"><span class="d-cell-lbl">INTENSITY</span><span class="d-cell-val sm">${ev.mmi||'—'}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">FELT</span><span class="d-cell-val">${(ev.felt||0).toLocaleString()}</span></div>
      ${ev.alert&&ev.alert!=='none'?`<div class="d-cell"><span class="d-cell-lbl">PAGER</span><span class="d-cell-val sm" style="text-transform:uppercase">${ev.alert}</span></div>`:''}
    </div>${url}</div>`;
}

function _sFlood(ev) {
  return `<div class="d-sec"><div class="d-sec-hd">FLOOD DATA</div>
    <div class="d-grid">
      <div class="d-cell"><span class="d-cell-lbl">TYPE</span><span class="d-cell-val sm">${_esc(ev.event_type||'Flood')}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">FLASH</span><span class="d-cell-val sm">${ev.is_flash?'YES':'NO'}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">URGENCY</span><span class="d-cell-val sm">${ev.urgency||'—'}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">CERTAINTY</span><span class="d-cell-val sm">${ev.certainty||'—'}</span></div>
    </div>
    ${ev.description?`<div style="margin-top:10px;font-family:'DM Sans',sans-serif;font-size:11.5px;color:#7a9bb8;line-height:1.6">${_esc(ev.description.slice(0,500))}</div>`:''}
  </div>`;
}

function _sHurricane(ev) {
  const cl={'TD':'Tropical Depression','TS':'Tropical Storm','1':'Category 1','2':'Category 2','3':'Category 3 Major','4':'Category 4 Major','5':'Category 5 Major'}[ev.category]||ev.category;
  return `<div class="d-sec"><div class="d-sec-hd">CYCLONE DATA</div>
    <div class="d-grid">
      <div class="d-cell" style="grid-column:1/-1"><span class="d-cell-lbl">CLASS</span><span class="d-cell-val sm">${_esc(cl)}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">MAX WIND</span><span class="d-cell-val v-fire">${ev.max_wind_kt||'?'} kt</span></div>
      <div class="d-cell"><span class="d-cell-lbl">MAX WIND</span><span class="d-cell-val">${ev.max_wind_mph||'?'} mph</span></div>
      ${ev.pressure_mb?`<div class="d-cell"><span class="d-cell-lbl">PRESSURE</span><span class="d-cell-val">${ev.pressure_mb} mb</span></div>`:''}
      <div class="d-cell"><span class="d-cell-lbl">BASIN</span><span class="d-cell-val sm">${_esc(ev.basin||'—')}</span></div>
    </div></div>`;
}

function _sVolcano(ev) {
  const alertC={'Red':'#ef4444','Orange':'#f97316','Yellow':'#f59e0b','Green':'#10b981'}[ev.alert_level]||'#f59e0b';
  return `<div class="d-sec"><div class="d-sec-hd">VOLCANIC ACTIVITY</div>
    <div class="d-grid">
      <div class="d-cell"><span class="d-cell-lbl">VOLCANO</span><span class="d-cell-val sm">${_esc(ev.name||'—')}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">ALERT</span><span class="d-cell-val sm" style="color:${alertC}">${ev.alert_level||'—'}</span></div>
    </div>
    ${ev.activity?`<div style="margin-top:10px;font-family:'DM Sans',sans-serif;font-size:11.5px;color:#7a9bb8;line-height:1.6">${_esc(ev.activity.slice(0,400))}</div>`:''}
  </div>`;
}

function _sSW(ev) {
  return `<div class="d-sec"><div class="d-sec-hd">SPACE WEATHER</div>
    <div class="d-grid">
      <div class="d-cell"><span class="d-cell-lbl">STORM SCALE</span><span class="d-cell-val v-cyan">${ev.g_scale||'—'}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">TYPE</span><span class="d-cell-val sm">${_esc(ev.event_type||'—')}</span></div>
      ${ev.kp_index!=null?`<div class="d-cell"><span class="d-cell-lbl">Kp INDEX</span><span class="d-cell-val">${ev.kp_index}</span></div>`:''}
      <div class="d-cell"><span class="d-cell-lbl">IMPACT</span><span class="d-cell-val sm">GLOBAL</span></div>
    </div>
    ${ev.description?`<div style="margin-top:10px;font-family:'DM Sans',sans-serif;font-size:11.5px;color:#7a9bb8;line-height:1.6">${_esc(ev.description.slice(0,350))}</div>`:''}
    <div class="disclaimer">Power grids, satellite ops, GPS and HF radio may be affected at high latitudes.</div>
  </div>`;
}

function _sDrought(ev) {
  return `<div class="d-sec"><div class="d-sec-hd">DROUGHT CONDITIONS</div>
    <div class="d-grid">
      <div class="d-cell"><span class="d-cell-lbl">CATEGORY</span><span class="d-cell-val v-amber">${ev.drought_cat||'—'}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">LABEL</span><span class="d-cell-val sm">${_esc(ev.drought_label||'—')}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">REGION</span><span class="d-cell-val sm">${_esc(ev.state||'—')}</span></div>
    </div></div>`;
}

function _sDisease(ev) {
  return `<div class="d-sec"><div class="d-sec-hd">DISEASE OUTBREAK</div>
    <div class="d-grid">
      <div class="d-cell"><span class="d-cell-lbl">DISEASE</span><span class="d-cell-val sm v-pink">${_esc(ev.disease_name||'—')}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">COUNTRY</span><span class="d-cell-val sm">${_esc(ev.country||'—')}</span></div>
    </div>
    ${ev.headline?`<div style="margin-top:10px;font-family:'DM Sans',sans-serif;font-size:11.5px;color:#7a9bb8;line-height:1.6">${_esc(ev.headline)}</div>`:''}
    ${ev.source_url?`<div style="margin-top:8px"><a href="${ev.source_url}" target="_blank" class="src-link">VIEW WHO REPORT</a></div>`:''}
  </div>`;
}

function _sAQ(aq) {
  const aqi = aq.us_aqi||0;
  const pct = Math.min(100,(aqi/500)*100);
  return `<div class="d-sec"><div class="d-sec-hd">AIR QUALITY</div>
    <div class="d-grid">
      ${aq.pm2_5!=null?`<div class="d-cell"><span class="d-cell-lbl">PM2.5</span><span class="d-cell-val">${aq.pm2_5} <span style="font-size:10px;font-family:'JetBrains Mono',monospace">µg/m³</span></span></div>`:''}
      ${aq.pm10!=null?`<div class="d-cell"><span class="d-cell-lbl">PM10</span><span class="d-cell-val">${aq.pm10} <span style="font-size:10px;font-family:'JetBrains Mono',monospace">µg/m³</span></span></div>`:''}
      ${aq.us_aqi!=null?`<div class="d-cell"><span class="d-cell-lbl">US AQI</span><span class="d-cell-val" style="color:${aq.aqi_color}">${aq.us_aqi}</span></div>`:''}
    </div>
    ${aq.us_aqi!=null?`<div class="aq-bar-bg"><div class="aq-bar-ptr" style="left:calc(${pct}% - 1px)"></div></div>
    <div style="margin-top:5px;font-family:'JetBrains Mono',monospace;font-size:9px;display:flex;align-items:center;gap:6px">
      <span class="aq-dot" style="background:${aq.aqi_color}"></span>
      <span style="color:${aq.aqi_color}">${aq.aqi_label||'Unknown'}</span>
    </div>`:''}
  </div>`;
}

function _sWx(wx) {
  return `<div class="d-sec"><div class="d-sec-hd">WEATHER CONDITIONS</div>
    <div class="d-grid">
      <div class="d-cell"><span class="d-cell-lbl">TEMP</span><span class="d-cell-val">${wx.temperature_c}°C</span></div>
      <div class="d-cell"><span class="d-cell-lbl">HUMIDITY</span><span class="d-cell-val ${wx.humidity_pct<30?'v-red':''}">${wx.humidity_pct}%</span></div>
      <div class="d-cell"><span class="d-cell-lbl">WIND</span><span class="d-cell-val ${wx.wind_speed_kmh>40?'v-amber':''}">${Math.round(wx.wind_speed_kmh||0)} km/h</span></div>
      <div class="d-cell"><span class="d-cell-lbl">DIR</span><span class="d-cell-val sm">${wx.wind_direction_label||'—'}</span></div>
      <div class="d-cell"><span class="d-cell-lbl">PRECIP</span><span class="d-cell-val">${wx.precipitation_mm||0} mm</span></div>
      <div class="d-cell"><span class="d-cell-lbl">CONDITIONS</span><span class="d-cell-val sm">${_esc(wx.condition||'—')}</span></div>
    </div>
    <div style="margin-top:8px;display:flex;align-items:center;gap:10px">
      <span style="font-family:'JetBrains Mono',monospace;font-size:8px;color:#3a5470;letter-spacing:.12em">FIRE WX RISK</span>
      <span class="fwr-chip ${wx.fire_weather_risk||'UNKNOWN'}">${wx.fire_weather_risk||'UNKNOWN'}</span>
    </div></div>`;
}

function _sPop(ev) {
  return `<div class="d-sec"><div class="d-sec-hd">POPULATION EXPOSURE</div>
    <div class="pop-cards">
      <div class="pop-card"><span class="pop-card-lbl">WITHIN 10 KM</span><span class="pop-card-val">${_pop(ev.pop_10km)}</span></div>
      <div class="pop-card"><span class="pop-card-lbl">WITHIN 50 KM</span><span class="pop-card-val">${_pop(ev.pop_50km)}</span></div>
    </div></div>`;
}

function _sSpread(sz) {
  const chips = [...(sz.features||[])].sort((a,b)=>(a.properties?.hours||0)-(b.properties?.hours||0)).map(f=>`
    <div class="sp-chip">
      <span class="sp-chip-h">+${f.properties?.horizon||'?'}</span>
      <span class="sp-chip-val">${f.properties?.spread_km||0}</span>
      <span class="sp-chip-u"> km · ${f.properties?.rate_kmh||0} km/h</span>
    </div>`).join('');
  return `<div class="d-sec"><div class="d-sec-hd">SPREAD FORECAST — WIND ADVECTED</div>
    <div class="spread-row">${chips}</div>
    <div class="disclaimer">Analytical model only — not a physics-based fire spread simulation.</div>
  </div>`;
}

function _sTrack(pts) {
  const rows=pts.slice(0,8).map(p=>`<tr><td>+${p.tau}h</td><td>${(p.lat||0).toFixed(2)}°N</td><td>${(p.lon||0).toFixed(2)}°</td><td>${p.wind_kt||'—'} kt</td></tr>`).join('');
  return `<div class="d-sec"><div class="d-sec-hd">FORECAST TRACK</div>
    <table class="trk-table"><thead><tr><th>TIME</th><th>LAT</th><th>LON</th><th>WIND</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

function _sIntel(expl) {
  const alts=(expl.alternatives||[]).map(a=>`<div class="alt-item">${_esc(a)}</div>`).join('');
  return `<div class="d-sec"><div class="d-sec-hd">INTELLIGENCE ASSESSMENT</div>
    <div class="intel-box">
      <div class="intel-src"><div class="intel-dot"></div>AUTOMATED ANALYSIS ENGINE</div>
      <div class="intel-summary">${_esc(expl.summary||'')}</div>
      <div class="intel-sig">${_esc(expl.significance||'')}</div>
      <div class="conf-row">
        <span>CONFIDENCE ${expl.confidence||0}%</span>
        <div class="conf-bar"><div class="conf-fill" style="width:${expl.confidence||0}%"></div></div>
      </div>
      ${alts?`<div class="alt-block"><div class="alt-lbl">ALTERNATIVE EXPLANATIONS</div>${alts}</div>`:''}
    </div></div>`;
}


// ── ACTIONS ───────────────────────────────────────────────────

async function triggerRefresh() {
  const btn = document.getElementById('refreshBtn');
  if (btn) btn.classList.add('spin');
  try {
    const r = await fetch('/api/refresh', { method:'POST' });
    const d = await r.json();
    if (!d.ok) { notify(d.message||'Already running'); return; }
    notify('Pipeline refresh triggered');
    setTimeout(loadData, 4000);
  } catch(_) {
    notify('Refresh failed', true);
  } finally {
    setTimeout(() => btn?.classList.remove('spin'), 2500);
  }
}

async function exportCSV() {
  const qs = ACTIVE_HAZARD !== 'all' ? `?hazard=${ACTIVE_HAZARD}` : '';
  try {
    const r = await fetch(`/api/export/csv${qs}`);
    if (!r.ok) throw new Error();
    const blob = await r.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `crisis_intel_${new Date().toISOString().slice(0,10)}.csv`;
    a.click();
    notify('CSV exported');
  } catch(_) { notify('Export failed', true); }
}

function togglePane() {
  document.getElementById('eventPane')?.classList.toggle('collapsed');
}

function notify(msg, err=false) {
  const el = document.getElementById('notif');
  if (!el) return;
  el.textContent = msg;
  el.className = 'notif show' + (err ? ' err' : '');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 2800);
}


// ── UTILITIES ─────────────────────────────────────────────────

function _txt(id, val) { const el=document.getElementById(id); if(el) el.textContent=val; }
function _esc(s) { const d=document.createElement('div'); d.textContent=s||''; return d.innerHTML; }
function _pop(n) { if(!n) return '—'; if(n>=1e6) return `${(n/1e6).toFixed(1)}M`; if(n>=1000) return `${Math.round(n/1000)}K`; return String(n); }
function _catLbl(c) { return {'TD':'T-DEP','TS':'T-STORM','1':'CAT 1','2':'CAT 2','3':'CAT 3','4':'CAT 4','5':'CAT 5'}[c]||c; }
function _fmtTime(iso) {
  if (!iso) return '—';
  try {
    const d=new Date(iso); const p=n=>String(n).padStart(2,'0');
    return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())} (${p(d.getUTCHours())}:${p(d.getUTCMinutes())} UTC)`;
  } catch(_) { return iso; }
}
