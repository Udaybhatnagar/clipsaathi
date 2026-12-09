/* ClipSaathi frontend — plain JavaScript, no build step. */
const app = document.getElementById('app');

const state = {
  status: null,
  file: null,
  fileUrl: null,
  uploading: false,
  uploadPct: 0,
  options: { clips: 10, lang: 'auto', preset: 'medium', layout: 'blur', style: 'yellow', captions: true },
  jobs: [],
  source: 'file', // 'file' | 'link'
  link: { url: '', info: null, loading: false, error: '', confirm: false },
};
const YT_RE = /^https?:\/\/(www\.|m\.|music\.)?(youtube\.com\/(watch\?|shorts\/|live\/)|youtu\.be\/)\S+$/i;

const PRESETS = {
  short: { min: 15, max: 30, label: 'Short', sub: '15–30s' },
  medium: { min: 20, max: 60, label: 'Medium', sub: '20–60s' },
  long: { min: 45, max: 90, label: 'Long', sub: '45–90s' },
};
const STYLE_NAMES = { yellow: 'Yellow pop', green: 'Green pop', box: 'Black box', white: 'Clean white' };
const LANGS = { auto: 'Auto detect', hi: 'Hindi', en: 'English' };
const STEPS = [
  { label: 'Extract audio', at: 5 },
  { label: 'Transcribe', at: 12 },
  { label: 'Best moments', at: 40 },
  { label: 'Render clips', at: 50 },
  { label: 'Done', at: 100 },
];

