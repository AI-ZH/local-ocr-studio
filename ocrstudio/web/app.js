/* Local OCR Studio · 前端逻辑（无任何外部依赖，全部本地运行） */
'use strict';

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const state = {
  files: [],        // {file, name, size}
  jobId: null,
  job: null,
  current: 0,       // 当前文件下标
  page: 0,          // 当前页
  boxes: [],        // 当前页文本框
  pageW: 1,
  pageH: 1,
  pollTimer: null,
  pages: [],        // 当前文件的页面文字
  outputs: [],
};

const SETTING_IDS = ['mode', 'dpi', 'model', 'upscale', 'lang', 'workers'];

/* ------------------------------------------------------------------ 工具 */
function toast(msg, ms = 1800) {
  const el = document.createElement('div');
  el.className = 'toast show';
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => { el.classList.remove('show'); setTimeout(() => el.remove(), 250); }, ms);
}

function esc(value) {
  return String(value).replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[ch]);
}

function humanSize(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + ' KB';
  return (bytes / 1024 / 1024).toFixed(1) + ' MB';
}

function formats() {
  return $$('[data-format]').filter((el) => el.checked).map((el) => el.dataset.format).join(',');
}

/* ------------------------------------------------------------- 设置持久化 */
function loadSettings() {
  try {
    const saved = JSON.parse(localStorage.getItem('ocrstudio.settings') || '{}');
    SETTING_IDS.forEach((id) => { if (saved[id] !== undefined) $('#' + id).value = saved[id]; });
    if (Array.isArray(saved.formats)) {
      $$('[data-format]').forEach((el) => { el.checked = saved.formats.includes(el.dataset.format); });
    }
  } catch (e) { /* 忽略 */ }
}

function saveSettings() {
  const data = {};
  SETTING_IDS.forEach((id) => { data[id] = $('#' + id).value; });
  data.formats = formats().split(',').filter(Boolean);
  localStorage.setItem('ocrstudio.settings', JSON.stringify(data));
}

/* ----------------------------------------------------------------- 文件区 */
const ACCEPT = /\.(pdf|png|jpe?g|bmp|tiff?|webp|gif|jfif)$/i;

function addFiles(list) {
  const incoming = Array.from(list).filter((f) => ACCEPT.test(f.name) || f.type.startsWith('image/') || f.type === 'application/pdf');
  if (!incoming.length) { toast('只支持图片或 PDF'); return; }
  state.files.push(...incoming.map((f) => ({ file: f, name: f.name, size: f.size })));
  renderFiles();
}

function renderFiles() {
  const box = $('#file-list');
  box.innerHTML = '';
  state.files.forEach((item, i) => {
    const row = document.createElement('div');
    row.className = 'file-row';
    const status = item.state === 'done' ? '已完成'
      : item.state === 'error' ? '失败'
      : item.state === 'running' ? '识别中…'
      : humanSize(item.size);
    row.innerHTML = `<span class="name" title="${esc(item.name)}">${esc(item.name)}</span>
      <span class="state ${item.state || ''}">${esc(status)}</span>`;
    const del = document.createElement('button');
    del.textContent = '×';
    del.title = '移除';
    del.onclick = () => { state.files.splice(i, 1); renderFiles(); };
    row.appendChild(del);
    box.appendChild(row);
  });
  $('#file-count').textContent = state.files.length;
  $('#start').disabled = state.files.length === 0;
  $('#dropzone').classList.toggle('hidden', state.files.length > 0);
}

/* ------------------------------------------------------------------- 上传 */
async function start() {
  if (!state.files.length) return;
  saveSettings();
  const fd = new FormData();
  state.files.forEach((item) => fd.append('files', item.file, item.name));
  fd.append('mode', $('#mode').value);
  fd.append('dpi', $('#dpi').value);
  fd.append('model', $('#model').value);
  fd.append('upscale', $('#upscale').value);
  fd.append('lang', $('#lang').value);
  fd.append('formats', formats());
  fd.append('guess_merges', $('#guess-merges')?.checked ? '1' : '0');
  fd.append('deskew', $('#deskew')?.checked ? '1' : '0');
  fd.append('trim', $('#trim')?.checked ? '1' : '0');
  fd.append('keep_original', $('#keep-original')?.checked ? '1' : '0');
  fd.append('workers', $('#workers').value);

  state.files.forEach((f) => { f.state = 'pending'; });
  renderFiles();
  $('#start').disabled = true;
  $('#empty').classList.add('hidden');
  $('#result').classList.add('hidden');
  $('#progress-panel').classList.remove('hidden');
  $('#progress-title').textContent = '正在识别…';

  try {
    const resp = await fetch('/api/jobs', { method: 'POST', body: fd });
    if (!resp.ok) throw new Error(await resp.text());
    const { job_id } = await resp.json();
    state.jobId = job_id;
    poll();
  } catch (err) {
    toast('提交失败：' + err.message);
    $('#progress-title').textContent = '提交失败';
    $('#start').disabled = false;
  }
}

