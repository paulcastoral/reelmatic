// ---------------------------------------------------------------- panels: Grabs · Search · People
let pane = 'grabs';
let scope = 'video', lastQ = '', results = [], resultsFor = '', marks = [], pendingSeek = null, selPerson = null;
let peopleData = null, filmData = null, peopleFor = '', ixState = '';

// ↑ ↓ step through results once you've clicked one; clicking the picture or timeline (or Esc) gives them back to cuts
let resNav = false;
let showLoose = false, lastR = {}, lastTitle = '';
function setNav(on) {
  resNav = on;
  document.querySelectorAll('#results, #people').forEach(el => el.classList.toggle('nav', on));
  window.__resNav = on;
  try { draw(); } catch (e) {}
}
function stepResult(d) {
  const rows = [...document.querySelectorAll(pane === 'people' ? '#pdetail .res' : '#results .res')];
  if (!rows.length) return false;
  let i = rows.findIndex(r => r.classList.contains('on'));
  i = i < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, i + d));
  rows[i].click();
  rows[i].scrollIntoView({block: 'nearest'});
  return true;
}
['#tl', '#stage'].forEach(sel => $(sel).addEventListener('mousedown', () => setNav(false)));

function setPane(p, quiet = false) {
  if (!quiet && p !== pane) pref({ui_pane: p});
  pane = p;
  setNav(false);
  document.querySelectorAll('#ptabs button[data-p]').forEach(b => b.classList.toggle('on', b.dataset.p === p));
  document.querySelectorAll('.pane').forEach(el => el.classList.toggle('on', el.id === 'pane' + p[0].toUpperCase() + p.slice(1)));
  renderIx();
  if (p !== 'grabs') { if (cur && cur.ix && cur.ix.looks) api('/api/warm', {}).catch(() => {}); }
  if (p === 'people') loadPeople(true);
  if (p === 'search') { if (!lastQ) renderResults(); if (!quiet) setTimeout(() => $('#q').focus(), 0); }
  if (p !== 'people') { selPerson = null; }
  marks = p === 'search' ? resultMarks() : p === 'people' && selPerson ? personMarks() : [];
  draw();
}
document.querySelectorAll('#ptabs button[data-p]').forEach(b => b.onclick = () => setPane(b.dataset.p));