/* ---------- helpers ---------- */
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const fmtTime = (sec) => {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
};
const fmtSize = (b) => (b > 1e9 ? `${(b / 1e9).toFixed(2)} GB` : `${(b / 1e6).toFixed(1)} MB`);
const ago = (ts) => {
  const s = Date.now() / 1000 - ts;
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(ts * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
};

async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: opts.body && typeof opts.body === 'string' ? { 'Content-Type': 'application/json' } : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

let toastTimer;
function toast(msg, error = false) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = `toast show${error ? ' error' : ''}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.className = 'toast'), 3200);
}

/* ---------- status pills + settings ---------- */
async function loadStatus() {
  try {
    state.status = await api('/api/status');
  } catch {
    state.status = null;
  }
  const s = state.status;
  const pills = document.getElementById('status-pills');
  if (!s) {
    pills.innerHTML = '<span class="pill missing"><span class="dot"></span>App not reachable</span>';
    return;
  }
  const pill = (ok, label, optional) =>
    `<span class="pill ${ok ? 'ok' : optional ? '' : 'missing'}"><span class="dot"></span>${label}${ok ? '' : optional ? ' (optional)' : ' missing'}</span>`;
  pills.innerHTML = pill(s.ffmpeg, 'FFmpeg') + pill(s.groq, 'Groq key') + pill(s.gemini, 'Gemini key', true);
}

const dialog = document.getElementById('settings');
const settingsForm = document.getElementById('settings-form');
async function openSettings() {
  document.getElementById('settings-error').textContent = '';
  try {
    const s = await api('/api/settings');
    settingsForm.groq_key.value = s.groq_key;
    settingsForm.gemini_key.value = s.gemini_key;
    settingsForm.gemini_model.value = s.gemini_model;
    settingsForm.groq_model.value = s.groq_model;
  } catch (e) {
    toast(e.message, true);
  }
  dialog.showModal();
}
document.getElementById('open-settings').addEventListener('click', openSettings);
document.getElementById('save-settings').addEventListener('click', async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(settingsForm));
  try {
    await api('/api/settings', { method: 'POST', body: JSON.stringify(body) });
    dialog.close();
    toast('Settings saved');
    await loadStatus();
    route();
  } catch (err) {
    document.getElementById('settings-error').textContent = err.message;
  }
});

/* ---------- home page ---------- */
function setupBanner() {
  const s = state.status;
  if (!s) return '';
  if (!s.ffmpeg)
    return `<div class="banner" role="alert"><div><strong>FFmpeg is not installed</strong>
      <p>Open Command Prompt and run <code>winget install Gyan.FFmpeg</code>, then close and restart ClipSaathi.</p></div></div>`;
  if (!s.groq)
    return `<div class="banner" role="alert"><div><strong>Add your free Groq key to start</strong>
      <p>It turns speech into captions. Takes 1 minute, no card needed.</p></div>
      <button class="btn btn-primary btn-sm" data-action="settings" type="button">Add key</button></div>`;
  return '';
}

function optionsHtml() {
  const o = state.options;
  const seg = (name, values, current) =>
    `<div class="segmented" role="group">${Object.entries(values)
      .map(([v, label]) => `<button type="button" data-opt="${name}" data-value="${v}" aria-pressed="${current === v}">${label}</button>`)
      .join('')}</div>`;
  const sample = (style) => {
    const hl = style === 'yellow' ? 'hl-yellow' : style === 'green' ? 'hl-green' : '';
    return `<span class="sample ${style === 'box' ? 'box' : ''}">आज का <span class="${hl || (style === 'box' ? 'hl-yellow' : '')}">टिप</span></span>`;
  };
  return `
  <div class="options">
    <div>
      <span class="opt-label" id="lbl-clips">Number of clips</span>
      <div class="range-row">
        <input type="range" min="1" max="20" value="${o.clips}" data-opt="clips" aria-labelledby="lbl-clips" />
        <span class="range-value" id="clips-value">${o.clips}</span>
      </div>
    </div>
    <div class="row-2">
      <div><span class="opt-label">Spoken language</span>${seg('lang', LANGS, o.lang)}</div>
      <div><span class="opt-label">Clip length</span>${seg('preset', Object.fromEntries(Object.entries(PRESETS).map(([k, p]) => [k, `${p.label} <span class="muted">${p.sub}</span>`])), o.preset)}</div>
    </div>
    <div>
      <span class="opt-label">Caption style</span>
      <div class="styles" role="group">
        ${Object.entries(STYLE_NAMES)
          .map(([k, name]) => `<button type="button" class="style-card" data-opt="style" data-value="${k}" aria-pressed="${o.style === k && o.captions}">${sample(k)}${name}</button>`)
          .join('')}
      </div>
      <label class="muted" style="display:flex;gap:8px;align-items:center;margin-top:10px;font-size:13.5px">
        <input type="checkbox" data-opt="captions" ${o.captions ? '' : 'checked'} /> No captions
      </label>
    </div>
    <div>
      <span class="opt-label">Layout</span>
      <div class="layouts" role="group">
        <button type="button" class="layout-card" data-opt="layout" data-value="blur" aria-pressed="${o.layout === 'blur'}">
          <span class="phone" aria-hidden="true"><span class="frame"></span></span>
          <span><strong>Full frame</strong><span>Whole video on a blurred background. Best for podcasts, 2 people, screens.</span></span>
        </button>
        <button type="button" class="layout-card" data-opt="layout" data-value="crop" aria-pressed="${o.layout === 'crop'}">
          <span class="phone fill" aria-hidden="true"><span class="frame"></span></span>
          <span><strong>Fill screen</strong><span>Crops the sides. Best for one person talking to camera.</span></span>
        </button>
      </div>
    </div>
  </div>`;
}

function sourceTabsHtml() {
  const tab = (v, label) =>
    `<button type="button" role="tab" data-source="${v}" aria-selected="${state.source === v}" aria-pressed="${state.source === v}">${label}</button>`;
  return `<div class="segmented source-tabs" role="tablist" aria-label="Video source">${tab('file', 'Upload a file')}${tab('link', 'YouTube link')}</div>`;
}

function linkHtml() {
  if (state.status && !state.status.ytdlp) {
    return `<div class="banner" role="alert"><div><strong>One more install for YouTube links</strong>
      <p>Close ClipSaathi, run <code>python -m pip install yt-dlp</code> in Command Prompt, then start ClipSaathi again.</p></div></div>`;
  }
  const l = state.link;
  return `<div class="link-row">
      <input id="link-input" type="url" inputmode="url" autocomplete="off" aria-label="YouTube link"
        placeholder="Paste a YouTube link — youtube.com/watch?v=… or youtu.be/…" value="${esc(l.url)}" />
      <button class="btn btn-ghost" type="button" data-action="check-link" ${l.loading ? 'disabled' : ''}>${l.loading ? 'Checking…' : 'Check'}</button>
    </div>
    ${l.error ? `<p class="form-error" role="alert" style="margin-top:10px">${esc(l.error)}</p>` : ''}
    ${l.info ? `<div class="file-chosen" style="margin-top:12px">
        ${l.info.thumbnail ? `<img src="${esc(l.info.thumbnail)}" alt="" class="thumb" />` : ''}
        <div class="meta"><div class="name" title="${esc(l.info.title)}">${esc(l.info.title)}</div>
        <div class="muted">${esc(l.info.channel)}${l.info.channel ? ' · ' : ''}${fmtTime(l.info.duration)}</div></div>
      </div>` : ''}
    <label class="confirm"><input type="checkbox" data-action="confirm" ${l.confirm ? 'checked' : ''} />
      I own this video or have the creator's permission to use it</label>`;
}

