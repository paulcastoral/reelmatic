/*%%ICONS%%*/
const ic = n => ICON[n] || '';
const $ = s => document.querySelector(s);
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const T = {bg0: css('--bg0'), s1: css('--s1'), s2: css('--s2'), text: css('--text'), text2: css('--text2'), text3: css('--text3'),
           accent: css('--accent'), audio: css('--audio'), danger: css('--danger'), mono: '"Geist Mono", ui-monospace, Menlo, monospace'};
const rgba = (hex, a) => { const n = parseInt(hex.slice(1), 16); return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`; };
const V = $('#v'), C = $('#tl'), X = C.getContext('2d');
let S = {videos: [], settings: {}, busy: 0, out: ''};
let openedN = null;
let cur = null;          // full record of selected video
let curId = null, loadedSrc = null;
let inPt = null, outPt = null;
let view = {a: 0, b: 1};  // visible window in seconds
let dragging = false, hoverT = null;
const thumbs = {};       // n -> Image

// ---------------------------------------------------------------- helpers
const api = async (path, body) => {
  const r = await fetch(path, body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
};
const fmt = (t, frac = 2) => {
  if (t == null || isNaN(t)) return '–';
  t = +t.toFixed(frac);                    // round first, or 59.998 shows as "0:60.00"
  const h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), s = t % 60;
  const ss = s.toFixed(frac).padStart(frac ? 3 + frac : 2, '0');
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + ss;
};
const dur = () => (cur && cur.info && cur.info.duration) || V.duration || 0;
const fps = () => (cur && cur.info && cur.info.fps) || 30;
let toastT;
const toast = msg => { const t = $('#toast'); t.textContent = msg; t.classList.add('on'); clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove('on'), 1800); };
const flash = () => { const f = $('#flash'); f.style.transition = 'none'; f.style.opacity = .35; requestAnimationFrame(() => { f.style.transition = 'opacity .35s'; f.style.opacity = 0; }); };
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const pref = patch => { Object.assign(S.settings, patch); api('/api/settings', patch).catch(() => {}); };   // how the window was left
const modalOpen = () => ['#askM', '#ixM', '#help'].some(s => $(s).classList.contains('on'));
// a mouse click shouldn't leave the button focused (it would get a ring, and Enter would press it again)
document.addEventListener('click', e => { const b = e.detail && e.target.closest('button'); if (b) b.blur(); });

// ---------------------------------------------------------------- polling
let uiReady = false;
function restoreUi() {                   // tab, video list and corner preview, as you left them
  const st = S.settings;
  pipOn = st.ui_pip !== false;
  if (st.ui_side === false) toggleSide(false, true);
  if (st.ui_pane && st.ui_pane !== 'grabs') setPane(st.ui_pane, true);
}
async function poll() {
  try {
    S = await api('/api/state');
    if (!uiReady) { uiReady = true; restoreUi(); }
    renderSide(); renderTop();
    if (S.opened && S.opened.n !== openedN) {        // a video was just opened (Open With, Open video…)
      openedN = S.opened.n;
      if (S.opened.id && S.opened.n > 0 && S.videos.some(v => v.id === S.opened.id)) select(S.opened.id);
    }
    if (curId) {
      const id = curId, full = await api('/api/video/' + id);
      if (id !== curId) { setTimeout(poll, 50); return; }      // you switched videos while this was on its way
      const changed = JSON.stringify(full) !== JSON.stringify(cur);
      cur = full;
      if (changed) { applyVideo(); renderBin(); draw(); }
      loadWave();
      renderIx();
      if (pane === 'people') loadPeople(false);
    }
  } catch (e) { /* server restarting */ }
  const ix = cur && cur.ix && cur.ix.state;
  setTimeout(poll, S.busy || (cur && !['ready', 'error'].includes(cur.status)) || ix === 'running' || ix === 'queued' ? 700 : 2000);
}

const AUDIO_TIP = $('#bAudio').title;
function renderTop() {
  if (cur) { const noSound = !!cur.info && cur.info.has_audio === false; $('#bAudio').disabled = noSound; $('#bAudio').title = noSound ? 'This video has no sound' : AUDIO_TIP; }
  const ap = !!S.settings.autopick;
  $('#autoRow').style.display = ap ? '' : 'none';
  $('#lgAuto').style.display = ap ? '' : 'none';
  $('#busy').textContent = S.busy ? `Exporting ${S.busy}…` : '';
  const st = S.settings;
  document.querySelectorAll('#modeSeg button').forEach(b => b.classList.toggle('on', b.dataset.m === st.mode));
  document.querySelectorAll('#anchor button').forEach(b => b.classList.toggle('on', b.dataset.a === st.anchor));
  const lens = (st.clip_lengths || [5, 10]).slice(0, 3), keys = 'QWE';
  const html = lens.map((l, i) => `<button class="pad" data-len="${l}" title="Grab a ${l}-second clip"><span class="pk">${keys[i]}</span><span class="pl">${ic('film')}${l}s clip</span></button>`).join('');
  if ($('#lenBtns').dataset.h !== html) { $('#lenBtns').innerHTML = html; $('#lenBtns').dataset.h = html;
    $('#lenBtns').querySelectorAll('button').forEach(b => { b.onclick = () => grabLen(+b.dataset.len); armHover(b, () => +b.dataset.len); }); }
}

const STATUS = {idle: 'Click to load', wave: 'Waveform', queued: 'Waiting…', probing: 'Reading…', proxy: 'Making scrub copy', thumbs: 'Filmstrip', shots: 'Finding cuts', ready: '', error: 'Error'};
function renderSide() {
  const el = $('#vids');
  if (!S.videos.length) { el.innerHTML = '<div class="empty-side">No videos yet.</div>'; el.dataset.h = ''; return; }
  const html = S.videos.map(v => `
    <div class="vid ${v.id === curId ? 'on' : ''} ${v.status === 'idle' ? 'idle' : ''}" data-id="${v.id}" title="${esc(v.path)}">
      <button class="btn ghost icon x" data-x="1" title="Remove from the list — stops any work on it (your grabs are kept)" aria-label="Remove from list">${ic('x')}</button>
      <div class="n">${esc(v.name)}</div>
      <div class="s"><span class="${v.status === 'error' ? 'st-err' : ''}">${v.status === 'ready' ? (v.info ? fmt(v.info.duration, 0) + ' · ' + v.info.width + '×' + v.info.height : '') : STATUS[v.status] || v.status}</span><span>${v.n_grabs ? v.n_grabs + ' grabs' : ''}</span></div>
      ${v.progress != null && v.status !== 'ready' ? `<div class="bar"><i style="width:${(v.progress * 100).toFixed(1)}%"></i></div>` : ''}
    </div>`).join('');
  if (el.dataset.h === html) return;               // nothing changed: leave it alone
  el.innerHTML = html; el.dataset.h = html;
  el.querySelectorAll('.vid').forEach(d => d.onclick = e => {
    if (e.target.closest('[data-x]')) { e.stopPropagation(); removeVid(d.dataset.id); return; }
    select(d.dataset.id);
  });
}
function unloadCurrent() {
  curId = null; cur = null; loadedSrc = null; inPt = outPt = null;
  V.removeAttribute('src'); V.load(); P.removeAttribute('src'); P.load();
  for (const k in thumbs) delete thumbs[k];
  const ov = $('#overlay'); ov.style.display = 'flex';
  ov.innerHTML = '<div class="big">Open a video to start</div><div>Pick one from the list, use <b>Open video…</b>, or right-click a video in Finder → <b>Open With → Reelmatic</b>.</div>';
  $('#hud').innerHTML = ''; $('#hud').dataset.h = ''; renderBin(); draw();
  peopleFor = ''; peopleData = null; filmData = null; renderIx(); renderPeople && $('#people') && ($('#people').innerHTML = ''); $('#film').innerHTML = ''; $('#kw').innerHTML = ''; kwData = null; kwFor = '';
}
async function removeVid(id) {
  await api(`/api/video/${id}/remove`, {}).catch(() => {});
  S.videos = S.videos.filter(v => v.id !== id);
  if (id === curId) unloadCurrent();
  renderSide(); toast('Removed from the list — your grabs are still in the folder');
}
$('#bClearList').onclick = async () => {
  if (!S.videos.length) return;
  if (!await ask(`Remove all ${S.videos.length} videos from the list?<div class="asknote">Anything still being prepared stops. Your videos and grabs aren't touched.</div>`, 'Clear list')) return;
  await api('/api/clear', {}).catch(() => {});
  S.videos = []; unloadCurrent(); renderSide();
};