// ---- index status + the "make searchable" prompt
const PASS_LABEL = {looks: 'Looks', speech: 'Dialogue', faces: 'People', tmdb: 'Film info'};
const PASSES = ['looks', 'speech', 'faces', 'tmdb'];
const ixDone = ix => PASSES.filter(k => ix[k]).map(k => PASS_LABEL[k]);
const ixMissing = ix => PASSES.filter(k => !ix[k] && (k !== 'tmdb' || (S.settings && S.settings.tmdb_key))).map(k => PASS_LABEL[k]);
$('#bIndex').onclick = () => openIndex();
function renderIx() {
  const box = $('#ixbox');
  if (!cur) { box.innerHTML = ''; return; }
  const ix = cur.ix || {};
  const any = ix.looks || ix.speech || ix.faces || ix.tmdb;
  const running = ix.state === 'queued' || ix.state === 'running';
  // once something's indexed the status row goes away; the Index… button by the search box takes over
  const ib = $('#bIndex');
  const done = ixDone(ix), missing = ixMissing(ix);
  ib.hidden = !any || running || pane === 'grabs';
  ib.classList.toggle('part', missing.length > 0);
  ib.title = (done.length ? 'Indexed: ' + done.join(', ') : '') + (missing.length ? (done.length ? '\n' : '') + 'Not yet: ' + missing.join(', ') + ' — click to add' : '\nEverything’s indexed — click to redo a part');
  let html = '';
  if (running) {
    html = `<b>Indexing…</b><div>${esc(ix.msg || 'Working…')}</div>` +
      (ix.f != null ? `<div class="bar"><i style="width:${(ix.f * 100).toFixed(1)}%"></i></div>` : '') +
      `<div class="rowb"><span style="flex:1;color:var(--text3)">You can keep working while it runs.</span><button class="btn ghost" id="ixStop">Stop</button></div>`;
  } else if (ix.state === 'error') {
    html = `<b>Indexing stopped</b><div class="st-err">${esc(ix.msg)}</div><div class="rowb"><button class="btn" id="ixOpen">Try again…</button></div>`;
  } else if ((ix.unfinished || []).length) {
    html = `<b>Indexing was cut short</b><div>${ix.unfinished.map(k => PASS_LABEL[k]).join(' and ')} didn’t finish before Reelmatic closed.</div>` +
      `<div class="rowb"><button class="btn primary" id="ixResume" ${cur.status !== 'ready' ? 'disabled' : ''}>Finish it</button>${cur.status !== 'ready' ? '<span style="color:var(--text3)">once it has loaded</span>' : ''}</div>`;
  } else if (!any) {
    html = `<b>This video isn't searchable yet</b><div>Index it to search what's on screen ("neon at night", "a dog"), what's said, and who's in it.</div>` +
      `<div class="rowb"><button class="btn primary" id="ixOpen" ${cur.status !== 'ready' ? 'disabled' : ''}>Index this video…</button>${cur.status !== 'ready' ? '<span style="color:var(--text3)">once it has loaded</span>' : ''}</div>`;
  }
  if (box.dataset.h !== html) {
    box.innerHTML = html; box.dataset.h = html;
    if ($('#ixOpen')) $('#ixOpen').onclick = openIndex;
    if ($('#ixResume')) $('#ixResume').onclick = () => startIndex(cur.ix.unfinished);
    if ($('#ixStop')) $('#ixStop').onclick = () => api(`/api/video/${cur.id}/index-cancel`, {}).then(() => toast('Stopped — whatever finished is kept'));
  }
  const tabDot = running ? '<span class="dot"></span>' : '';
  const sb = $('#ptabs button[data-p=search]');
  if (sb.innerHTML !== 'Search' + tabDot) sb.innerHTML = 'Search' + tabDot;
  // when indexing finishes, refresh what depends on it
  const key = cur.id + ':' + ix.state + ':' + ix.step + ':' + [ix.looks, ix.speech, ix.faces, ix.tmdb, ix.people].join(',');
  if (key !== ixState) {
    const wasRunning = ixState.split(':')[1] === 'running' || ixState.split(':')[1] === 'queued';
    ixState = key;
    if (wasRunning && ix.state === 'done') { toast(ix.step === 'match' ? 'Cast names added' : 'Indexing finished'); refreshSearch(); }
    if (pane === 'people') loadPeople(true);
  }
}

function openIndex() {
  if (!cur) return;
  const st = S.settings, prev = st.index_passes || ['looks', 'speech', 'faces', 'tmdb'], ix = cur.ix || {};
  const key = !!st.tmdb_key, d = (cur.info && cur.info.duration) || 0;
  const mins = d / 60;
  const gap = PASSES.some(k => ix[k]) && PASSES.some(k => !ix[k] && (k !== 'tmdb' || key));
  const opt = (k, title, text, dis = false) => `<label class="ixo ${dis ? 'dis' : ''}"><input type="checkbox" data-pass="${k}" ${(gap ? !ix[k] : prev.includes(k)) && !dis ? 'checked' : ''} ${dis ? 'disabled' : ''}><div><b>${title}${ix[k] ? ' <span class="badge">done</span>' : ''}</b><span>${text}</span></div></label>`;
  $('#ixOpts').innerHTML =
    opt('looks', 'Looks', 'Search by what’s on screen — "underwater", "neon at night", "close-up of eyes" — and find shots like any frame. Fast.') +
    opt('speech', 'Dialogue', `Transcribe what’s said so you can search it and grab lines as samples. The slowest part${mins > 20 ? ' on a film this long' : ''}.`) +
    opt('faces', 'People', 'Find faces and group each person, ready to name. Works on live action; drawn characters usually aren’t detected.') +
    opt('tmdb', 'Film info from TMDB', key ? 'Title, year, cast and characters — and puts cast names on the people it recognises.' : 'Add a TMDB key in Settings to turn this on.', !key);
  $('#ixFirst').textContent = 'The first time, it downloads its tools and AI models (about 1.5 GB, plus 1.6 GB for Dialogue). After that it starts right away.';
  $('#ixM').classList.add('on');
}
$('#ixNo').onclick = () => $('#ixM').classList.remove('on');
$('#ixM').onclick = e => { if (e.target.id === 'ixM') $('#ixM').classList.remove('on'); };
$('#ixGo').onclick = async () => {
  const passes = [...document.querySelectorAll('#ixOpts input:checked')].map(x => x.dataset.pass);
  if (!passes.length) { toast('Pick at least one'); return; }
  $('#ixM').classList.remove('on');
  startIndex(passes);
};
async function startIndex(passes) {
  const r = await api(`/api/video/${cur.id}/index`, {passes}).catch(e => ({error: e.message}));
  if (r.error) toast(r.error); else { if (pane === 'grabs') setPane('search'); toast('Indexing started'); }
}