function poll() {
  clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(async () => {
    try {
      const resp = await fetch(`/api/jobs/${state.jobId}`);
      if (!resp.ok) throw new Error('任务已过期');
      state.job = await resp.json();
      renderProgress();
      const done = state.job.state === 'done' || state.job.state === 'error';
      if (done) {
        $('#start').disabled = false;
        const firstOk = state.job.files.findIndex((f) => f.state === 'done');
        if (firstOk >= 0) {
          $('#progress-panel').classList.add('hidden');
          $('#result').classList.remove('hidden');
          openFile(firstOk);
        } else {
          $('#progress-title').textContent = '识别失败，请查看下方提示';
        }
      } else {
        poll();
      }
    } catch (err) {
      $('#progress-title').textContent = '连接中断：' + err.message;
      $('#start').disabled = false;
    }
  }, 700);
}

function renderProgress() {
  const list = $('#progress-list');
  list.innerHTML = '';
  state.job.files.forEach((f, i) => {
    if (state.files[i]) state.files[i].state = f.state;
    const pct = f.total_pages ? Math.round((f.done_pages / f.total_pages) * 100) : (f.state === 'done' ? 100 : 0);
    const li = document.createElement('li');
    li.innerHTML = `<div class="pmeta"><span>${esc(f.name)}</span><span>${f.state === 'done'
      ? `${f.pages} 页 · ${f.boxes} 行 · ${f.elapse}s`
      : esc(f.message || '等待中')}</span></div>
      <div class="bar"><i style="width:${pct}%"></i></div>`;
    list.appendChild(li);
  });
  renderFiles();
}

/* ------------------------------------------------------------------- 结果 */
function renderTabs() {
  const tabs = $('#tabs');
  tabs.innerHTML = '';
  state.job.files.forEach((f, i) => {
    if (f.state !== 'done') return;
    const b = document.createElement('button');
    b.className = 'tab' + (i === state.current ? ' active' : '');
    b.textContent = f.name;
    b.onclick = () => openFile(i);
    tabs.appendChild(b);
  });
}

async function openFile(index) {
  state.current = index;
  state.page = 0;
  renderTabs();
  const resp = await fetch(`/api/jobs/${state.jobId}/files/${index}/text`);
  if (!resp.ok) { toast('读取结果失败'); return; }
  const data = await resp.json();
  state.pages = data.pages;
  state.outputs = state.job.files[index].outputs || [];
  renderDownloads();
  await openPage(0);
}

async function openPage(pageIndex) {
  state.page = pageIndex;
  const fi = state.current;
  const url = `/api/jobs/${state.jobId}/files/${fi}/pages/${pageIndex}/preview.jpg`;
  $('#page-img').src = url;
  $('#page-label').textContent = `${pageIndex + 1} / ${state.pages.length || 1}`;
  $('#prev-page').disabled = pageIndex <= 0;
  $('#next-page').disabled = pageIndex >= state.pages.length - 1;
  $('#text-area').value = (state.pages[pageIndex] || {}).text || '';

  const boxesResp = await fetch(`/api/jobs/${state.jobId}/files/${fi}/pages/${pageIndex}/boxes.json`);
  if (!boxesResp.ok) return;
  const data = await boxesResp.json();
  state.boxes = data.boxes;
  state.pageW = data.width;
  state.pageH = data.height;
  drawOverlay();
  if (state.outputs.length && state.pages.length > 1) renderDownloads();  // 多页时 SVG 下载链接跟随当前页
}

function drawOverlay() {
  const layer = $('#text-layer');
  const img = $('#page-img');
  const scale = img.clientWidth / (state.pageW || 1);
  layer.innerHTML = '';
  layer.classList.toggle('show', $('#show-boxes').checked);
  document.body.classList.toggle('no-boxes', !$('#show-boxes').checked);
  const markLow = $('#show-low').checked;

  state.boxes.forEach((b) => {
    const xs = b.box.map((p) => p[0]);
    const ys = b.box.map((p) => p[1]);
    const x0 = Math.min(...xs), x1 = Math.max(...xs);
    const y0 = Math.min(...ys), y1 = Math.max(...ys);
    const span = document.createElement('span');
    span.textContent = b.text;
    span.style.left = (x0 * scale) + 'px';
    span.style.top = (y0 * scale) + 'px';
    span.style.width = (Math.max(1, (x1 - x0) * scale)) + 'px';
    span.style.height = (Math.max(1, (y1 - y0) * scale)) + 'px';
    span.style.fontSize = (Math.max(4, (y1 - y0) * scale * 0.84)) + 'px';
    span.title = `置信度 ${(b.score * 100).toFixed(1)}%`;
    if (markLow && b.score < 0.75) span.classList.add('low');
    layer.appendChild(span);
  });
}