async function select(id) {
  if (id === curId) return;
  if (auPlaying) { AU.pause(); auPlaying = null; }
  wave = null; waveFor = null; waveKey = '';
  peopleFor = ''; selPerson = null; ixState = '';
  if (scope === 'video' && lastQ) { if (lastQ.startsWith('similar:')) { lastQ = ''; results = []; $('#q').value = ''; } setTimeout(() => runSearch(true), 0); }
  curId = id; cur = null; loadedSrc = null; inPt = outPt = null;
  for (const k in thumbs) delete thumbs[k];
  renderSide();
  api(`/api/video/${id}/prepare`, {}).catch(() => {});
  const full = await api('/api/video/' + id).catch(e => { toast(e.message); return null; });
  if (!full || id !== curId) return;                          // you'd already clicked another one
  cur = full;
  view = {a: 0, b: Math.max(1, dur())};
  applyVideo(); renderBin(); draw();
}

function applyVideo() {
  const ov = $('#overlay');
  if (!cur) return;
  const srcKey = cur.id + ':' + cur.play_kind;               // (a re-encoded copy is a new file at the same place)
  if (cur.play && loadedSrc !== srcKey) {
    loadedSrc = srcKey;
    V.src = `/media/${cur.id}/play?k=${cur.play_kind}`;
    P.src = V.src; P.load(); pipLast = null;
    V.load();
  }
  if (view.b <= 1 && dur() > 1) view = {a: 0, b: dur()};
  if (cur.status === 'error') {
    ov.style.display = 'flex';
    ov.innerHTML = `<div class="big">Couldn't open this video</div><div class="st-err">${esc(cur.msg)}</div>`;
  } else if (!cur.play) {
    ov.style.display = 'flex';
    ov.innerHTML = `<div class="big">${esc(cur.name)}</div><div>${esc(cur.msg || 'Getting ready…')}</div>` +
      (cur.progress != null ? `<div class="bar"><i style="width:${(cur.progress * 100).toFixed(1)}%"></i></div>` : '') +
      `<div class="fine">${/Repackaging/.test(cur.msg || '') ? 'Just moving it into a format the player opens — no quality change. ' : ''}Grabs always come from your original file.</div>`;
  } else ov.style.display = 'none';
  const sug = cur.suggest || {stills: [], clips: []};
  const n = sug.stills.length + sug.clips.length;
  $('#bAuto').textContent = cur.status === 'ready' ? `Grab all auto-picks (${sug.stills.length} stills, ${sug.clips.length} clips)` : 'Looking for auto-picks…';
  $('#bAuto').disabled = !n;
  const stat = (k, v, cls = '') => `<div class="stat ${cls}"><span>${k}</span><b class="${cls.includes('work') ? 'work' : ''}">${v}</b></div>`;
  const working = cur.status !== 'ready' && cur.status !== 'error';
  const hud = `<div class="fname" title="${esc(cur.path)}">${esc(cur.name)}</div>` + (cur.info ?
    stat('Length', fmt(cur.info.duration, 0)) + stat('Size', `${cur.info.width}×${cur.info.height}`) + stat('Frame rate', `${+cur.info.fps.toFixed(2)} fps`, 'opt-hide') +
    (cur.shots && cur.shots.length > 1 ? stat('Cuts', cur.shots.length - 1, 'opt-hide') : '') + (cur.info.has_audio === false ? stat('Sound', 'none', 'opt-hide') : '') : '') +
    (working ? stat('Preparing', (STATUS[cur.status] || cur.status) + (cur.progress != null ? ' ' + Math.round(cur.progress * 100) + '%' : ''), 'work') : '');
  if ($('#hud').dataset.h !== hud) { $('#hud').innerHTML = hud; $('#hud').dataset.h = hud; }
}