// ---- search
let searchTimer = null, searchSeq = 0;
$('#q').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => runSearch(), 350); });
$('#q').addEventListener('keydown', e => {
  if (e.key === 'Enter') { clearTimeout(searchTimer); runSearch(true); }
  if (e.key === 'Escape') { e.target.blur(); }
  if (e.key === 'ArrowDown') { const first = $('#results .res'); if (first) { e.preventDefault(); e.target.blur(); first.click(); } }
});
document.querySelectorAll('#scope button').forEach(b => b.onclick = () => {
  scope = b.dataset.s; document.querySelectorAll('#scope button').forEach(x => x.classList.toggle('on', x === b));
  refreshSearch();
});

async function runSearch(force) {
  const q = $('#q').value.trim();
  if (!force && q === lastQ && resultsFor === scope + (scope === 'video' ? curId : '')) return;
  lastQ = q;
  if (!q) { results = []; resultsFor = ''; renderResults(); renderIx(); return; }
  const seq = ++searchSeq;
  $('#results').innerHTML = '<div class="empty">Searching…</div>';
  const r = await api('/api/search', {q, scope, vid: curId}).catch(e => ({results: [], error: e.message}));
  if (seq !== searchSeq) return;
  results = r.results || []; resultsFor = scope + (scope === 'video' ? curId : ''); showLoose = false;
  renderResults(r);
  renderIx();
}

// run whatever is showing again: a typed search, or "like this frame" at the same moment
function refreshSearch() {
  if (lastQ.startsWith('similar:')) findSimilar(+lastQ.slice(8)); else if (lastQ) runSearch(true); else renderResults();
}
async function findSimilar(at) {
  if (!cur || !cur.play) return;
  if (!(cur.ix && cur.ix.looks)) { setPane('search'); toast('Index this video with "Looks" first'); return; }
  setPane('search');
  const t = typeof at === 'number' ? at : V.currentTime, seq = ++searchSeq;
  $('#q').value = ''; lastQ = `similar:${t}`;
  $('#results').innerHTML = '<div class="empty">Looking for similar shots…</div>';
  const r = await api(`/api/video/${cur.id}/similar`, {t, scope}).catch(e => ({results: [], error: e.message}));
  if (seq !== searchSeq) return;
  results = r.results || []; resultsFor = scope + (scope === 'video' ? curId : ''); showLoose = false;
  renderResults(r, `Like the frame at ${fmt(t)}`);
}
$('#bSimilar').onclick = () => findSimilar();