function renderDownloads() {
  const box = $('#downloads');
  const labels = {
    pdf: ['双层 PDF', '图像+隐形文字层，可搜索可复制'],
    svg: ['SVG 图片', '文字可选中复制'],
    html: ['HTML 图片', '文字可选中复制'],
    txt: ['TXT', '纯文本'],
    md: ['Markdown', '分段文本'],
    json: ['JSON', '含坐标与置信度'],
    xlsx: ['Excel 表格', '识别到的表格，保留合并单元格'],
  };
  const multiPage = state.pages.length > 1;
  box.innerHTML = '';
  state.outputs.forEach((fmt) => {
    const a = document.createElement('a');
    a.className = 'dl';
    // 多页文档的 SVG 是逐页文件（ocr_p1.svg / ocr_p2.svg …），下载当前看到的那一页
    const pageQuery = (fmt === 'svg' && multiPage) ? `?page=${state.page + 1}` : '';
    a.href = `/api/jobs/${state.jobId}/files/${state.current}/download/${fmt}${pageQuery}`;
    let [name, desc] = labels[fmt] || [fmt.toUpperCase(), ''];
    if (fmt === 'svg' && multiPage) name = `SVG 图片（第 ${state.page + 1} 页）`;
    a.innerHTML = `<b>${esc(name)}</b> <span class="fmt">${esc(fmt)}</span>`;
    a.title = desc;
    box.appendChild(a);
  });
  if (state.outputs.length > 1) {
    const zip = document.createElement('a');
    zip.className = 'dl';
    zip.href = `/api/jobs/${state.jobId}/zip`;
    zip.innerHTML = '<b>全部打包下载</b> <span class="fmt">zip</span>';
    box.appendChild(zip);
  }
}

/* ------------------------------------------------------------- 截图监听 */
const watchState = { running: false, timer: null, lastJob: null };

function watchSource() {
  const el = $('input[name="watch-source"]:checked');
  return el ? el.value : 'clipboard';
}

function renderWatch(status) {
  watchState.running = !!status.running;
  $('#watch-badge').textContent = status.running ? '开' : '关';
  $('#watch-toggle').textContent = status.running ? '停止监听' : '开始监听';
  $('#watch-dir').disabled = watchSource() !== 'dir';
  if (status.error) {
    $('#watch-status').textContent = '出错：' + status.error.slice(0, 80);
  } else if (status.running) {
    const where = status.source === 'dir' ? status.path : '剪贴板';
    $('#watch-status').textContent = `监听中 · ${where} · 已识别 ${status.count} 张`;
  } else {
    $('#watch-status').textContent = '未开启';
  }
}

async function pollWatch() {
  clearTimeout(watchState.timer);
  watchState.timer = setTimeout(async () => {
    try {
      const resp = await fetch('/api/watch');
      const status = await resp.json();
      renderWatch(status);
      if (status.latest_job && status.latest_job !== watchState.lastJob) {
        watchState.lastJob = status.latest_job;
        await loadJob(status.latest_job);
      }
      if (status.running) pollWatch();
    } catch (err) {
      $('#watch-status').textContent = '状态查询失败';
    }
  }, 1200);
}

async function loadJob(jobId) {
  state.jobId = jobId;
  try {
    const resp = await fetch(`/api/jobs/${jobId}`);
    if (!resp.ok) return;
    state.job = await resp.json();
    $('#progress-panel').classList.add('hidden');
    $('#empty').classList.add('hidden');
    $('#result').classList.remove('hidden');
    const idx = state.job.files.findIndex((f) => f.state === 'done');
    if (idx >= 0) {
      await openFile(idx);
      toast('新截图已识别');
    } else {
      toast('新截图识别失败');
    }
  } catch (err) {
    toast('载入失败：' + err.message);
  }
}

async function toggleWatch() {
  if (watchState.running) {
    await fetch('/api/watch', { method: 'DELETE' });
    renderWatch({ running: false, count: 0 });
    return;
  }
  const body = {
    source: watchSource(),
    path: $('#watch-dir').value.trim(),
    mode: $('#mode').value,
    dpi: $('#dpi').value,
    model: $('#model').value,
    upscale: $('#upscale').value,
    lang: $('#lang').value,
    keep_original: $('#keep-original') ? $('#keep-original').checked : true,
  };
  if (body.source === 'dir' && !body.path) { toast('请先填写要监听的文件夹路径'); return; }
  const resp = await fetch('/api/watch', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || data.ok === false) {
    toast('开启失败：' + (data.message || data.detail || resp.status));
    return;
  }
  toast(body.source === 'dir' ? '已开始监听文件夹' : '已开始监听剪贴板');
  pollWatch();
}