// ---------------------------------------------------------------- bin
let binFilter = 'all';
function renderBin() {
  const el = $('#grabs');
  const note = html => { el.innerHTML = html; el.dataset.h = ''; };
  $('#main').classList.toggle('nov', !cur);
  if (!cur) { note('<div class="binempty">Pick a video to see its grabs.</div>'); $('#gcount').textContent = ''; $('#binTabs').innerHTML = ''; return; }
  const all = [...cur.grabs].reverse();
  const n = k => all.filter(g => g.kind === k).length;
  $('#gcount').textContent = all.length || '';
  const tabs = [['all', 'All', all.length], ['still', 'Stills', n('still')], ['clip', 'Clips', n('clip')], ['audio', 'Audio', n('audio')]];
  $('#binTabs').innerHTML = tabs.map(([k, l, c]) => `<button data-f="${k}" class="${binFilter === k ? 'on' : ''}">${l}<em>${c}</em></button>`).join('');
  $('#binTabs').querySelectorAll('button').forEach(b => b.onclick = () => { binFilter = b.dataset.f; renderBin(); });
  const gs = binFilter === 'all' ? all : all.filter(g => g.kind === binFilter);
  if (!all.length) { note(`<div class="binempty">Nothing grabbed yet.<br>Scrub to a moment, then press <kbd>S</kbd> for a still, <kbd>Q</kbd> or <kbd>W</kbd> for a clip, or <kbd>A</kbd> for just the sound.<div class="fine">Files go to ${esc(cur.outdir)}</div></div>`); return; }
  if (!gs.length) { note(`<div class="binempty">No ${binFilter === 'audio' ? 'audio' : binFilter + 's'} yet.</div>`); return; }
  const cards = gs.map(g => {
    const th = g.thumb ? `background-image:url('/media/${cur.id}/grab/${g.thumb}')` : '';
    const isClip = g.kind === 'clip', isAud = g.kind === 'audio';
    const o = g.opts || {};
    const fmtTag = isAud ? (o.audio_format === 'mp3' ? 'MP3 320' : `${(o.audio_format || 'wav').toUpperCase()} ${o.audio_bits || 24}-bit`) + (o.audio_channels === 'mono' ? ' · mono' : '') + (o.audio_normalize ? ' · norm' : '')
      : g.kind === 'still' ? (o.still_format || 'png').toUpperCase() : !o.mode ? '' : o.mode === 'edit' ? (o.prores ? 'edit · ProRes' : 'edit · audio') : `${o.width}×${o.height}${o.pingpong ? ' · ping-pong' : ''}`;
    const tag = fmtTag ? `<span class="tag">${fmtTag}</span>` : '';
    const title = isAud ? `Audio ${(g.t1 - g.t0).toFixed(2)}s ${tag}` : isClip ? `Clip ${(g.t1 - g.t0).toFixed(1)}s ${tag}` : `Still ${tag}`;
    const when = g.kind !== 'still' ? `${fmt(g.t0)} → ${fmt(g.t1)}` : fmt(g.t0);
    const st = g.status === 'done' ? esc((g.file || '').split('/').pop()) : g.status === 'error' ? `<span class="st-err">${esc(g.msg || 'failed')}</span>` : g.status === 'working' ? 'exporting…' : 'waiting…';
    const playing = auPlaying === g.id;
    return `<div class="card" data-g="${g.id}">
      <div class="th" style="${th}">${g.status !== 'done' && g.status !== 'error' ? '<div class="spin"></div>' : ''}<span class="k ${isAud ? 'aud' : ''}">${ic(isAud ? 'wave' : isClip ? 'film' : 'camera')}</span></div>
      <div class="meta"><div class="a">${title}${g.auto ? '<span class="badge">auto</span>' : ''}</div><div class="b">${when}</div><div class="c">${st}</div></div>
      <div class="acts ${playing ? 'on' : ''}">${isAud && g.file ? `<button class="btn ghost icon play" data-act="play" title="${playing ? 'Stop' : 'Listen'}" aria-label="${playing ? 'Stop' : 'Listen'}">${ic(playing ? 'stop' : 'play')}</button><button class="btn ghost icon" data-act="sampler" title="Open in the Sample Picker (stems, chops, pads)" aria-label="Open in Sample Picker">${ic('pads')}</button>` : ''}${g.file ? `<button class="btn ghost icon" data-act="reveal" title="Show in Finder" aria-label="Show in Finder">${ic('folder')}</button>` : ''}<button class="btn ghost icon" data-act="del" title="Delete this grab and its file" aria-label="Delete">${ic('x')}</button></div>
    </div>`;
  }).join('');
  if (el.dataset.h === cards) return;                         // nothing new: leave it (and what you're pointing at) alone
  el.innerHTML = cards; el.dataset.h = cards;
  el.querySelectorAll('.card').forEach(c => {
    c.onclick = e => {
      const g = cur.grabs.find(x => x.id === c.dataset.g); if (!g) return;
      const act = (e.target.closest('[data-act]') || {}).dataset?.act;
      if (act === 'reveal') { api('/api/reveal', {path: g.file}); return; }
      if (act === 'play') { audition(g); return; }
      if (act === 'sampler') { api(`/api/video/${cur.id}/sampler`, {grab: g.id}).then(() => toast('Opening in the Sample Picker…')).catch(er => toast(er.message)); return; }
      if (act === 'del') { api(`/api/video/${cur.id}/delete`, {grab: g.id}).then(() => { cur.grabs = cur.grabs.filter(x => x.id !== g.id); renderBin(); draw(); }).catch(er => toast(er.message)); return; }
      seek(g.t0);
      if (g.kind !== 'still') { inPt = g.t0; outPt = g.t1; updInOut(); }
    };
  });
}

// ---- audition audio grabs
const AU = new Audio();
let auPlaying = null;
function audition(g, btn) {
  if (auPlaying === g.id) { AU.pause(); auPlaying = null; renderBin(); return; }
  V.pause(); AU.src = `/media/${cur.id}/file/${g.id}`; AU.currentTime = 0;
  AU.play().catch(() => toast("Couldn't play that file here — use the folder button to open it"));
  auPlaying = g.id; renderBin();
}
AU.addEventListener('ended', () => { auPlaying = null; renderBin(); });

// ---------------------------------------------------------------- grabbing
async function grab(kind, t0, t1) {
  if (!cur || !cur.play) return;
  try {
    const g = await api(`/api/video/${cur.id}/grab`, {kind, t0, t1});
    cur.grabs.push(g); renderBin(); draw(); flash();
    toast(kind === 'still' ? `Still at ${fmt(t0)}` : `${kind === 'audio' ? 'Audio' : 'Clip'} ${fmt(t0)} → ${fmt(t1)} (${(t1 - t0).toFixed(1)}s)`);
    S.busy++; renderTop();
  } catch (e) { toast(e.message); }
}
function windowFor(len) {
  const t = V.currentTime, d = dur(), a = S.settings.anchor || 'start';
  let s = a === 'start' ? t : a === 'end' ? t - len : t - len / 2;
  s = Math.max(0, Math.min(s, Math.max(0, d - len)));
  return [s, Math.min(d, s + len)];
}
const grabLen = len => { const [a, b] = windowFor(len); lastLen = len; grab('clip', a, b); };