function hi(text, match) {
  const t = esc(text || '');
  if (!match) return t;
  const m = esc(match).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return t.replace(new RegExp(m, 'i'), x => `<mark>${x}</mark>`);
}
function vidOf(id) { return S.videos.find(v => v.id === id); }
function resRow(r, i, top) {
  const v = vidOf(r.vid), other = r.vid !== curId;
  const tt = r.kind === 'looks' ? r.t : (r.t0 + Math.max(0, r.t1 - r.t0) / 2);
  const thumb = r.kind === 'person' && r.person ? `/media/${r.vid}/face/${r.person}.jpg` : `/media/${r.vid}/at/${tt.toFixed(1)}`;
  const when = r.kind === 'film' ? '' : r.kind === 'looks' ? '' : (r.t1 > r.t0 + 0.05 ? `${fmt(r.t0)} → ${fmt(r.t1)}` : fmt(r.t));
  const where = other || scope === 'all' ? `<span style="overflow:hidden;text-overflow:ellipsis">${esc(v ? v.name : r.vname || '')}</span>` : '';
  let a;
  if (r.kind === 'speech') a = '“' + hi(r.text, r.match) + '”';
  else if (r.kind === 'person') a = esc(r.name || 'Person');
  else if (r.kind === 'film') a = esc(r.text) + (r.match ? ` <span style="color:var(--text3)">· ${esc(r.match)}</span>` : '');
  else a = `<span class="mono">${fmt(r.t, 1)}</span>`;
  const meter = r.kind === 'looks' ? `<span class="meter" title="How well it matches"><i style="width:${Math.max(8, Math.min(100, (r.score / top) * 100)).toFixed(0)}%"></i></span>` : '';
  return `<div class="res ${r.kind === 'looks' ? 'look' : ''}" data-i="${i}"><div class="th ${r.kind === 'person' ? 'face' : ''}" style="background-image:url('${thumb}')"></div><div style="min-width:0"><div class="a">${a}</div><div class="b">${meter}${when}${where}</div></div></div>`;
}
// what a search puts on the timeline: never loose matches; for "like this frame" (no loose flag) only the close ones
function resultMarks() {
  const strong = Math.max(...results.filter(x => x.kind === 'looks').map(x => x.score), 0) * 0.75;
  return results.filter(x => x.vid === curId && x.kind !== 'film' && (x.kind !== 'looks' || (!x.loose && x.score >= strong)));
}
function renderResults(r = {}, title = '') {
  const el = $('#results');
  lastR = r; lastTitle = title;
  marks = pane === 'search' ? resultMarks() : marks;
  draw();
  if (!lastQ) {
    el.innerHTML = cur && (cur.ix && (cur.ix.looks || cur.ix.speech || cur.ix.faces)) ? `<div class="empty">Type what you’re after — a scene ("rain on a window"), a line of dialogue, or a person’s name.<div class="fine">Click a result, then <kbd>↑</kbd> <kbd>↓</kbd> to step through them. <kbd>F</kbd> finds shots like the current frame · <kbd>/</kbd> jumps here from anywhere.</div><div class="ixd">Indexed: ${ixDone(cur.ix).join(' · ')}</div></div>` : '';
    return;
  }
  if (r.note === 'not-indexed') { el.innerHTML = scope === 'all' ? '<div class="empty">None of your videos are indexed yet.</div>' : ''; return; }
  if (r.error) { el.innerHTML = `<div class="empty st-err">${esc(r.error)}</div>`; return; }
  const nLoose = results.filter(x => x.loose).length;
  if (!results.length || nLoose === results.length && !showLoose) {
    el.innerHTML = `<div class="empty">${nLoose ? `Nothing clearly shows “${esc(lastQ)}”.` : 'Nothing found.'}${nLoose ? `<div class="rowb" style="margin-top:10px"><button class="btn ghost" id="bLoose">Show ${nLoose} closest anyway</button></div>` : ''}</div>`;
    if ($('#bLoose')) $('#bLoose').onclick = () => { showLoose = true; renderResults(lastR, lastTitle); };
    return;
  }
  const groups = [['film', 'Films'], ['speech', 'Said'], ['person', 'People'], ['looks', title || 'On screen']];
  const top = Math.max(...results.filter(x => x.kind === 'looks').map(x => x.score), 0.01);
  let html = '';
  for (const [k, label] of groups) {
    const rows = results.map((x, i) => [x, i]).filter(([x]) => x.kind === k && !x.loose);
    if (rows.length) html += `<div class="rsec"><span>${label}</span><em>${rows.length}</em></div>` + rows.slice(0, k === 'looks' ? 40 : 60).map(([x, i]) => resRow(x, i, top)).join('');
  }
  if (nLoose) {
    const rows = results.map((x, i) => [x, i]).filter(([x]) => x.loose);
    html += showLoose
      ? `<div class="rsec"><span>Looser matches</span><em>${rows.length}</em></div><div class="loose">` + rows.map(([x, i]) => resRow(x, i, top)).join('') + '</div>'
      : `<div class="morel"><button class="btn ghost" id="bLoose">Show ${nLoose} looser match${nLoose > 1 ? 'es' : ''}</button></div>`;
  }
  el.innerHTML = html;
  if ($('#bLoose')) $('#bLoose').onclick = () => { showLoose = true; renderResults(lastR, lastTitle); };
  el.querySelectorAll('.res').forEach(row => row.onclick = () => {
    el.querySelectorAll('.res.on').forEach(x => x.classList.remove('on')); row.classList.add('on');
    setNav(true);
    goTo(results[+row.dataset.i]);
  });
}