/* --------------------------------------------------------------- 事件绑定 */
function bind() {
  $('#pick').onclick = () => $('#file-input').click();
  $('#file-input').onchange = (e) => { addFiles(e.target.files); e.target.value = ''; };
  $('#start').onclick = start;
  $('#clear-files').onclick = () => { state.files = []; renderFiles(); };
  $('#reset-settings').onclick = () => { localStorage.removeItem('ocrstudio.settings'); location.reload(); };

  const dz = $('#dropzone');
  ['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => {
    e.preventDefault(); dz.classList.add('hot');
  }));
  ['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, (e) => {
    e.preventDefault(); dz.classList.remove('hot');
  }));
  dz.addEventListener('drop', (e) => {
    // 阻止冒泡：否则同一次 drop 还会触发下面 document 上的监听，一个文件被加两遍
    e.preventDefault();
    e.stopPropagation();
    if (e.dataTransfer && e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  });
  document.addEventListener('dragover', (e) => e.preventDefault());
  document.addEventListener('drop', (e) => {
    const handled = e.defaultPrevented;   // dropzone 已处理过（drop 事件冒泡上来时，防止重复添加）
    e.preventDefault();
    if (handled) return;
    if (e.dataTransfer && e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  });

  document.addEventListener('paste', (e) => {
    const items = Array.from(e.clipboardData?.items || []);
    const imgs = items.filter((it) => it.type.startsWith('image/')).map((it) => it.getAsFile());
    if (imgs.length) {
      imgs.forEach((f, i) => {
        const ext = (f.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
        addFiles([new File([f], `粘贴图片-${Date.now()}-${i}.${ext}`, { type: f.type })]);
      });
      toast('已添加粘贴的截图');
    }
  });

  $('#prev-page').onclick = () => openPage(Math.max(0, state.page - 1));
  $('#next-page').onclick = () => openPage(Math.min(state.pages.length - 1, state.page + 1));
  $('#show-boxes').onchange = drawOverlay;
  $('#show-low').onchange = drawOverlay;

  window.addEventListener('resize', () => { if (state.boxes.length) drawOverlay(); });
  $('#page-img').addEventListener('load', () => { if (state.boxes.length) drawOverlay(); });

  $('#copy-page').onclick = async () => {
    const text = (state.pages[state.page] || {}).text || '';
    await navigator.clipboard.writeText(text);
    toast(`已复制本页 ${text.length} 字`);
  };

  $('#copy-all').onclick = async () => {
    const text = state.pages.map((p) => p.text).join('\n\n');
    await navigator.clipboard.writeText(text);
    toast(`已复制全文 ${text.length} 字`);
  };

  $('#watch-toggle').onclick = toggleWatch;
  $$('input[name="watch-source"]').forEach((el) => el.addEventListener('change', () => {
    $('#watch-dir').disabled = watchSource() !== 'dir';
  }));

  SETTING_IDS.forEach((id) => $('#' + id).addEventListener('change', saveSettings));
  $$('[data-format]').forEach((el) => el.addEventListener('change', saveSettings));

  document.addEventListener('keydown', (e) => {
    // 焦点在输入框/文本框里时，左右键留给光标移动，不翻页
    const target = e.target;
    if (target && (target.closest('input, textarea, select, [contenteditable="true"]'))) return;
    if (e.key === 'ArrowLeft' && state.pages.length) openPage(Math.max(0, state.page - 1));
    if (e.key === 'ArrowRight' && state.pages.length) openPage(Math.min(state.pages.length - 1, state.page + 1));
  });
}

loadSettings();
bind();
renderFiles();
fetch('/api/watch').then((r) => r.json()).then((s) => { renderWatch(s); if (s.running) pollWatch(); })
  .catch(() => {});

// 把"自动"档换成带本机探测结果的说明（4 核 / 8GB 这类信息只在本机算，不出网）
fetch('/api/health').then((r) => r.json()).then((h) => {
  const opt = $('#workers')?.querySelector('option[value="0"]');
  if (opt && h.auto_workers) opt.textContent = `自动（${h.cpu_count} 核 → ${h.auto_workers} 并发）`;
}).catch(() => {});

// 暴露少量内部状态，便于脚本化调试/自动化测试（不影响正常使用）
window.OCRS = { state, openFile, renderFiles, openPage };