// ---- end-of-clip preview (picture-in-picture in the corner)
const P = $('#pip');
let armLen = null, lastLen = null, pipLast = null, pipBusy = false, pipWant = null;
let pipOn = true;
const previewLen = () => armLen ?? lastLen ?? ((S.settings.clip_lengths || [5])[0]);
function previewWindow() {           // [start, end, edge to show, label word]
  const len = previewLen(), [a, b] = windowFor(len), back = (S.settings.anchor || 'start') === 'end';
  return {len, a, b, t: back ? a : b, word: back ? 'starts' : 'ends'};
}
function pipSeek(t) { pipWant = t; if (!pipBusy) pipGo(); }
function pipGo() { pipBusy = true; P.classList.remove('ready'); P.currentTime = pipWant; pipWant = null; }
P.addEventListener('seeked', () => { pipBusy = false; if (pipWant != null) pipGo(); else P.classList.add('ready'); });
function updatePip() {
  const box = $('#pipBox');
  const show = pipOn && !window.__resNav && cur && cur.play && dur() > 0 && (V.paused || dragging);
  box.classList.toggle('on', !!show);
  if (!show) return;
  const w = previewWindow(), short = w.b - w.a < w.len - 0.05;
  $('#pipLbl').innerHTML = `<b>${+w.len.toFixed(2)}s</b> clip ${w.word} ${fmt(w.t)}` + (short ? ' · cut short' : '');
  if (pipLast != null && Math.abs(pipLast - w.t) < 0.5 / fps()) return;
  pipLast = w.t;
  const n = thumbAt(w.t), src = `/media/${cur.id}/thumb/${n}`;     // instant rough frame, then the exact one
  if (n && $('#pipThumb').getAttribute('src') !== src) $('#pipThumb').src = src;
  pipSeek(Math.min(w.t, dur() - 0.04));
}
function armHover(el, lenFn) {
  el.addEventListener('mouseenter', () => { armLen = lenFn(); pipLast = null; draw(); });
  el.addEventListener('mouseleave', () => { armLen = null; pipLast = null; draw(); });
}
const grabStill = () => grab('still', V.currentTime);
const grabAudioLen = len => { const [a, b] = windowFor(len); lastLen = len; grab('audio', a, b); };
function grabAudio() {                   // in→out if set, otherwise the length the corner preview shows
  if (inPt != null && outPt != null && outPt > inPt) return grab('audio', inPt, outPt);
  const w = previewWindow(); lastLen = w.len; grab('audio', w.a, w.b);
}
const grabInOut = () => { if (inPt != null && outPt != null && outPt > inPt) grab('clip', inPt, outPt); };

function updInOut() {
  $('#inout').innerHTML = inPt == null && outPt == null ? '' :
    `<b>${fmt(inPt)}</b> → <b>${fmt(outPt)}</b>` + (inPt != null && outPt != null ? `<span class="dur"> ${(outPt - inPt).toFixed(1)}s</span>` : '');
  $('#bClear').hidden = inPt == null && outPt == null;
  $('#bInOut').disabled = !(inPt != null && outPt != null && outPt > inPt);
  draw();
}

// ---------------------------------------------------------------- transport
function seek(t, fast) {
  t = Math.max(0, Math.min(dur() - 0.001, t));
  if (fast && V.fastSeek) V.fastSeek(t); else V.currentTime = t;
  follow(t); draw();
}
function step(n) { V.pause(); seek(V.currentTime + n); }
function cuts() { return (cur && cur.shots || []).map(s => s.start).filter(t => t > 0.05); }
function nextCut(dir) {
  const t = V.currentTime, cs = cuts();
  if (dir > 0) { const c = cs.find(c => c > t + 0.05); if (c != null) seek(c + 0.001); }
  else { const c = [...cs].reverse().find(c => c < t - 0.25); seek(c != null ? c + 0.001 : 0); }
}
function togglePlay() { if (!cur || !cur.play) return; if (V.paused) V.play().catch(() => {}); else V.pause(); }
const reencodeAsked = {};
V.addEventListener('error', () => {      // the window can't play this file: ask for a re-encoded scrub copy
  if (!cur || !cur.play || !V.error) return;
  if (reencodeAsked[cur.id] || cur.play_kind === 'encode') { toast("This window can't play the scrub copy — grabs still work"); return; }
  reencodeAsked[cur.id] = true; loadedSrc = null;
  api(`/api/video/${cur.id}/reencode`, {}).then(() => toast('This video needs a full scrub copy — making it now')).catch(() => {});
});
V.addEventListener('play', () => { $('#bPlay').innerHTML = ic('pause'); $('#bPlay').setAttribute('aria-label', 'Pause'); loop(); });
V.addEventListener('pause', () => { $('#bPlay').innerHTML = ic('play'); $('#bPlay').setAttribute('aria-label', 'Play'); draw(); });
V.addEventListener('timeupdate', () => { if (V.paused) draw(); });
V.addEventListener('seeked', draw);
V.addEventListener('loadedmetadata', () => { if (view.b <= 1) view = {a: 0, b: dur()}; draw(); });
function loop() { if (V.paused) return; follow(V.currentTime); draw(); requestAnimationFrame(loop); }
function follow(t) {               // keep the playhead in view when zoomed
  const w = view.b - view.a;
  if (dragging || w >= dur() - 0.01) return;
  if (t < view.a || t > view.b) { view.a = Math.max(0, t - w * 0.1); view.b = view.a + w; clampView(); }
}

// ---------------------------------------------------------------- timeline
const FS_H = 62, LANE_H = 11, WAVE_Y = 64, WAVE_H = 30;
let LANE1 = 100, LANE2 = 116;
function clampView() {
  const d = dur(), w = Math.min(d, Math.max(0.5, view.b - view.a));
  view.a = Math.max(0, Math.min(view.a, d - w)); view.b = view.a + w;
}
function resize() {
  const r = C.getBoundingClientRect(), dpr = devicePixelRatio || 1;
  C.width = Math.round(r.width * dpr); C.height = Math.round(r.height * dpr);
  X.setTransform(dpr, 0, 0, dpr, 0, 0); draw();
}
const W = () => C.getBoundingClientRect().width;
const tx = t => (t - view.a) / (view.b - view.a) * W();
const xt = x => view.a + x / W() * (view.b - view.a);
function thumbImg(n) {
  if (!cur || n < 1 || n > cur.thumbs) return null;
  let im = thumbs[n];
  if (!im) { im = thumbs[n] = new Image(); im.onload = () => draw(); im.src = `/media/${cur.id}/thumb/${n}`; }
  return im.complete && im.naturalWidth ? im : null;
}
const thumbAt = t => cur && cur.thumbs ? Math.max(1, Math.min(cur.thumbs, Math.floor(t / dur() * cur.thumbs) + 1)) : 0;