// jump to a result, opening its video first if it's another one
function goTo(r) {
  if (!r) return;
  if (r.vid !== curId) { pendingSeek = r; select(r.vid); return; }
  V.pause();
  if (r.kind !== 'film') {
    seek(r.t);
    if (r.t1 > r.t0 + 0.05) { inPt = r.t0; outPt = Math.min(r.t1, dur() || r.t1); updInOut(); }
    const span = r.t1 - r.t0, w = view.b - view.a;
    if (w < dur() - 0.01 && (r.t0 < view.a || r.t1 > view.b)) { view.a = Math.max(0, r.t0 - w * 0.2); view.b = view.a + w; clampView(); }
    if (span > w) { view = {a: 0, b: dur()}; }
  }
  draw();
}
V.addEventListener('loadedmetadata', () => {
  if (pendingSeek && pendingSeek.vid === curId) { const r = pendingSeek; pendingSeek = null; setTimeout(() => goTo(r), 150); }
});

// ---- people + film info
async function loadPeople(force) {
  if (!cur) { $('#people').innerHTML = ''; $('#film').innerHTML = ''; return; }
  if (!force && peopleFor === cur.id) return;
  peopleFor = cur.id;
  const id = cur.id;
  const [p, f] = await Promise.all([api(`/api/video/${id}/people`).catch(() => null), api(`/api/video/${id}/film`).catch(() => null)]);
  if (!cur || cur.id !== id) return;
  peopleData = p; filmData = f;
  renderFilm(); renderPeople();
  loadKeywords(id);
}