function uploaderHtml() {
  if (state.source === 'link') return linkHtml();
  if (state.uploading) {
    return `<div class="file-chosen"><div class="meta"><div class="name">${esc(state.file.name)}</div><div class="muted">${fmtSize(state.file.size)}</div></div></div>
      <div class="upload-progress"><div class="bar"><span style="width:${state.uploadPct}%"></span></div>
      <div class="bar-label"><span>Uploading to ClipSaathi…</span><span>${state.uploadPct}%</span></div></div>`;
  }
  if (state.file) {
    return `<div class="file-chosen">
        <video src="${state.fileUrl}" muted preload="metadata"></video>
        <div class="meta"><div class="name">${esc(state.file.name)}</div><div class="muted" id="file-meta">${fmtSize(state.file.size)}</div></div>
        <button class="btn btn-ghost btn-sm" type="button" data-action="clear-file">Change</button>
      </div>`;
  }
  return `<label class="dropzone" id="dropzone">
      <input type="file" accept="video/*,.mkv" id="file-input" aria-label="Choose a video" />
      <span class="dz-icon" aria-hidden="true"><svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4M7 9l5-5 5 5M4 20h16"/></svg></span>
      <span class="dz-title">Drop your long video here</span>
      <span class="dz-sub">or click to choose · MP4, MOV, MKV · podcasts, classes, vlogs</span>
    </label>`;
}

function historyHtml() {
  if (!state.jobs.length) return '<div class="empty">Your videos will appear here.</div>';
  return `<div class="history">${state.jobs
    .map((j) => {
      const running = j.status === 'running' || j.status === 'queued';
      const label = { done: `${j.clip_count} clips`, running: `${j.progress}%`, queued: 'In queue', failed: 'Failed' }[j.status] || j.status;
      return `<a class="history-item" href="#/job/${j.id}">
        <span class="h-icon" aria-hidden="true">${j.status === 'done' ? '▶' : running ? '…' : '!'}</span>
        <span class="h-main">
          <span class="h-name" title="${esc(j.name)}">${esc(j.name)}</span>
          <span class="h-sub">${ago(j.created_at)} · ${LANGS[j.options?.lang] || ''} · ${STYLE_NAMES[j.options?.style] || ''}</span>
          ${running ? `<span class="mini-bar"><span style="width:${j.progress}%"></span></span>` : ''}
        </span>
        <span class="badge ${j.status}">${label}</span>
      </a>`;
    })
    .join('')}</div>`;
}

function renderHome() {
  const ready = state.status?.ffmpeg && state.status?.groq;
  const haveSource = state.source === 'link' ? Boolean(state.link.info && state.link.confirm) : Boolean(state.file);
  app.innerHTML = `
    ${setupBanner()}
    <section class="hero">
      <h1>Long video in. Viral-ready clips out.</h1>
      <p>Upload a podcast, class or vlog. ClipSaathi finds the best moments, makes vertical 9:16 clips and adds word-by-word Hindi or English captions.</p>
    </section>
    <div class="grid-main">
      <section class="card" aria-labelledby="new-title">
        <h2 id="new-title">New video</h2>
        <p class="card-sub">Everything runs on your computer. Your video is not uploaded anywhere else — only the audio goes to Groq for captions.</p>
        ${sourceTabsHtml()}
        <div id="uploader">${uploaderHtml()}</div>
        ${optionsHtml()}
        <button class="btn btn-primary btn-lg btn-block" style="margin-top:24px" type="button" data-action="start" ${!haveSource || state.uploading || !ready ? 'disabled' : ''}>
          ${state.uploading ? (state.source === 'link' ? 'Starting…' : 'Uploading…') : `Make ${state.options.clips} clips`}
        </button>
      </section>
      <section class="card" aria-labelledby="hist-title">
        <h2 id="hist-title">Your videos</h2>
        <p class="card-sub">One video is processed at a time. You can close this tab — work continues.</p>
        <div id="history">${historyHtml()}</div>
      </section>
    </div>`;
  bindHome();
}