// ---- waveform: loudness peaks, 50 per second, 0–255
let wave = null, waveFor = null, waveImg = null, waveKey = '';
async function loadWave() {
  const key = cur && cur.wave ? cur.id + ':' + cur.wave : null;
  if (!key || key === waveFor) return;
  waveFor = key;
  try { const r = await fetch(`/media/${cur.id}/wave`), b = new Uint8Array(await r.arrayBuffer()); if (waveFor === key) { wave = b; waveKey = ''; draw(); } }
  catch (e) { waveFor = null; }
}
function drawWave(w) {
  X.fillStyle = T.bg0; X.fillRect(0, WAVE_Y, w, WAVE_H);
  if (!cur.wave || !wave) {
    X.fillStyle = T.text3; X.font = '10px ' + T.mono;
    X.fillText(cur.wave === 0 ? 'no sound' : cur.status === 'wave' ? 'drawing waveform…' : '', 8, WAVE_Y + WAVE_H / 2 + 3);
    return;
  }
  const dpr = devicePixelRatio || 1, key = `${view.a}|${view.b}|${w}|${dpr}`;
  if (key !== waveKey) {                 // redraw only when the view changes
    waveKey = key;
    waveImg = waveImg || document.createElement('canvas');
    waveImg.width = Math.round(w * dpr); waveImg.height = Math.round(WAVE_H * dpr);
    const g = waveImg.getContext('2d'), mid = WAVE_H / 2;
    g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, WAVE_H);
    g.fillStyle = 'rgba(236,236,239,.42)';
    const per = (view.b - view.a) / w * 50;
    for (let x = 0; x < w; x++) {
      const i0 = Math.floor((view.a + x / w * (view.b - view.a)) * 50), i1 = Math.max(i0 + 1, Math.floor(i0 + per));
      let m = 0; for (let i = i0; i < i1 && i < wave.length; i++) if (wave[i] > m) m = wave[i];
      const hh = Math.max(0.5, Math.pow(m / 255, 0.75) * (mid - 1));
      g.fillRect(x, mid - hh, 1, hh * 2);
    }
  }
  X.drawImage(waveImg, 0, WAVE_Y, w, WAVE_H);
}
let drawQueued = false;
function draw() { if (!drawQueued) { drawQueued = true; requestAnimationFrame(_draw); } }
function _draw() {
  drawQueued = false;
  const w = W(), h = C.getBoundingClientRect().height, d = dur();
  X.clearRect(0, 0, w, h);
  X.fillStyle = T.bg0; X.fillRect(0, 0, w, h);
  if (!cur || !d) return;
  // filmstrip
  const ar = cur.info ? cur.info.width / cur.info.height : 16 / 9;
  const tw = Math.max(40, FS_H * ar);
  for (let x = 0; x < w; x += tw) {
    const im = thumbImg(thumbAt(xt(x + tw / 2)));
    if (im) X.drawImage(im, x, 0, tw, FS_H);
    else { X.fillStyle = T.s2; X.fillRect(x, 0, tw - 1, FS_H); }
  }
  X.fillStyle = 'rgba(0,0,0,.18)'; X.fillRect(0, 0, w, FS_H);
  // waveform
  drawWave(w);
  // search hits / a person's appearances
  if (marks.length) {
    X.fillStyle = T.accent;
    for (const m of marks) if (m.vid === curId) X.fillRect(tx(m.t0), 0, Math.max(3, tx(m.t1) - tx(m.t0)), 4);
  }
  // cuts
  // (short ticks along the bottom of the filmstrip, quieter when a whole film's worth are packed together)
  const cx = cuts().map(c => Math.round(tx(c))).filter(x => x >= 0 && x <= w);
  const gap = w / Math.max(1, cx.length), th = gap < 6 ? 5 : 9;
  X.fillStyle = 'rgba(0,0,0,.55)'; if (cx.length) X.fillRect(0, FS_H - th - 1, w, th + 1);
  X.fillStyle = `rgba(255,255,255,${gap < 3 ? .3 : gap < 6 ? .5 : .85})`;
  let lastX = -9;
  for (const x of cx) if (x - lastX >= 2) { X.fillRect(x, FS_H - th, 1, th); lastX = x; }
  // lanes
  const ap = !!S.settings.autopick;
  LANE1 = 100; LANE2 = ap ? 116 : 104;
  X.fillStyle = T.s1; if (ap) X.fillRect(0, LANE1 - 2, w, LANE_H + 4); X.fillRect(0, LANE2 - 2, w, LANE_H + 4);
  X.fillStyle = T.text3; X.font = '10px ' + T.mono;
  const sug = (ap && cur.suggest) || {stills: [], clips: []};
  X.strokeStyle = T.text2; X.lineWidth = 1;
  for (const [a, b] of sug.clips) X.strokeRect(Math.round(tx(a)) + .5, LANE1 + 2.5, Math.max(2, tx(b) - tx(a)), LANE_H - 5);
  X.fillStyle = T.text2;
  for (const t of sug.stills) diamond(tx(t), LANE1 + LANE_H / 2, 4);
  for (const g of cur.grabs) {
    const done = g.status === 'done';
    X.fillStyle = g.status === 'error' ? T.danger : g.kind === 'audio' ? (done ? T.audio : rgba(T.audio, .45)) : done ? '#d4d4d8' : 'rgba(212,212,216,.4)';
    if (g.kind === 'audio') X.fillRect(tx(g.t0), LANE2 + LANE_H / 2, Math.max(2, tx(g.t1) - tx(g.t0)), LANE_H / 2 - 1);
    else if (g.kind !== 'still') X.fillRect(tx(g.t0), LANE2 + 1, Math.max(2, tx(g.t1) - tx(g.t0)), LANE_H / 2 - 1);
    else diamond(tx(g.t0), LANE2 + LANE_H / 2, 5);
  }
  // in / out
  if (inPt != null || outPt != null) {
    const a = inPt ?? view.a, b = outPt ?? view.b;
    const hh = h - 20;                     // stop above the ruler's numbers
    X.fillStyle = 'rgba(255,255,255,.09)'; X.fillRect(tx(a), 0, tx(b) - tx(a), hh);
    X.fillStyle = T.text;
    if (inPt != null) { X.fillRect(tx(inPt) - 1, 0, 2, hh); X.fillRect(tx(inPt) - 1, 0, 6, 2); X.fillRect(tx(inPt) - 1, hh - 2, 6, 2); }
    if (outPt != null) { X.fillRect(tx(outPt) - 1, 0, 2, hh); X.fillRect(tx(outPt) - 5, 0, 6, 2); X.fillRect(tx(outPt) - 5, hh - 2, 6, 2); }
  }
  // ruler
  const span = view.b - view.a, steps = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600];
  const st = steps.find(s => w / (span / s) > 70) || 3600;
  X.fillStyle = T.text3; X.strokeStyle = 'rgba(255,255,255,.12)';
  for (let t = Math.ceil(view.a / st) * st; t <= view.b; t += st) {
    const x = Math.round(tx(t)) + .5;
    X.beginPath(); X.moveTo(x, h - 16); X.lineTo(x, h - 10); X.stroke();
    X.fillText(fmt(t, st < 1 ? 1 : 0), x + 3, h - 4);
  }
  // the clip a grab would make right now
  if (pipOn && cur.play && (V.paused || dragging)) {
    const pw = previewWindow();
    X.save(); X.setLineDash([5, 4]); X.strokeStyle = T.accent; X.lineWidth = 1.5;
    X.strokeRect(tx(pw.a) + .5, 1, Math.max(2, tx(pw.b) - tx(pw.a)), FS_H - 2); X.restore();
    X.fillStyle = rgba(T.accent, .08); X.fillRect(tx(pw.a), 0, tx(pw.b) - tx(pw.a), FS_H);
  }
  // hover
  if (hoverT != null && !dragging) { X.fillStyle = 'rgba(255,255,255,.3)'; X.fillRect(Math.round(tx(hoverT)), 0, 1, h); }
  // playhead
  const px = tx(V.currentTime || 0);
  X.fillStyle = T.accent; X.fillRect(Math.round(px) - 1, 0, 2, h);
  X.beginPath(); X.moveTo(px - 6, 0); X.lineTo(px + 6, 0); X.lineTo(px, 7); X.fill();
  updatePip();
  $('#lgHit').hidden = !marks.length;
  // readouts
  const t = V.currentTime || 0;
  $('#time').innerHTML = `<span class="tc">${fmt(t)}</span><span class="sub">/ ${fmt(d, 0)}</span>`; $('#time').title = `frame ${Math.round(t * fps())}`;
  $('#zoomLbl').textContent = span < d - 0.01 ? `showing ${fmt(span, span < 60 ? 1 : 0)} of ${fmt(d, 0)}` : '';
}
function diamond(x, y, r) { X.beginPath(); X.moveTo(x, y - r); X.lineTo(x + r, y); X.lineTo(x, y + r); X.lineTo(x - r, y); X.closePath(); X.fill(); }