// ---- keywords: TMDB's, what's on screen, what's said a lot, and yours
let kwData = null, kwFor = '';
const kwOpen = new Set();
async function loadKeywords(id) {
  kwFor = id; kwData = null;
  kwOpen.clear();
  renderKeywords(true);
  const r = await api(`/api/video/${id}/keywords`).catch(() => null);
  if (!cur || cur.id !== id || kwFor !== id) return;
  kwData = r; renderKeywords();
}
function chip(term, kind, extra = '', cls = '', t = null) {
  return `<button class="chip ${cls}" data-term="${esc(term)}" data-kind="${kind}" ${t != null ? `data-t="${t}"` : ''} title="${kind === 'custom' ? 'Your keyword — click to search' : 'Click to search'}">` +
    `<b>${esc(term)}</b>${extra ? `<em>${extra}</em>` : ''}<span class="x" data-x="1" title="${kind === 'custom' ? 'Remove' : 'Hide this keyword'}">${ic('x')}</span></button>`;
}
function renderKeywords(loading = false) {
  const el = $('#kw');
  if (!cur) { el.innerHTML = ''; return; }
  const k = kwData;
  if (!k) { el.innerHTML = loading ? '<div class="rsec" style="padding-left:0"><span>Keywords</span></div><div class="kwnote">Gathering keywords…</div>' : ''; return; }
  const group = (label, chips) => {
    if (!chips.length) return '';
    const open = kwOpen.has(label) || chips.length <= 9;
    return `<div class="kwg"><span>${label}</span><div class="chips">${(open ? chips : chips.slice(0, 8)).join('')}${open ? '' : `<button class="chip more" data-more="${label}">+${chips.length - 8} more</button>`}</div></div>`;
  };
  const pct = s => s >= 0.01 ? Math.round(s * 100) + '%' : '<1%';
  el.innerHTML = `<div class="rsec" style="padding-left:0"><span>Keywords</span>${k.hidden.length ? `<button class="btn ghost" id="kwUnhide" style="height:20px;font-size:11px;padding:0 6px">Show ${k.hidden.length} hidden</button>` : ''}</div>` +
    group('Yours', k.custom.map(t => chip(t, 'custom', '', 'mine'))) +
    `<div class="kwadd"><input type="text" id="kwIn" placeholder="Add your own (commas for several)" aria-label="Add a keyword"><button class="btn" id="kwAdd">Add</button></div>` +
    group('From TMDB', k.tmdb.map(t => chip(t, 'tmdb'))) +
    group('On screen', k.visual.map(x => chip(x.term, 'visual', pct(x.share), '', x.t))) +
    group('Said a lot', k.said.map(x => chip(x.term, 'said', '×' + x.n, x.name ? 'name' : '', x.t))) +
    (!k.has.looks && !k.has.speech && !k.has.tmdb ? `<div class="kwnote">Index this video to get keywords for what’s on screen and said.</div>` : '');
  const vid = cur.id;
  const save = body => api(`/api/video/${vid}/keywords`, body).then(r => { if (cur && cur.id === vid) { kwData = r; renderKeywords(); } }).catch(e => toast(e.message));
  const add = () => {
    const v = $('#kwIn').value.split(',').map(x => x.trim()).filter(Boolean);
    if (!v.length) return;
    save({custom: [...k.custom, ...v]}).then(() => setTimeout(() => $('#kwIn') && $('#kwIn').focus(), 0));
  };
  $('#kwAdd').onclick = add;
  $('#kwIn').onkeydown = e => { e.stopPropagation(); if (e.key === 'Enter') add(); if (e.key === 'Escape') e.target.blur(); };
  if ($('#kwUnhide')) $('#kwUnhide').onclick = () => save({unhide_all: true});
  el.querySelectorAll('.chip.more').forEach(b => b.onclick = () => { kwOpen.add(b.dataset.more); renderKeywords(); });
  el.querySelectorAll('.chip:not(.more)').forEach(c => c.onclick = e => {
    const term = c.dataset.term, kind = c.dataset.kind;
    if (e.target.closest('[data-x]')) {
      if (kind === 'custom') save({custom: k.custom.filter(x => x !== term)}); else save({hide: term});
      return;
    }
    searchFor(term);
  });
}
function searchFor(term) {
  setPane('search');
  $('#q').value = term;
  runSearch(true);
}
function renderFilm(searching = false) {
  const el = $('#film'), f = filmData;
  if (!f) { el.innerHTML = ''; return; }
  if (f.info) {
    const t = f.info;
    el.innerHTML = `<div class="filmc" ${t.poster ? '' : 'style="grid-template-columns:1fr"'}>${t.poster ? `<img src="/media/${cur.id}/tmdb/poster.jpg" alt="" onerror="this.parentNode.style.gridTemplateColumns='1fr';this.remove()">` : ''}<div style="min-width:0">
      <div class="t">${esc(t.title)}</div><div class="m">${[t.year, t.episode && t.episode.label, (t.genres || []).slice(0, 3).join(', ')].filter(Boolean).map(esc).join(' · ')}</div>
      ${t.director && t.director.length ? `<div class="m">${t.kind === 'tv' ? 'Created by' : 'Directed by'} ${esc(t.director.join(', '))}</div>` : ''}
      <div class="o">${esc((t.episode && t.episode.overview) || t.overview || '')}</div>
      <div class="acts"><button class="btn ghost" id="fWrong">Wrong film?</button><button class="btn ghost" id="fOpen">TMDB page</button></div></div></div>
      <div id="tfind"></div><div class="credit">This product uses the TMDB API but is not endorsed or certified by TMDB.</div>`;
    $('#fWrong').onclick = () => tmdbFind(f.guess.title);
    $('#fOpen').onclick = () => api('/api/browse', {url: t.url}).catch(() => {});
  } else if (f.has_key) {
    el.innerHTML = `<div class="lead">${f.msg && !f.missed ? `<span class="st-err">${esc(f.msg)}</span>` : f.missed ? `Couldn’t find “${esc(f.guess.title)}” on TMDB by its file name.` : 'Look up this film on TMDB to get its cast and put names on the people.'}</div>
      <div id="tfind"></div><div class="credit">This product uses the TMDB API but is not endorsed or certified by TMDB.</div>`;
    tmdbFind(f.guess.title, !f.missed);
  } else {
    el.innerHTML = `<div class="lead">Add a TMDB key in Settings to get the film’s cast and name people automatically.</div>`;
  }
}
async function tmdbFind(q, auto = false) {
  const box = $('#tfind'); if (!box) return;
  box.className = 'tfind';
  box.innerHTML = `<div class="row"><input type="text" id="tq" value="${esc(q || '')}" placeholder="Film or show title"><button class="btn" id="tgo">Find</button></div><div id="tlist"></div>`;
  const vid = cur.id;
  const go = async () => {
    $('#tlist').innerHTML = '<div class="empty" style="padding:8px 4px">Searching TMDB…</div>';
    const r = await api(`/api/video/${vid}/tmdb-search`, {q: $('#tq').value}).catch(e => ({results: [], error: e.message}));
    if (!cur || cur.id !== vid || !$('#tlist')) return;
    if (r.error) { $('#tlist').innerHTML = `<div class="empty st-err" style="padding:8px 4px">${esc(r.error)}</div>`; return; }
    if (!r.results.length) { $('#tlist').innerHTML = '<div class="empty" style="padding:8px 4px">No matches — try another spelling.</div>'; return; }
    $('#tlist').innerHTML = r.results.slice(0, 8).map((c, i) => `<div class="tres" data-i="${i}">${c.poster ? `<img src="${c.poster}" alt="">` : '<div class="ph"></div>'}<div style="min-width:0"><div style="font-weight:500">${esc(c.title)}</div><div class="m">${c.year || ''} · ${c.kind === 'tv' ? 'TV' : 'Film'}</div></div></div>`).join('');
    $('#tlist').querySelectorAll('.tres').forEach(el => el.onclick = async () => {
      const c = r.results[+el.dataset.i];
      $('#tlist').innerHTML = '<div class="empty" style="padding:8px 4px">Getting the cast…</div>';
      const res = await api(`/api/video/${vid}/tmdb-pick`, {kind: c.kind, id: c.id}).catch(e => ({error: e.message}));
      if (!cur || cur.id !== vid) return;
      if (res.error) { toast(res.error); go(); return; }
      toast(`Linked to ${c.title}`); loadPeople(true);
    });
  };
  $('#tgo').onclick = go;
  $('#tq').onkeydown = e => { if (e.key === 'Enter') go(); e.stopPropagation(); };
  if (!auto) setTimeout(() => $('#tq').focus(), 0);
}
function personMarks() {
  const p = peopleData && peopleData.people.find(x => x.id === selPerson);
  return p ? p.ranges.map(([a, b]) => ({vid: curId, t0: a, t1: b, t: a})) : [];
}
let allPeople = '';
function renderPeople() {
  const el = $('#people'), p = peopleData, ix = (cur && cur.ix) || {};
  if (!p || !p.indexed) {
    el.innerHTML = `<div class="empty">${ix.state === 'running' || ix.state === 'queued' ? 'Finding people… they’ll show up here when indexing finishes.' : 'Index this video with “People” to see who’s in it.'}</div>` +
      (ix.state === 'running' || ix.state === 'queued' ? '' : `<div style="padding:0 10px"><button class="btn" id="pIx">Index this video…</button></div>`);
    if ($('#pIx')) $('#pIx').onclick = openIndex;
    return;
  }
  if (!p.people.length) {
    el.innerHTML = `<div class="empty">No people found.<div class="fine">Drawn characters usually aren’t detected as faces — Search works for them instead (try “blue genie” or “red-haired mermaid”).</div></div>`;
    return;
  }
  const cast = (filmData && filmData.info && filmData.info.cast) || [];
  // the main faces first; everyone with a name always shows
  const shown = allPeople === cur.id || p.people.length <= 12 ? p.people : p.people.filter((x, i) => i < 9 || x.name || x.id === selPerson);
  el.innerHTML = `<div class="rsec" style="padding-left:0"><span>People</span><em>${p.people.length}</em></div>
    <datalist id="castList">${cast.map(c => `<option value="${esc(c.name)}">${esc(c.character || '')}</option>`).join('')}</datalist>
    <div class="pgrid">${shown.map(x => `<div class="pp ${selPerson === x.id ? 'on' : ''}" data-id="${x.id}" title="On screen for ${Math.round(x.seconds)}s · double-click to rename">
      <img src="/media/${cur.id}/face/${x.id}.jpg" alt="">
      <div class="nm ${x.name ? '' : 'un'}">${esc(x.name || 'Unnamed')}</div>${x.character ? `<div class="ch">${esc(x.character)}</div>` : ''}
      <div class="sec">${fmtDur(x.seconds)}${x.auto ? ' · from TMDB' : ''}</div></div>`).join('')}</div>
    ${shown.length < p.people.length ? `<button class="btn ghost wide" id="pAll">Show all ${p.people.length} people</button>` : ''}
    <div id="pdetail"></div>`;
  if ($('#pAll')) $('#pAll').onclick = () => { allPeople = cur.id; renderPeople(); };
  el.querySelectorAll('.pp').forEach(d => {
    d.onclick = e => { if (e.detail > 1 || e.target.matches('input')) return; selPerson = selPerson === d.dataset.id ? null : d.dataset.id; renderPersonDetail(); };
    d.ondblclick = () => { selPerson = d.dataset.id; renderPersonDetail(); renamePerson(d); };
  });
  renderPersonDetail();
}
function renderPersonDetail() {
  const p = peopleData; if (!p || !$('#pdetail')) return;
  document.querySelectorAll('.pp').forEach(d => d.classList.toggle('on', d.dataset.id === selPerson));
  $('#pdetail').innerHTML = '';
  if (selPerson) {
    const x = p.people.find(q => q.id === selPerson);
    if (x) {
      $('#pdetail').innerHTML = `<div class="pdetail"><div class="rsec" style="padding-left:0"><span>${esc(x.name || 'This person')} appears</span><button class="btn ghost" id="pRename" style="height:22px;font-size:11px;padding:0 6px">Rename</button></div>` +
        x.ranges.map(([a, b], i) => `<div class="res" data-i="${i}"><div class="th" style="background-image:url('/media/${cur.id}/at/${((a + b) / 2).toFixed(1)}')"></div><div><div class="a">${fmt(a)} → ${fmt(b)}</div><div class="b">${(b - a).toFixed(1)}s</div></div></div>`).join('') + '</div>';
      $('#pRename').onclick = () => renamePerson(document.querySelector(`.pp[data-id="${selPerson}"]`));
      $('#pdetail').querySelectorAll('.res').forEach(r => r.onclick = () => {
        $('#pdetail').querySelectorAll('.res.on').forEach(q => q.classList.remove('on')); r.classList.add('on');
        setNav(true);
        const [a, b] = x.ranges[+r.dataset.i]; goTo({vid: curId, kind: 'person', t: a, t0: a, t1: b});
      });
    }
  }
  marks = personMarks(); draw();
}
function fmtDur(s) { s = Math.round(s); return s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`; }
function renamePerson(d) {
  if (!d) return;
  const x = peopleData.people.find(q => q.id === d.dataset.id);
  const nm = d.querySelector('.nm');
  nm.outerHTML = `<input type="text" list="castList" value="${esc(x.name || '')}" placeholder="Name">`;
  const inp = d.querySelector('input');
  inp.focus(); inp.select();
  let over = false;
  const vid = cur.id;
  const save = async () => { if (over) return; over = true; const r = await api(`/api/video/${vid}/name`, {pid: x.id, name: inp.value}).catch(() => null); if (r && cur && cur.id === vid) { peopleData = r; renderPeople(); } };
  inp.onkeydown = e => { e.stopPropagation(); if (e.key === 'Enter') save(); if (e.key === 'Escape') { over = true; renderPeople(); } };
  inp.onblur = save;
  inp.onclick = e => e.stopPropagation();
}

// ---- hide / show the video list (remembered)
function toggleSide(on, quiet = false) {
  const hide = on === undefined ? !$('#app').classList.contains('noside') : !on;
  $('#app').classList.toggle('noside', hide);
  $('#btnSide').title = hide ? 'Show the video list (B)' : 'Hide the video list (B)';
  $('#btnSide').setAttribute('aria-pressed', String(!hide));
  if (!quiet) pref({ui_side: !hide});
  requestAnimationFrame(() => { try { resize(); } catch (e) {} draw(); });
}
$('#btnSide').onclick = () => toggleSide();

window.addEventListener('keydown', e => {
  if (e.key === 'Escape' && $('#ixM').classList.contains('on')) { $('#ixM').classList.remove('on'); return; }
  if (e.target.matches('input, select, textarea') || e.metaKey || e.ctrlKey || e.altKey || modalOpen()) return;
  if (resNav && (e.key === 'ArrowDown' || e.key === 'ArrowUp') && !e.shiftKey) {
    if (stepResult(e.key === 'ArrowDown' ? 1 : -1)) { e.preventDefault(); e.stopPropagation(); }
    return;
  }
  if (resNav && e.key === 'Escape') { setNav(false); return; }
  if (e.key === '/') { e.preventDefault(); setPane('search'); $('#q').select(); }
  else if ((e.key === 'f' || e.key === 'F') && !e.shiftKey) { e.preventDefault(); findSimilar(); }
  else if ((e.key === 'b' || e.key === 'B') && !e.shiftKey) { e.preventDefault(); toggleSide(); }
}, true);
setPane(pane, true);
