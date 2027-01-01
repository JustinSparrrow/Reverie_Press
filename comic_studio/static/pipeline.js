(() => {
  'use strict';

  const STAGES = [
    { key: 'plan', label: '策划' },
    { key: 'script', label: '编剧' },
    { key: 'board', label: '导演分镜' },
    { key: 'compile', label: '标签编译' },
    { key: 'render', label: 'GPU绘图' },
  ];
  const STAGE_LABEL = Object.fromEntries(STAGES.map(s => [s.key, s.label]));
  STAGE_LABEL.archive = '摘要归档';

  const ASYNC_RE = /\/run\/(plan|script|board|compile|render|archive)$/;
  const STATUS_TEXT = {
    idle: '待命',
    queued: '排队中',
    running: '运行中',
    done: '已完成',
    error: '报错',
    cancelled: '已取消',
    pending: '等待',
  };

  const body = document.body;
  const projectId = body.dataset.project || '';
  const chapterKey = body.dataset.chapter || '';
  const csrfToken = body.dataset.token || '';

  const bar = document.getElementById('pipeline-bar');
  const drawer = document.getElementById('inspector-drawer');
  if (!bar || !drawer) return;

  const globalStopBtn = document.getElementById('pipeline-stop-all');
  const dTitle = document.getElementById('drawer-title');
  const dBadge = document.getElementById('drawer-badge');
  const dModel = document.getElementById('drawer-model');
  const dElapsed = document.getElementById('drawer-elapsed');
  const dStopBtn = document.getElementById('drawer-stop');
  const dCopyBtn = document.getElementById('drawer-copy');
  const dCloseBtn = document.getElementById('drawer-close');
  const dError = document.getElementById('drawer-error');
  const dReasoningWrap = document.getElementById('drawer-reasoning-wrap');
  const dReasoningSummary = document.getElementById('drawer-reasoning-summary');
  const dReasoning = document.getElementById('drawer-reasoning');
  const dOutputWrap = document.getElementById('drawer-output-wrap');
  const dOutput = document.getElementById('drawer-output');
  const dItems = document.getElementById('drawer-items');
  const dPromptWrap = document.getElementById('drawer-prompt-wrap');
  const dPromptSys = document.getElementById('drawer-prompt-sys');
  const dPromptUser = document.getElementById('drawer-prompt-user');
  const dEmpty = document.getElementById('drawer-empty');
  const toastEl = document.getElementById('pipeline-toast');

  // State keyed by stage name
  const stageJobs = {};
  const sources = {}; // job_id -> EventSource
  const liveSubmitted = new Set(); // job_ids started from this page session
  let selectedStage = null;
  let userScrolledUp = false;
  let toastTimer = null;

  function showToast(msg, kind = 'info') {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.dataset.kind = kind;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, 4200);
  }

  function shortModel(name) {
    if (!name) return '';
    return name
      .replace(/^obliteratus-/, '')
      .replace(/-unrestricted$/, '')
      .replace(/-1214$/, '');
  }

  function fmtElapsed(job) {
    if (!job || !job.started_at) return '';
    const end = job.finished_at || (Date.now() / 1000);
    const sec = Math.max(0, end - job.started_at);
    return sec < 60 ? sec.toFixed(1) + 's' : Math.floor(sec / 60) + 'm ' + Math.round(sec % 60) + 's';
  }

  function isActive(job) {
    return !!job && (job.status === 'queued' || job.status === 'running');
  }

  function itemProgress(job) {
    if (!job || !Array.isArray(job.items) || !job.items.length) return '';
    const done = job.items.filter(it => it.status === 'done' || it.status === 'error').length;
    return `${done}/${job.items.length}`;
  }

  function getActiveJob() {
    for (const st of STAGES) {
      const j = stageJobs[st.key];
      if (isActive(j)) return j;
    }
    if (isActive(stageJobs.archive)) return stageJobs.archive;
    return null;
  }

  function renderBar() {
    let anyActive = false;
    for (const st of STAGES) {
      const node = bar.querySelector(`[data-stage="${st.key}"]`);
      if (!node) continue;
      const job = stageJobs[st.key];
      const status = job ? job.status : 'idle';
      if (status === 'queued' || status === 'running') anyActive = true;
      node.dataset.status = status;
      node.classList.toggle('selected', selectedStage === st.key && !drawer.hidden);

      const meta = node.querySelector('.p-meta');
      if (meta) {
        if (!job) {
          meta.textContent = '待命';
        } else if (status === 'running' || status === 'queued') {
          const parts = [];
          const prog = itemProgress(job);
          if (prog) parts.push(prog);
          const el = fmtElapsed(job);
          if (el) parts.push(el);
          const sm = shortModel(job.model);
          if (sm) parts.push(sm);
          meta.textContent = parts.join(' · ') || '启动中…';
        } else if (status === 'done') {
          const prog = itemProgress(job);
          const el = fmtElapsed(job);
          meta.textContent = [prog, el || '完成'].filter(Boolean).join(' · ');
        } else if (status === 'cancelled') {
          meta.textContent = '已取消';
        } else if (status === 'error') {
          meta.textContent = '失败';
        } else {
          meta.textContent = STATUS_TEXT[status] || status;
        }
      }
    }
    if (globalStopBtn) {
      globalStopBtn.hidden = !anyActive;
    }
  }

  function scrollToBottomIfNeeded(el) {
    if (!userScrolledUp && el) {
      el.scrollTop = el.scrollHeight;
    }
  }

  const drawerBody = drawer.querySelector('.drawer-body');
  if (drawerBody) {
    drawerBody.addEventListener('scroll', () => {
      const dist = drawerBody.scrollHeight - drawerBody.scrollTop - drawerBody.clientHeight;
      userScrolledUp = dist > 60;
    });
  }

  function renderItemsList(job) {
    if (!dItems) return;
    const items = Array.isArray(job.items) ? job.items : [];
    if (!items.length) {
      dItems.hidden = true;
      dItems.replaceChildren();
      return;
    }
    dItems.hidden = false;
    const frag = document.createDocumentFragment();
    for (const it of items) {
      const row = document.createElement('div');
      row.className = 'drawer-item';
      row.dataset.status = it.status || 'pending';

      const head = document.createElement('div');
      head.className = 'drawer-item-head';

      const title = document.createElement('span');
      title.className = 'drawer-item-title';
      const rawTitle = (it.title || '').trim();
      const dupRe = new RegExp(`^第\\s*${it.id}\\s*[格张]$`);
      title.textContent = rawTitle && !dupRe.test(rawTitle) ? `第 ${it.id} 格 · ${rawTitle}` : `第 ${it.id} 格`;

      const badge = document.createElement('span');
      badge.className = 'item-badge';
      badge.dataset.status = it.status || 'pending';
      badge.textContent = STATUS_TEXT[it.status] || it.status || '等待';

      head.append(title, badge);
      row.appendChild(head);

      if (it.output) {
        if (/^(\/image\/|https?:\/\/)/i.test(it.output)) {
          const img = document.createElement('img');
          img.className = 'drawer-item-thumb';
          img.src = it.output;
          img.alt = `第 ${it.id} 格成片缩略图`;
          img.loading = 'lazy';
          row.appendChild(img);
        } else {
          const out = document.createElement('pre');
          out.className = 'drawer-item-output';
          out.textContent = it.output;
          row.appendChild(out);
        }
      }

      if (it.error) {
        const err = document.createElement('div');
        err.className = 'drawer-item-error';
        err.textContent = it.error;
        row.appendChild(err);

        if (job.stage === 'compile' && it.status === 'error') {
          const retryBtn = document.createElement('button');
          retryBtn.type = 'button';
          retryBtn.className = 'item-retry-btn';
          retryBtn.textContent = '重试此格';
          retryBtn.onclick = () => retryItem(job.job_id, it.id, retryBtn);
          row.appendChild(retryBtn);
        }
      }

      frag.appendChild(row);
    }
    dItems.replaceChildren(frag);
  }

  function renderDrawer() {
    if (drawer.hidden || !selectedStage) return;
    const job = stageJobs[selectedStage];
    const label = STAGE_LABEL[selectedStage] || selectedStage;
    dTitle.textContent = label;

    if (!job) {
      dBadge.textContent = '待命';
      dBadge.dataset.status = 'idle';
      dModel.textContent = '—';
      dElapsed.textContent = '';
      dStopBtn.hidden = true;
      dCopyBtn.hidden = true;
      dError.hidden = true;
      dReasoningWrap.hidden = true;
      dOutputWrap.hidden = true;
      dItems.hidden = true;
      dPromptWrap.hidden = true;
      dEmpty.hidden = false;
      return;
    }

    dEmpty.hidden = true;
    dBadge.textContent = STATUS_TEXT[job.status] || job.status;
    dBadge.dataset.status = job.status;
    dModel.textContent = job.model || '默认模型';
    dElapsed.textContent = fmtElapsed(job);
    dStopBtn.hidden = !isActive(job);
    dCopyBtn.hidden = false;

    if (job.error) {
      dError.textContent = job.error;
      dError.hidden = false;
    } else {
      dError.hidden = true;
      dError.textContent = '';
    }

    const rText = job.reasoning_text || '';
    if (rText) {
      dReasoningWrap.hidden = false;
      const statusHint = isActive(job) ? `思考中... ${rText.length} 字` : `已完成 · ${rText.length} 字`;
      dReasoningSummary.textContent = `思考过程（${statusHint}）`;
      dReasoning.textContent = rText;
    } else {
      dReasoningWrap.hidden = true;
      dReasoning.textContent = '';
    }

    const hasItems = Array.isArray(job.items) && job.items.length > 0;
    if (hasItems) {
      dOutputWrap.hidden = true;
      renderItemsList(job);
    } else {
      dItems.hidden = true;
      dOutputWrap.hidden = false;
      const oText = job.output_text || '';
      dOutput.textContent = oText || (isActive(job) ? '正在等待模型输出…' : '（无文本输出）');
      dOutput.classList.toggle('streaming', isActive(job));
    }

    if (job.prompt_system || job.prompt_user) {
      dPromptWrap.hidden = false;
      dPromptSys.textContent = job.prompt_system || '（空）';
      dPromptUser.textContent = job.prompt_user || '（空）';
    } else {
      dPromptWrap.hidden = true;
    }

    scrollToBottomIfNeeded(drawerBody);
  }

  function openDrawer(stage) {
    selectedStage = stage;
    userScrolledUp = false;
    drawer.hidden = false;
    drawer.setAttribute('aria-hidden', 'false');
    renderBar();
    renderDrawer();
  }

  function closeDrawer() {
    drawer.hidden = true;
    drawer.setAttribute('aria-hidden', 'true');
    renderBar();
  }

  function closeSource(jobId) {
    const es = sources[jobId];
    if (es) {
      es.close();
      delete sources[jobId];
    }
  }

  function applySnapshot(snap) {
    if (!snap || !snap.stage) return;
    stageJobs[snap.stage] = { ...snap };
    renderBar();
    if (!drawer.hidden && selectedStage === snap.stage) renderDrawer();
  }

  function subscribeJob(jobId, stageHint) {
    if (!jobId || sources[jobId]) return;
    const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/stream`);
    sources[jobId] = es;

    es.addEventListener('snapshot', e => {
      try {
        const snap = JSON.parse(e.data);
        applySnapshot(snap);
        if (snap.status === 'done' || snap.status === 'error' || snap.status === 'cancelled') {
          closeSource(jobId);
        }
      } catch { /* ignore malformed snapshot */ }
    });

    es.addEventListener('token', e => {
      try {
        const data = JSON.parse(e.data);
        const st = stageHint || Object.keys(stageJobs).find(k => stageJobs[k]?.job_id === data.job_id);
        const job = st ? stageJobs[st] : null;
        if (!job) return;
        if (data.channel === 'reasoning') {
          job.reasoning_text = (job.reasoning_text || '') + data.text;
        } else {
          job.output_text = (job.output_text || '') + data.text;
        }
        if (!drawer.hidden && selectedStage === st) {
          if (data.channel === 'reasoning') {
            dReasoningWrap.hidden = false;
            dReasoningSummary.textContent = `思考过程（思考中... ${job.reasoning_text.length} 字）`;
            dReasoning.textContent = job.reasoning_text;
          } else {
            dOutputWrap.hidden = false;
            dOutput.textContent = job.output_text;
            dOutput.classList.add('streaming');
          }
          scrollToBottomIfNeeded(drawerBody);
        }
      } catch { /* ignore */ }
    });

    es.addEventListener('item_update', e => {
      try {
        const data = JSON.parse(e.data);
        const st = stageHint || Object.keys(stageJobs).find(k => stageJobs[k]?.job_id === data.job_id);
        const job = st ? stageJobs[st] : null;
        if (!job) return;
        if (!Array.isArray(job.items)) job.items = [];
        const idx = job.items.findIndex(it => Number(it.id) === Number(data.item.id));
        if (idx >= 0) job.items[idx] = data.item;
        else job.items.push(data.item);
        renderBar();
        if (!drawer.hidden && selectedStage === st) renderItemsList(job);
      } catch { /* ignore */ }
    });

    es.addEventListener('status', e => {
      try {
        const data = JSON.parse(e.data);
        const st = data.stage || stageHint || Object.keys(stageJobs).find(k => stageJobs[k]?.job_id === data.job_id);
        if (!st) return;
        const prev = stageJobs[st] || { job_id: data.job_id, stage: st, reasoning_text: '', output_text: '', items: [] };
        stageJobs[st] = { ...prev, ...data };
        renderBar();
        if (!drawer.hidden && selectedStage === st) renderDrawer();

        if (data.status === 'done' || data.status === 'error' || data.status === 'cancelled') {
          closeSource(jobId);
          const fromSession = liveSubmitted.has(jobId);
          liveSubmitted.delete(jobId);
          if (data.status === 'done') {
            showToast(`${STAGE_LABEL[st] || st}已完成`, 'success');
            if (fromSession && st !== 'render') {
              setTimeout(() => location.reload(), 900);
            } else if (fromSession && st === 'render') {
              setTimeout(() => location.reload(), 900);
            }
          } else if (data.status === 'cancelled') {
            showToast('已中止生成，原数据未受影响', 'warn');
          } else if (data.status === 'error') {
            showToast(`${STAGE_LABEL[st] || st}执行失败，请查看抽屉详情`, 'error');
          }
        }
      } catch { /* ignore */ }
    });

    es.addEventListener('error', () => {
      // EventSource auto-reconnects unless closed on terminal state.
      if (es.readyState === EventSource.CLOSED) {
        delete sources[jobId];
      }
    });
  }

  async function cancelJob(jobId) {
    if (!jobId) return;
    try {
      const resp = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, {
        method: 'POST',
        headers: { 'X-CSRF-Token': csrfToken },
      });
      if (!resp.ok) {
        const d = await resp.json().catch(() => ({}));
        throw new Error(d.error || '停止请求失败');
      }
    } catch (err) {
      showToast(err.message || '停止请求失败', 'error');
    }
  }

  async function retryItem(jobId, panelId, btn) {
    if (btn) btn.disabled = true;
    try {
      const resp = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/retry_item`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
        body: JSON.stringify({ panel_id: panelId }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || '重试失败');
      liveSubmitted.add(data.job_id);
      stageJobs.compile = {
        job_id: data.job_id,
        stage: 'compile',
        status: 'queued',
        started_at: Date.now() / 1000,
        finished_at: null,
        items: [{ id: panelId, status: 'pending', output: '', error: '' }],
        reasoning_text: '',
        output_text: '',
        error: '',
      };
      renderBar();
      openDrawer('compile');
      subscribeJob(data.job_id, 'compile');
    } catch (err) {
      showToast(err.message || '重试失败', 'error');
      if (btn) btn.disabled = false;
    }
  }

  // Click bindings
  bar.querySelectorAll('.p-node').forEach(node => {
    node.addEventListener('click', () => openDrawer(node.dataset.stage));
  });
  dCloseBtn.addEventListener('click', closeDrawer);
  dStopBtn.addEventListener('click', () => {
    const job = selectedStage ? stageJobs[selectedStage] : null;
    if (job && isActive(job)) cancelJob(job.job_id);
  });
  globalStopBtn.addEventListener('click', () => {
    const job = getActiveJob();
    if (job) cancelJob(job.job_id);
  });
  dCopyBtn.addEventListener('click', async () => {
    const job = selectedStage ? stageJobs[selectedStage] : null;
    if (!job) return;
    let text = job.output_text || '';
    if (!text && Array.isArray(job.items) && job.items.length) {
      text = job.items.map(it => `[第 ${it.id} 格] ${it.output || it.error || ''}`).join('\n');
    }
    try {
      await navigator.clipboard.writeText(text);
      showToast('已复制输出内容', 'success');
    } catch {
      showToast('复制失败，请手动选中文本复制', 'warn');
    }
  });

  // Intercept pipeline forms for async submission + SSE
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    const match = (form.action || '').match(ASYNC_RE);
    if (!match) return;

    event.preventDefault();
    const action = match[1];
    const formData = new FormData(form);
    if (event.submitter && event.submitter.name) {
      formData.append(event.submitter.name, event.submitter.value);
    }

    const submitBtn = event.submitter || form.querySelector('button[type="submit"], button:not([type])');
    const origText = submitBtn ? submitBtn.textContent : '';
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = '启动中…';
    }

    try {
      const resp = await fetch(`/api/run/${action}`, {
        method: 'POST',
        body: formData,
        headers: { 'X-CSRF-Token': csrfToken },
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(data.error || `提交失败 (${resp.status})`);

      const { job_id: jobId, stage } = data;
      liveSubmitted.add(jobId);
      stageJobs[stage] = {
        job_id: jobId,
        stage,
        status: 'queued',
        model: '',
        started_at: Date.now() / 1000,
        finished_at: null,
        reasoning_text: '',
        output_text: '',
        error: '',
        items: [],
      };
      renderBar();
      openDrawer(stage);
      subscribeJob(jobId, stage);
    } catch (err) {
      showToast(err.message || '启动任务失败', 'error');
    } finally {
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = origText;
      }
    }
  });

  // Restore running/recent pipeline state on page load (F5 recovery)
  async function restoreCurrent() {
    if (!projectId) {
      renderBar();
      return;
    }
    try {
      const qs = new URLSearchParams({ project_id: projectId });
      if (chapterKey) qs.set('chapter_key', chapterKey);
      const resp = await fetch(`/api/jobs/current?${qs.toString()}`);
      if (!resp.ok) return;
      const data = await resp.json();
      const map = data.stages || {};
      for (const [st, job] of Object.entries(map)) {
        stageJobs[st] = job;
        if (isActive(job)) {
          liveSubmitted.add(job.job_id);
          subscribeJob(job.job_id, st);
        }
      }
      renderBar();
      if (data.active_job_id) {
        const activeStage = Object.keys(map).find(k => map[k]?.job_id === data.active_job_id);
        if (activeStage) {
          selectedStage = activeStage;
          renderBar();
        }
      }
    } catch { /* ignore transient offline errors */ }
  }

  // Live stopwatch tick
  setInterval(() => {
    const active = getActiveJob();
    if (!active) return;
    renderBar();
    if (!drawer.hidden && selectedStage && isActive(stageJobs[selectedStage])) {
      dElapsed.textContent = fmtElapsed(stageJobs[selectedStage]);
    }
  }, 200);

  restoreCurrent();
})();