let linkTimer = null;
async function checkLink(url) {
  url = url.trim();
  state.link.url = url;
  if (!YT_RE.test(url)) {
    state.link = { ...state.link, info: null, loading: false, error: url ? 'This does not look like a YouTube video link.' : '' };
    renderHome();
    return;
  }
  state.link = { ...state.link, info: null, loading: true, error: '' };
  renderHome();
  try {
    const info = await api(`/api/link-info?url=${encodeURIComponent(url)}`);
    if (state.link.url !== url) return; // user changed the link meanwhile
    state.link = { ...state.link, info, loading: false };
  } catch (e) {
    if (state.link.url !== url) return;
    state.link = { ...state.link, loading: false, error: e.message };
  }
  renderHome();
}

function bindHome() {
  app.querySelectorAll('[data-action="settings"]').forEach((b) => b.addEventListener('click', openSettings));
  app.querySelectorAll('[data-source]').forEach((b) =>
    b.addEventListener('click', () => {
      state.source = b.dataset.source;
      renderHome();
      if (state.source === 'link') document.getElementById('link-input')?.focus();
    }),
  );
  const linkInput = document.getElementById('link-input');
  if (linkInput) {
    linkInput.addEventListener('input', () => {
      state.link.url = linkInput.value;
      clearTimeout(linkTimer);
      if (YT_RE.test(linkInput.value.trim())) linkTimer = setTimeout(() => checkLink(linkInput.value), 600);
    });
    linkInput.addEventListener('keydown', (e) => e.key === 'Enter' && (e.preventDefault(), checkLink(linkInput.value)));
  }
  app.querySelector('[data-action="check-link"]')?.addEventListener('click', () => checkLink(document.getElementById('link-input').value));
  app.querySelector('[data-action="confirm"]')?.addEventListener('change', (e) => {
    state.link.confirm = e.target.checked;
    const start = app.querySelector('[data-action="start"]');
    if (start) start.disabled = !(state.link.info && state.link.confirm) || !(state.status?.ffmpeg && state.status?.groq);
  });
  const input = document.getElementById('file-input');
  const dz = document.getElementById('dropzone');
  if (input) input.addEventListener('change', () => input.files[0] && chooseFile(input.files[0]));
  if (dz) {
    ['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => (e.preventDefault(), dz.classList.add('drag'))));
    ['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, () => dz.classList.remove('drag')));
    dz.addEventListener('drop', (e) => {
      e.preventDefault();
      const f = e.dataTransfer.files[0];
      if (f) chooseFile(f);
    });
  }
  const vid = app.querySelector('.file-chosen video');
  if (vid) vid.addEventListener('loadedmetadata', () => {
    const meta = document.getElementById('file-meta');
    if (meta) meta.textContent = `${fmtSize(state.file.size)} · ${fmtTime(vid.duration)}`;
  });
  app.querySelector('[data-action="clear-file"]')?.addEventListener('click', () => {
    if (state.fileUrl) URL.revokeObjectURL(state.fileUrl);
    state.file = null;
    state.fileUrl = null;
    renderHome();
  });
  app.querySelectorAll('[data-opt]').forEach((el) => {
    const opt = el.dataset.opt;
    if (opt === 'clips') {
      el.addEventListener('input', () => {
        state.options.clips = Number(el.value);
        document.getElementById('clips-value').textContent = el.value;
        const start = app.querySelector('[data-action="start"]');
        if (start && !state.uploading) start.textContent = `Make ${el.value} clips`;
      });
    } else if (opt === 'captions') {
      el.addEventListener('change', () => {
        state.options.captions = !el.checked;
        renderHome();
      });
    } else {
      el.addEventListener('click', () => {
        state.options[opt] = el.dataset.value;
        if (opt === 'style') state.options.captions = true;
        renderHome();
      });
    }
  });
  app.querySelector('[data-action="start"]')?.addEventListener('click', startUpload);
}

function chooseFile(f) {
  if (!f.type.startsWith('video/') && !/\.(mkv|mov|mp4|webm|avi|m4v)$/i.test(f.name)) {
    toast('Please choose a video file', true);
    return;
  }
  if (state.fileUrl) URL.revokeObjectURL(state.fileUrl);
  state.file = f;
  state.fileUrl = URL.createObjectURL(f);
  renderHome();
}

async function startFromLink() {
  const o = state.options;
  const p = PRESETS[o.preset];
  state.uploading = true;
  renderHome();
  try {
    const job = await api('/api/jobs/link', {
      method: 'POST',
      body: JSON.stringify({
        url: state.link.url, confirm: state.link.confirm, title: state.link.info?.title,
        clips: o.clips, lang: o.lang, min: p.min, max: p.max, layout: o.layout, style: o.style, captions: o.captions,
      }),
    });
    state.uploading = false;
    state.link = { url: '', info: null, loading: false, error: '', confirm: false };
    location.hash = `#/job/${job.id}`;
  } catch (e) {
    state.uploading = false;
    toast(e.message, true);
    renderHome();
  }
}

function startUpload() {
  if (state.source === 'link') return startFromLink();
  const o = state.options;
  const p = PRESETS[o.preset];
  const qs = new URLSearchParams({
    filename: state.file.name, clips: o.clips, lang: o.lang, min: p.min, max: p.max,
    layout: o.layout, style: o.style, captions: o.captions,
  });
  const xhr = new XMLHttpRequest();
  xhr.open('POST', `/api/jobs?${qs}`);
  xhr.setRequestHeader('Content-Type', state.file.type || 'application/octet-stream');
  state.uploading = true;
  state.uploadPct = 0;
  renderHome();
  xhr.upload.onprogress = (e) => {
    if (!e.lengthComputable) return;
    state.uploadPct = Math.round((e.loaded / e.total) * 100);
    const bar = app.querySelector('.upload-progress .bar span');
    const lbl = app.querySelector('.upload-progress .bar-label span:last-child');
    if (bar) bar.style.width = `${state.uploadPct}%`;
    if (lbl) lbl.textContent = `${state.uploadPct}%`;
  };
  xhr.onload = () => {
    state.uploading = false;
    let data = {};
    try {
      data = JSON.parse(xhr.responseText);
    } catch {}
    if (xhr.status >= 200 && xhr.status < 300) {
      if (state.fileUrl) URL.revokeObjectURL(state.fileUrl);
      state.file = null;
      state.fileUrl = null;
      location.hash = `#/job/${data.id}`;
    } else {
      toast(data.error || 'Upload failed', true);
      renderHome();
    }
  };
  xhr.onerror = () => {
    state.uploading = false;
    toast('Upload failed — is ClipSaathi still running?', true);
    renderHome();
  };
  xhr.send(state.file);
}

async function loadJobs() {
  try {
    state.jobs = (await api('/api/jobs')).jobs;
  } catch {
    state.jobs = [];
  }
}

/* ---------- job page ---------- */
let pollTimer = null;
let jobRenderedDone = null;

function progressHtml(job) {
  const pct = job.progress || 0;
  // Link jobs: downloading is the first step, and the rest is scaled into 25–100%
  const steps = job.source_url
    ? [{ label: 'Download', at: 0 }, ...STEPS.map((s) => ({ ...s, at: 25 + Math.round(s.at * 0.75) }))]
    : STEPS;
  const activeIndex = steps.findIndex((s, i) => pct >= s.at && (i === steps.length - 1 || pct < steps[i + 1].at));
  return `<section class="card progress-card">
    <div style="display:flex;justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap">
      <div><div class="muted" style="font-weight:600">${esc(job.status === 'queued' ? 'Waiting for the previous video to finish' : job.step || 'Working')}</div>
      <div class="big-pct">${pct}%</div></div>
      <div class="muted" style="font-size:13.5px">You can leave this page. Processing continues in the background.</div>
    </div>
    <div class="bar" style="margin-top:14px"><span style="width:${pct}%"></span></div>
    <div class="steps">${steps.map((s, i) => `<div class="step ${i < activeIndex ? 'done' : i === activeIndex && job.status === 'running' ? 'active' : ''}">${i < activeIndex ? '✓ ' : ''}${s.label}</div>`).join('')}</div>
    <details style="margin-top:14px"><summary class="muted" style="cursor:pointer;font-size:13.5px">Show details</summary>
      <div class="log">${esc((job.log || []).join('\n')) || 'Starting…'}</div></details>
  </section>`;
}

function clipCard(c, i) {
  const caption = [c.hook, (c.hashtags || []).join(' ')].filter(Boolean).join('\n\n');
  return `<article class="clip">
    <video src="${esc(c.url)}" controls preload="metadata" playsinline></video>
    <div class="clip-body">
      <div class="clip-top">
        <div class="clip-title">${i + 1}. ${esc(c.title || 'Clip')}</div>
        ${c.score ? `<span class="score ${c.score >= 8 ? 'hot' : ''}" title="Virality score">${esc(c.score)}/10</span>` : ''}
      </div>
      <div class="clip-meta">${fmtTime(c.start)}–${fmtTime(c.end)} · ${Math.round(c.length)}s</div>
      ${c.hook ? `<div class="clip-caption">${esc(c.hook)}</div>` : ''}
      ${c.hashtags?.length ? `<div class="tags">${esc(c.hashtags.join(' '))}</div>` : ''}
      ${c.reason ? `<div class="clip-meta">Why: ${esc(c.reason)}</div>` : ''}
      <div class="clip-actions">
        <button class="btn btn-ghost btn-sm" type="button" data-copy="${esc(caption)}" ${caption ? '' : 'disabled'}>Copy caption</button>
        <a class="btn btn-primary btn-sm" href="${esc(c.url)}?download=1" download>Download</a>
      </div>
    </div>
  </article>`;
}

function restyleHtml(job) {
  const o = job.options;
  const seg = (name, values, current) =>
    `<div class="segmented" role="group">${Object.entries(values)
      .map(([v, label]) => `<button type="button" data-restyle="${name}" data-value="${v}" aria-pressed="${String(current) === v}">${label}</button>`)
      .join('')}</div>`;
  return `<section class="card restyle" aria-label="Change style">
    <div><span class="opt-label">Caption style</span>${seg('style', { ...STYLE_NAMES, none: 'No captions' }, o.captions ? o.style : 'none')}</div>
    <div><span class="opt-label">Layout</span>${seg('layout', { blur: 'Full frame', crop: 'Fill screen' }, o.layout)}</div>
    <button class="btn btn-primary" type="button" data-action="rerender" disabled>Apply to all clips</button>
  </section>`;
}

async function renderJob(id) {
  clearTimeout(pollTimer);
  let job;
  try {
    job = await api(`/api/jobs/${id}`);
  } catch (e) {
    app.innerHTML = `<a class="back" href="#/">← All videos</a><div class="error-box">${esc(e.message)}</div>`;
    return;
  }
  if (!location.hash.endsWith(id)) return; // user navigated away while loading

  const running = job.status === 'queued' || job.status === 'running';
  // Do not rebuild a finished page on every poll (that would restart the video players)
  if (!running && jobRenderedDone === `${id}:${job.status}:${job.finished_at}`) return;

  const head = `<a class="back" href="#/">← All videos</a>
    <div class="job-head">
      <div><h1>${esc(job.name)}</h1>
        <div class="sub">${LANGS[job.options.lang]} · ${PRESETS[Object.keys(PRESETS).find((k) => PRESETS[k].min === job.options.min && PRESETS[k].max === job.options.max)]?.label || `${job.options.min}–${job.options.max}s`} clips · ${job.options.layout === 'crop' ? 'Fill screen' : 'Full frame'}</div></div>
      <div class="job-actions">
        ${job.has_transcript ? `<a class="btn btn-ghost btn-sm" href="/files/${job.id}/transcript.txt?download=1">Transcript</a>` : ''}
        ${job.status === 'done' && job.clips.length ? `<a class="btn btn-ghost btn-sm" href="/files/${job.id}/post_captions.txt?download=1">All captions (.txt)</a>` : ''}
        ${!running ? '<button class="btn btn-danger btn-sm" type="button" data-action="delete">Delete</button>' : ''}
      </div>
    </div>`;

  if (running) {
    app.innerHTML = head + progressHtml(job);
    pollTimer = setTimeout(() => renderJob(id), 1500);
  } else if (job.status === 'failed') {
    app.innerHTML = head + `<div class="error-box" role="alert"><strong>This video could not be processed.</strong><br />${esc(job.error)}</div>
      <div style="display:flex;gap:10px;margin-top:16px;flex-wrap:wrap">
        <button class="btn btn-primary" type="button" data-action="retry">Try again</button>
        <button class="btn btn-ghost" type="button" data-action="settings">Check API keys</button>
      </div>
      <details style="margin-top:18px"><summary class="muted" style="cursor:pointer">Technical details</summary><div class="log">${esc((job.log || []).join('\n'))}</div></details>`;
    jobRenderedDone = `${id}:${job.status}:${job.finished_at}`;
  } else {
    app.innerHTML = head + restyleHtml(job) + `<div class="clips">${job.clips.map(clipCard).join('') || '<div class="empty">No clips were made.</div>'}</div>`;
    jobRenderedDone = `${id}:${job.status}:${job.finished_at}`;
  }
  bindJob(job);
}

function bindJob(job) {
  app.querySelectorAll('[data-action="settings"]').forEach((b) => b.addEventListener('click', openSettings));
  app.querySelectorAll('[data-copy]').forEach((b) =>
    b.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(b.dataset.copy);
        toast('Caption copied');
      } catch {
        toast('Could not copy — select the text manually', true);
      }
    }),
  );
  app.querySelector('[data-action="delete"]')?.addEventListener('click', async () => {
    if (!confirm(`Delete "${job.name}" and all its clips from this computer?`)) return;
    try {
      await api(`/api/jobs/${job.id}`, { method: 'DELETE' });
      toast('Deleted');
      location.hash = '#/';
    } catch (e) {
      toast(e.message, true);
    }
  });
  const rerender = async (changes) => {
    try {
      jobRenderedDone = null;
      await api(`/api/jobs/${job.id}/rerender`, { method: 'POST', body: JSON.stringify(changes) });
      renderJob(job.id);
    } catch (e) {
      toast(e.message, true);
    }
  };
  app.querySelector('[data-action="retry"]')?.addEventListener('click', () => rerender({}));

  // Restyle: pick new style / layout, then apply
  const pending = { style: job.options.captions ? job.options.style : 'none', layout: job.options.layout };
  const applyBtn = app.querySelector('[data-action="rerender"]');
  app.querySelectorAll('[data-restyle]').forEach((b) =>
    b.addEventListener('click', () => {
      pending[b.dataset.restyle] = b.dataset.value;
      app.querySelectorAll(`[data-restyle="${b.dataset.restyle}"]`).forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
      const changed = pending.style !== (job.options.captions ? job.options.style : 'none') || pending.layout !== job.options.layout;
      applyBtn.disabled = !changed;
    }),
  );
  applyBtn?.addEventListener('click', () =>
    rerender({
      layout: pending.layout,
      style: pending.style === 'none' ? job.options.style : pending.style,
      captions: pending.style !== 'none',
    }),
  );
}

/* ---------- router ---------- */
let homePoll = null;
async function route() {
  clearTimeout(pollTimer);
  clearInterval(homePoll);
  const m = location.hash.match(/^#\/job\/([a-f0-9]{12})$/);
  if (m) {
    jobRenderedDone = null;
    renderJob(m[1]);
    return;
  }
  await loadJobs();
  renderHome();
  homePoll = setInterval(async () => {
    if (!state.jobs.some((j) => j.status === 'queued' || j.status === 'running')) return;
    await loadJobs();
    const h = document.getElementById('history');
    if (h) h.innerHTML = historyHtml();
  }, 2500);
}

window.addEventListener('hashchange', route);
loadStatus().then(route);