function zoom(f, aroundT) {
  const d = dur(); if (!d) return;
  const c = aroundT ?? V.currentTime, w = Math.min(d, Math.max(1, (view.b - view.a) * f));
  const r = (c - view.a) / (view.b - view.a || 1);
  view.a = c - w * r; view.b = view.a + w; clampView(); draw();
}
C.addEventListener('mousedown', e => {
  if (!cur || !cur.play) return;
  dragging = true; V.pause(); seek(xt(e.offsetX), true);
  const move = ev => { const r = C.getBoundingClientRect(); seek(xt(Math.max(0, Math.min(r.width, ev.clientX - r.left))), true); showTip(ev.clientX - r.left); };
  const up = () => { dragging = false; seek(V.currentTime); window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); };
  window.addEventListener('mousemove', move); window.addEventListener('mouseup', up);
});
C.addEventListener('mousemove', e => { hoverT = xt(e.offsetX); showTip(e.offsetX); draw(); });
C.addEventListener('mouseleave', () => { hoverT = null; $('#tip').style.display = 'none'; draw(); });
C.addEventListener('wheel', e => {
  e.preventDefault();
  if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
    const dx = (e.shiftKey ? e.deltaY : e.deltaX) / W() * (view.b - view.a);
    view.a += dx; view.b += dx; clampView(); draw();
  } else zoom(Math.exp(e.deltaY * 0.0025), xt(e.offsetX));
}, {passive: false});
function showTip(x) {
  if (!cur || !cur.thumbs) return;
  const t = xt(x), n = thumbAt(t), tip = $('#tip');
  tip.style.display = 'block'; tip.style.left = Math.max(100, Math.min(W() - 100, x)) + 'px';
  const src = `/media/${cur.id}/thumb/${n}`;
  if ($('#tipImg').getAttribute('src') !== src) $('#tipImg').src = src;
  $('#tipT').textContent = fmt(t);
}

// ---------------------------------------------------------------- settings
const PRESETS = [['1920×1080', 1920, 1080], ['1280×720', 1280, 720], ['3840×2160 (4K)', 3840, 2160], ['1080×1080 (square)', 1080, 1080], ['1080×1920 (vertical)', 1080, 1920]];
let customSize = false;
function renderSettings() {
  const st = S.settings, vis = st.mode === 'visuals', ap = !!st.autopick;
  const pre = customSize ? -1 : PRESETS.findIndex(p => p[1] == st.width && p[2] == st.height);
  // a row that doesn't apply right now is left out (Visuals options in Edit mode, and so on)
  const f = (label, input, help = '', dis = false) => dis ? '' : `<div class="f"><label>${label}</label><div>${input}</div>${help ? `<div class="help">${help}</div>` : ''}</div>`;
  const sel = (k, opts) => `<select data-k="${k}">${opts.map(([v, l]) => `<option value="${v}" ${String(st[k]) === String(v) ? 'selected' : ''}>${l}</option>`).join('')}</select>`;
  const num = (k, step = 1, min = 0) => `<input type="number" data-k="${k}" value="${st[k]}" step="${step}" min="${min}">`;
  const chk = (k, l) => `<label class="chk"><input type="checkbox" data-k="${k}" ${st[k] ? 'checked' : ''}> ${l}</label>`;
  $('#sform').innerHTML = `
  <fieldset><legend>Clip format</legend>
    ${f('Mode', sel('mode', [['visuals', 'Visuals (silent, loop-ready)'], ['edit', 'Edit (source quality + audio)']]))}
    ${f('Size', `<select id="preset">${PRESETS.map((p, i) => `<option value="${i}" ${i === pre ? 'selected' : ''}>${p[0]}</option>`).join('')}<option value="-1" ${pre < 0 ? 'selected' : ''}>Custom</option></select>`, '', !vis)}
    ${f('', `<span class="inl">${num('width', 2, 64)} × ${num('height', 2, 64)}</span>`, '', !vis || pre >= 0)}
    ${f('Frame rate', sel('fps', [[24, '24'], [25, '25'], [30, '30'], [50, '50'], [60, '60']]), '', !vis)}
    ${f('Fit', sel('fit', [['crop', 'Crop to fill the frame'], ['pad', 'Fit inside, black bars']]), '', !vis)}
    ${f('', chk('pingpong', 'Ping-pong loops'), 'Forward, then reverse: twice as long, no jump.', !vis)}
    ${f('', chk('prores', 'ProRes 422 HQ (.mov)'), 'Big files, best for editing apps.', vis)}
    ${f('', chk('best', 'Slower, smaller H.264'), '', vis || st.prores)}
  </fieldset>
  <fieldset><legend>Audio grabs</legend>
    ${f('Format', sel('audio_format', [['wav', 'WAV'], ['aiff', 'AIFF'], ['mp3', 'MP3 (320 kbps)']]))}
    ${f('Bit depth', sel('audio_bits', [[24, '24-bit'], [16, '16-bit']]), '', st.audio_format === 'mp3')}
    ${f('Sample rate', sel('audio_rate', [['source', 'Same as the video'], ['44100', '44.1 kHz'], ['48000', '48 kHz']]))}
    ${f('Channels', sel('audio_channels', [['stereo', 'Stereo (as the video)'], ['mono', 'Mono']]))}
    ${f('Edge fades', `<span class="inl">${num('audio_fade', 1, 0)} ms</span>`, 'A tiny fade in and out so samples don\'t click. 0 = hard cut.')}
    ${f('', chk('audio_normalize', 'Normalize'), 'Raises the loudest peak to −0.3 dB.')}
    <p class="note">The pads button on an audio grab opens it in the Sample Picker.</p>
  </fieldset>
  <fieldset><legend>Stills</legend>
    ${f('Format', sel('still_format', [['png', 'PNG (lossless)'], ['jpg', 'JPG (smaller)']]), 'Always the full resolution of the original video.')}
  </fieldset>
  <fieldset><legend>Grab buttons</legend>
    ${f('Clip lengths', `<input type="text" id="lens" value="${(st.clip_lengths || []).join(', ')}">`, 'Seconds, up to three, comma separated (keys Q, W, E).')}
    ${f('From playhead', sel('anchor', [['start', 'Forward → (starts here)'], ['center', '↔ Around (centred here)'], ['end', '← Back (ends here)']]))}
  </fieldset>
  <fieldset><legend>Cuts</legend>
    ${f('Sensitivity', `<input type="range" data-k="threshold" min="1" max="6" step="0.25" value="${st.threshold}" style="direction:rtl">`, `Right = finds more cuts (the ticks you jump between with ↑ ↓). Changing it needs a re-scan.<div class="hb"><button class="btn" id="rescan">Re-scan cuts</button></div>`)}
  </fieldset>
  <fieldset><legend>Auto-picks</legend>
    ${f('', chk('autopick', 'Suggest stills and clips'), 'Off: nothing is picked for you. On: hollow marks show the most distinct moments, with a button to grab them all. Nothing is grabbed until you say so.')}
    ${f('Stills', num('stills', 1, 0), '', !ap)}
    ${f('Clips', num('clips', 1, 0), '', !ap)}
    ${f('Clip length', `<span class="inl">${num('min_clip', 0.5, 0.5)} – ${num('max_clip', 0.5, 1)} s</span>`, '', !ap)}
    ${f('Variety', `<input type="range" data-k="min_dist" min="0.04" max="0.4" step="0.01" value="${st.min_dist}">`, 'Right = picks must look more different from each other (fewer, more varied).', !ap)}
    ${f('', chk('all', 'Every shot (skip the picking)'), '', !ap)}
  </fieldset>
  <fieldset><legend>Playback</legend>
    ${f('MKV & others', sel('scrub', [['fast', 'Fast (repackage)'], ['small', 'Small (re-encode)']]), 'Fast takes seconds and keeps full picture quality, but the copy is about as big as the original. Small takes minutes per film and makes a ~1–2 GB copy. Either way, grabs come from your original file. Applies to videos you open next.')}
    ${f('Disk space', `<div id="stor" class="stor">Checking…</div>`, 'Scrub copies are kept so a film opens instantly next time.')}
  </fieldset>
  <fieldset><legend>Search &amp; film info</legend>
    ${f('TMDB key', `<input type="password" data-k="tmdb_key" value="${esc(st.tmdb_key || '')}" placeholder="API key or read-access token" autocomplete="off">`, `Free for personal use — themoviedb.org → Settings → API. Used for film info and cast names.<div class="hb"><button class="btn" id="tmdbTest">Check key</button></div>`)}
    <p class="note">This product uses the TMDB API but is not endorsed or certified by TMDB.</p>
  </fieldset>
  <fieldset><legend>Output</legend><p class="note">Grabs go to <span class="mono">${esc(S.out)}/&lt;video name&gt;</span>, in <span class="mono">stills</span>, <span class="mono">clips</span> and <span class="mono">audio</span>.</p></fieldset>`;
  const size = b => b >= 1e9 ? (b / 1e9).toFixed(1) + ' GB' : Math.round(b / 1e6) + ' MB';
  const showStor = s => {
    if (!$('#stor')) return;
    $('#stor').innerHTML = `<span>${size(s.used + s.unused)} of scrub copies</span>` + (s.unused > 1e6 ? `<button class="btn" id="storClear">Free up ${size(s.unused)}</button>` : '');
    if ($('#storClear')) $('#storClear').onclick = async () => {
      if (!await ask(`Delete the scrub copies of videos that aren't in your list?<div class="asknote">Frees ${size(s.unused)}. Your videos, grabs and search indexes stay. If you open one of those films again, its copy is made again.</div>`, `Free up ${size(s.unused)}`)) return;
      showStor(await api('/api/storage', {clear: true})); toast('Done');
    };
  };
  api('/api/storage', {}).then(showStor).catch(() => {});
  const save = async patch => { try { S.settings = await api('/api/settings', patch); } catch (e) { toast(e.message); } renderSettings(); renderTop(); };
  $('#sform').querySelectorAll('[data-k]').forEach(el => el.onchange = () => {
    const k = el.dataset.k;
    const v = el.type === 'checkbox' ? el.checked : (el.type === 'number' || el.type === 'range') ? +el.value : (k === 'fps' || k === 'audio_bits' ? +el.value : el.value);
    save({[k]: v});
  });
  if ($('#preset')) $('#preset').onchange = e => { const p = PRESETS[+e.target.value]; customSize = !p; if (p) save({width: p[1], height: p[2]}); else renderSettings(); };
  $('#lens').onchange = e => { const l = e.target.value.split(/[ ,]+/).map(Number).filter(n => n > 0).slice(0, 3); if (l.length) save({clip_lengths: l}); };
  $('#tmdbTest').onclick = async () => { const r = await api('/api/tmdb/test', {}).catch(e => ({ok: false, error: e.message})); toast(r.ok ? 'TMDB key works' : 'TMDB: ' + (r.error || 'key not accepted')); };
  $('#rescan').onclick = () => { if (cur) api(`/api/video/${cur.id}/rescan`, {}).then(() => toast('Re-scanning cuts…')); else toast('Open a video first'); };
}

// ---------------------------------------------------------------- wiring
$('#btnOpen').onclick = async () => { toast('Choose a video in the dialog…'); try { const r = await api('/api/choose', {}); if (r.ids.length) select(r.ids[r.ids.length - 1]); } catch (e) { toast(e.message); } };
$('#pathIn').onkeydown = async e => { if (e.key !== 'Enter' || !e.target.value.trim()) return; try { const r = await api('/api/open', {path: e.target.value}); e.target.value = ''; select(r.id); } catch (er) { toast(er.message); } };
$('#btnSettings').onclick = () => { renderSettings(); $('#drawer').classList.add('on'); };
$('#btnClose').onclick = () => $('#drawer').classList.remove('on');
$('#btnHelp').onclick = () => $('#help').classList.add('on');
$('#helpClose').onclick = () => $('#help').classList.remove('on');
$('#help').onclick = e => { if (e.target.id === 'help') $('#help').classList.remove('on'); };
function ask(msg, yes = 'OK') {
  return new Promise(res => {
    const m = $('#askM'); $('#askMsg').innerHTML = msg; $('#askYes').textContent = yes; m.classList.add('on');
    const done = v => { m.classList.remove('on'); $('#askYes').onclick = $('#askNo').onclick = null; res(v); };
    $('#askYes').onclick = () => done(true); $('#askNo').onclick = () => done(false);
  });
}
$('#btnQuit').onclick = async () => {
  const ixing = S.videos.filter(v => v.ix && ['queued', 'running'].includes(v.ix.state)).length;
  const msg = S.busy ? `<b>${S.busy} export${S.busy > 1 ? 's are' : ' is'} still running</b> and will finish next time you open Reelmatic.` : ixing ? '<b>A video is still being indexed.</b> Quitting stops it; you can finish it next time.' : 'Close Reelmatic?';
  if (!await ask(msg, 'Quit')) return;
  await api('/api/quit', {}).catch(() => {});
  document.body.innerHTML = '<div style="padding:40px;color:#8b909c">Reelmatic stopped. You can close this window.</div>';
};
$('#bPlay').onclick = togglePlay;
$('#bBackF').onclick = () => step(-1 / fps());
$('#bFwdF').onclick = () => step(1 / fps());
$('#bPrevShot').onclick = () => nextCut(-1);
$('#bNextShot').onclick = () => nextCut(1);
$('#bIn').onclick = () => { inPt = V.currentTime; if (outPt != null && outPt <= inPt) outPt = null; updInOut(); };
$('#bOut').onclick = () => { outPt = V.currentTime; if (inPt != null && inPt >= outPt) inPt = null; updInOut(); };
$('#bClear').onclick = () => { inPt = outPt = null; updInOut(); };
$('#bStill').onclick = grabStill;
$('#bCustom').onclick = () => grabLen(+$('#customLen').value || 3);
armHover($('#bCustom'), () => +$('#customLen').value || 3);
armHover($('#customLen'), () => +$('#customLen').value || 3);
$('#customLen').addEventListener('input', () => { $('#customLbl').textContent = (+$('#customLen').value || 3) + 's'; armLen = +$('#customLen').value || 3; pipLast = null; draw(); });
document.querySelectorAll('#anchor button').forEach(b => armHover(b, () => previewLen()));
$('#bInOut').onclick = grabInOut;
$('#bAudio').onclick = grabAudio;
$('#bFolder').onclick = () => cur && api('/api/reveal', {path: cur.outdir}).catch(() => toast('Nothing exported yet'));
$('#bAuto').onclick = async () => { if (!cur) return; const r = await api(`/api/video/${cur.id}/autopick`, {}); toast(r.queued ? `Grabbing ${r.queued} auto-picks…` : 'Already grabbed'); };
$('#zIn').onclick = () => zoom(0.5); $('#zOut').onclick = () => zoom(2); $('#zFit').onclick = () => { view = {a: 0, b: dur()}; draw(); };
document.querySelectorAll('#speed button').forEach(b => b.onclick = () => { V.defaultPlaybackRate = V.playbackRate = +b.dataset.r; });
V.addEventListener('ratechange', () => document.querySelectorAll('#speed button').forEach(b => b.classList.toggle('on', +b.dataset.r === V.playbackRate)));
document.querySelectorAll('#modeSeg button').forEach(b => b.onclick = async () => { S.settings = await api('/api/settings', {mode: b.dataset.m}); renderTop(); toast(b.dataset.m === 'visuals' ? 'Clips: Visuals (silent, ' + S.settings.width + '×' + S.settings.height + ')' : 'Clips: Edit (source quality, with audio)'); });
document.querySelectorAll('#anchor button').forEach(b => b.onclick = async () => { S.settings = await api('/api/settings', {anchor: b.dataset.a}); renderTop(); });

window.addEventListener('keydown', e => {
  if (e.target.matches('input, select, textarea') || e.metaKey || e.ctrlKey) return;
  if ($('#askM').classList.contains('on')) { if (e.key === 'Escape') $('#askNo').click(); if (e.key === 'Enter') $('#askYes').click(); return; }
  if (modalOpen()) { if (e.key === 'Escape' || e.key === '?') $('#help').classList.remove('on'); return; }     // no grabbing behind a dialog
  const k = e.key, lens = S.settings.clip_lengths || [5, 10];
  const map = {
    ' ': togglePlay,
    ArrowLeft: () => step(-(e.shiftKey ? 1 : e.altKey ? 5 : 1 / fps())),
    ArrowRight: () => step(e.shiftKey ? 1 : e.altKey ? 5 : 1 / fps()),
    ArrowUp: () => nextCut(-1), ArrowDown: () => nextCut(1),
    p: () => { pipOn = !pipOn; pref({ui_pip: pipOn}); pipLast = null; draw(); toast(pipOn ? 'End-of-clip preview on' : 'End-of-clip preview off'); },
    j: () => seek(V.currentTime - 5), k: () => V.pause(),
    l: () => { if (V.paused) { V.playbackRate = V.defaultPlaybackRate; V.play(); } else V.playbackRate = Math.min(4, V.playbackRate * 2); },
    a: grabAudio, s: grabStill, q: () => lens[0] && grabLen(lens[0]), w: () => lens[1] && grabLen(lens[1]), e: () => lens[2] && grabLen(lens[2]),
    c: () => grabLen(+$('#customLen').value || 3),
    i: () => $('#bIn').click(), o: () => $('#bOut').click(), x: grabInOut,
    '[': () => zoom(2), ']': () => zoom(0.5), '\\': () => $('#zFit').click(), '?': () => $('#help').classList.toggle('on'),
    Escape: () => { $('#drawer').classList.remove('on'); $('#help').classList.remove('on'); },
  };
  if (e.shiftKey && 'qwecx'.includes(k.toLowerCase()) && k.length === 1) {   // Shift = the audio version
    e.preventDefault(); hitPad('a');
    const kk = k.toLowerCase();
    if (kk === 'x') { if (inPt != null && outPt != null && outPt > inPt) grab('audio', inPt, outPt); return; }
    const len = kk === 'c' ? (+$('#customLen').value || 3) : lens['qwe'.indexOf(kk)];
    if (len) grabAudioLen(len);
    return;
  }
  const fn = map[k] || map[k.toLowerCase()];
  if (fn) { e.preventDefault(); hitPad(k.toLowerCase()); fn(); }
});
/*%%PANELS%%*/

function hitPad(k) {
  const pads = {s: '#bStill', c: '#bCustom', x: '#bInOut', a: '#bAudio'};
  const i = 'qwe'.indexOf(k);
  const el = i >= 0 ? $('#lenBtns').querySelectorAll('.pad')[i] : pads[k] ? $(pads[k]) : null;
  if (!el) return;
  el.classList.add('hit'); setTimeout(() => el.classList.remove('hit'), 180);
}
new ResizeObserver(resize).observe(C);
updInOut(); poll();
