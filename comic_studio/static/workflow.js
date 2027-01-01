const currentProject = document.body.dataset.project
const shelf = document.querySelector('#shelf')
if (shelf) {
  const error = document.querySelector('#shelf-error')
  let busy = false
  async function changeProject(url, body, method = 'POST') {
    if (busy) return
    busy = true
    shelf.inert = true
    error.textContent = ''
    try {
      const response = await fetch(url, {method, body, headers: {'X-CSRF-Token': shelf.dataset.token}})
      const result = await response.json()
      if (!response.ok) throw Error(result.error)
      location.assign(method === 'DELETE' ? '/?tab=shelf' : '/?tab=project')
    } catch (failure) {
      error.textContent = failure.message || '操作失败，请刷新后重试。'
      shelf.inert = false
      busy = false
    }
  }
  document.querySelector('#new-project').onsubmit = event => {
    event.preventDefault()
    changeProject('/api/projects', new FormData(event.target))
  }
  shelf.querySelector('#new-project button').disabled = false
  for (const card of shelf.querySelectorAll('.book')) {
    const project_id = card.dataset.id
    card.querySelector('.open-book').onclick = () =>
      changeProject('/api/projects/switch', new URLSearchParams({project_id}))
    card.querySelector('.remove-book').onclick = () => {
      const title = card.querySelector('.book-title').textContent
      if (prompt('删除《' + title + '》会将作品和专属输出移入本地回收目录。请输入完整作品名确认。') === title)
        changeProject('/api/projects/' + project_id, undefined, 'DELETE')
    }
  }
}

const focusPreset = document.querySelector('#focus-preset')
if (focusPreset) {
  const field = focusPreset.form.elements.namedItem('focus')
  focusPreset.addEventListener('change', () => {
    field.value = focusPreset.value
  })
  field.addEventListener('input', () => {
    focusPreset.selectedIndex = 0
  })
}

const tone = document.querySelector('#tone')
if (tone) {
  const select = tone.elements.tone_level
  let saved = select.value
  const note = document.querySelector('#tone-note')
  select.onchange = () => tone.requestSubmit()
  tone.onsubmit = async event => {
    event.preventDefault()
    const body = new FormData(tone)
    select.disabled = true
    tone.querySelector('button').disabled = true
    try {
      const response = await fetch(tone.action, {method: 'POST', body, headers: {Accept:'application/json'}})
      if (!response.ok) throw Error()
      saved = select.value
      note.textContent = '已保存，从下一次生成开始生效。'
    } catch {
      select.value = saved
      note.textContent = '档位未保存，请等待当前任务完成后重试。'
    } finally {
      select.disabled = false
      tone.querySelector('button').disabled = false
    }
  }
}

const picker = document.querySelector('#chapter-picker')
const hint = document.querySelector('#chapter-hint')
const queue = document.querySelector('#queue')
let switching = false
function setChapterLock(running) {
  if (!picker || switching) return
  if (picker.disabled !== running) {
    picker.disabled = running
    hint.textContent = running ? 'GPU 绘制中，队列结束后可以切换。' : '切换会恢复已保存的进度。'
  }
}
if (picker) {
  picker.onchange = async () => {
    if (dirty.size && !confirm('当前页面有未保存的修改，放弃并切换章节吗？')) {
      picker.value = picker.dataset.active
      return
    }
    switching = true
    picker.disabled = true
    try {
      const response = await fetch('/api/comic/switch', {
        method: 'POST',
        body: new URLSearchParams({project_id: currentProject, chapter_key: picker.value, token: picker.dataset.token})
      })
      const data = await response.json()
      if (!response.ok) throw Error(data.error)
      dirty.clear()
      location.replace('/?tab=' + (queue ? 'render' : 'board'))
    } catch (error) {
      switching = false
      picker.value = picker.dataset.active
      picker.disabled = false
      hint.textContent = error.message || '切换失败，请刷新后重试。'
    }
  }
  if (!queue && picker.disabled) {
    const check = async () => {
      try { setChapterLock((await (await fetch('/api/render/status')).json()).running) }
      catch { hint.textContent = '正在重新获取队列进度…' }
      finally { if (picker.disabled && !switching) setTimeout(check, 1200) }
    }
    check()
  }
}
const chapterProgress = document.querySelector('#chapter-progress')
if (chapterProgress) {
  const updateProgress = async () => {
    if (document.hidden) return
    try {
      const data = await (await fetch('/api/comic/chapters')).json()
      if (data.project_id !== currentProject) return
      const active = data.chapters.find(c=>c.chapter_key===data.active_chapter_key)
      document.querySelector('#progress-title').textContent =
        (active.chapter_num ? '第'+active.chapter_num+'章' : '草稿')+'《'+active.title+'》'
      chapterProgress.querySelectorAll('[data-progress]').forEach(
        el=>el.textContent=active[el.dataset.progress])
    } catch { /* Keep the last saved summary while disconnected. */ }
  }
  setInterval(updateProgress, 3000)
  document.addEventListener('visibilitychange',updateProgress)
}
if (queue) {
  const cancel = queue.querySelector('#cancel')
  const errorBox = queue.querySelector('#queue-error')
  const progress = queue.querySelector('progress')
  const title = queue.querySelector('#queue-title')
  const active = '.thumb[aria-pressed=true]'
  function preview(shot, thumb) {
    if (!thumb) return
    shot.querySelectorAll('.thumb').forEach(t => t.setAttribute('aria-pressed', String(t === thumb)))
    const view = shot.querySelector('.view')
    const url = new URL(thumb.querySelector('img').src)
    url.searchParams.delete('thumb')
    if (view.href !== url.href) {
      view.href = url.href
      view.querySelector('img').src = url.href
    }
    shot.querySelector('.info').textContent = thumb.dataset.info
    shot.querySelectorAll('[name=version_id]').forEach(input => input.value = thumb.dataset.version)
    shot.querySelector('.lock-seed').disabled = !/^\d+$/.test(thumb.dataset.seed)
    shot.querySelector('[name=img2img]').disabled = false
  }
  document.querySelectorAll('.shot').forEach(shot => {
    preview(shot,shot.querySelector(active))
    shot.addEventListener('click', event => {
      const thumb = event.target.closest('.thumb')
      if (thumb) preview(shot, thumb)
      if (event.target.closest('.lock-seed')) {
        shot.querySelector('[name=seed]').value = shot.querySelector(active).dataset.seed
      }
    })
  })

  cancel.onclick = async () => {
    cancel.disabled = true
    try {
      const response = await fetch('/api/render/cancel',{method:'POST',body:new URLSearchParams({token:queue.dataset.token,project_id:currentProject,chapter_key:picker.dataset.active})})
      if (!response.ok) throw Error()
    } catch {
      cancel.disabled = false
      errorBox.textContent = '取消请求未送达，请重试。'
    }
  }
  let last = ''
  let wasRunning = queue.dataset.running === '1'
  async function refresh(results, finished) {
    if (!finished && results.length === 0) return
    const response = await fetch('/?tab=render')
    if (!response.ok) throw Error()
    const page = new DOMParser().parseFromString(await response.text(),'text/html')
    if (page.body.dataset.project !== currentProject) return
    const updatedPicker = page.querySelector('#chapter-picker')
    if (updatedPicker?.dataset.active !== picker.dataset.active) return
    picker.replaceChildren(...updatedPicker.children)
    picker.value = picker.dataset.active
    for (const result of results) {
      const id = 'panel-' + result.panel
      const shot = document.getElementById(id)
      const updated = page.getElementById(id)
      if (!shot || !updated || result.error) continue
      const strip = updated.querySelector('.versions')
      if (strip.querySelector(active)?.dataset.version !== shot.querySelector('.thumb:last-child')?.dataset.version) {
        shot.querySelector('.versions').replaceWith(strip)
        preview(shot,shot.querySelector(active))
      }
    }
    if (finished) {
      document.querySelector('#output').replaceWith(page.querySelector('#output'))
      document.querySelector('select[name=panel]').replaceWith(page.querySelector('select[name=panel]'))
    }
  }
  async function poll() {
    try {
      const response = await fetch('/api/render/status')
      if (!response.ok) throw Error()
      const s = await response.json()
      if (s.project_id && s.project_id !== currentProject) return
      if (s.chapter_key && s.chapter_key !== picker.dataset.active) {
        setChapterLock(s.running)
        if (s.running) setTimeout(poll,1000)
        return
      }
      const key = s.task_id + ':' + s.completed
      if ((s.running && last !== key) || (!s.running && wasRunning)) {
        await refresh(s.results,!s.running)
      }
      setChapterLock(s.running)
      const phase = s.running ? (s.cancelled ? '正在取消' : '绘制中') :
        s.cancelled ? '已取消剩余任务' : s.errors.length ? '任务结束，有错误' : s.total ? '绘制完成' : '队列空闲'
      title.textContent = phase + '　' + s.completed + ' / ' + s.total +
        (s.current_panel ? '　第 ' + s.current_panel + ' 格 · ' + s.elapsed + ' 秒' : '')
      progress.max = s.total || 1
      progress.value = s.completed
      errorBox.textContent = s.errors.join('\n')
      if (s.results.length) queue.querySelector('#times').textContent =
        s.results.map(r=> '第 '+r.panel+' 格 '+r.seconds+' 秒'+(r.error?'（失败）':'')).join('　')
      cancel.hidden = !s.running
      cancel.disabled = s.cancelled
      document.querySelectorAll('section form').forEach(form=>form.inert = s.running)
      last = key
      wasRunning = s.running
      if (s.running) setTimeout(poll, 750)
    } catch {
      errorBox.textContent = '暂时无法获取进度，正在重试…'
      setTimeout(poll,2000)
    }
  }
  poll()
}

for (const card of document.querySelectorAll('.archive-card')) {
  const form = card.querySelector('.chapter-form')
  const edit = card.querySelector('.chapter-edit')
  const note = card.querySelector('.chapter-note')
  const endpoint = '/api/chapters/' + card.dataset.number
  function showEditor(open) {
    form.hidden = !open
    edit.disabled = open
    edit.setAttribute('aria-expanded', String(open))
    if (open) {
      card.querySelector('details').open = false
      form.elements.title.focus()
    }
  }
  function message(text, failed = false) {
    note.classList.toggle('error', failed)
    note.textContent = text
  }
  async function requestChapter(method, fields = {}) {
    const response = await fetch(endpoint + (method === 'POST' ? '/resummarize' : ''), {
      method,
      headers: {'Content-Type':'application/json', 'X-CSRF-Token':card.dataset.token},
      body: JSON.stringify({project_id:currentProject, ...fields})
    })
    const data = await response.json()
    if (!response.ok) throw Error(data.error)
    return data
  }
  function sync(data) {
    card.querySelector('summary span').textContent = data.title
    for (const key of ['title', 'text', 'summary']) {
      const input = form.elements.namedItem(key)
      input.defaultValue = input.value = data[key]
      if (key !== 'title') card.querySelector('[data-read=' + key + ']').textContent = data[key]
    }
    dirty.delete(form)
  }
  edit.onclick = () => {
    message('')
    showEditor(true)
  }
  card.querySelector('.chapter-cancel').onclick = () => {
    form.reset()
    dirty.delete(form)
    message('')
    showEditor(false)
  }
  form.onsubmit = async event => {
    event.preventDefault()
    const regenerate = event.submitter?.value === 'summarize'
    const changes = {}
    for (const input of form.querySelectorAll('[name]')) {
      if (regenerate && input.name === 'summary' && !input.value.trim()) continue
      if (input.value !== input.defaultValue) changes[input.name] = input.value
    }
    card.inert = true
    try {
      if (Object.keys(changes).length) {
        message('正在保存…')
        sync(await requestChapter('PUT', changes))
      }
      if (regenerate) {
        message('正文已保存，正在生成摘要…')
        sync(await requestChapter('POST'))
        message('新摘要已保存。')
      } else {
        dirty.delete(form)
        showEditor(false)
        message('章节已保存。')
      }
    } catch (err) {
      message(err.message, true)
    } finally {
      card.inert = false
    }
  }
  card.querySelector('.chapter-delete').onclick = async () => {
    const title = card.querySelector('summary').textContent
    if (!confirm('确定删除「' + title + '」？将同时清理该章关联的漫画分镜记录。原图和章节备份会保留。')) return
    card.inert = true
    try {
      await requestChapter('DELETE')
      dirty.delete(form)
      card.remove()
      if (!document.querySelector('.archive-card')) document.querySelector('#archive-title').remove()
    } catch (err) {
      message(err.message, true)
      card.inert = false
    }
  }
}

const trash = document.querySelector('#trash')
if (trash) {
  trash.addEventListener('click', async event => {
    const button = event.target.closest('button[data-id],button[data-clear]')
    if (!button || button.disabled || trash.inert) return
    const {kind, id} = button.dataset
    const clear = button.hasAttribute('data-clear')
    const purge = button.classList.contains('purge')
    const title = clear ? '' : button.closest('.recycle-row').querySelector('h3')?.textContent || id
    const body = {project_id:currentProject || null}
    let url = clear ? '/api/trash' : '/api/trash/' + kind + '/' + encodeURIComponent(id)
    if (purge) {
      const scope = clear ? trash.querySelector('.purge-box p').textContent :
        '永久删除「' + title + '」' + (kind === 'projects' ? '及其全部章节和备份' : '及其分镜记录')
      if (!confirm(scope + '。将清理不再使用的专属图片，操作不可撤销。确定继续？')) return
      const required = clear ? '清空回收站' : '永久删除'
      const answer = prompt('再次确认，请输入「' + required + '」')
      if (answer !== required) return
      body.confirmation = answer
      body.revision = trash.dataset.revision
    } else {
      if (!confirm('确认恢复「' + title + '」？')) return
      url += '/restore'
    }
    trash.inert = true
    try {
      const response = await fetch(url, {
        method: purge ? 'DELETE' : 'POST',
        headers: {'Content-Type':'application/json', 'X-CSRF-Token':trash.dataset.token},
        body: JSON.stringify(body)
      })
      const result = await response.json()
      if (!response.ok) throw Error(result.error)
      alert(purge ? '已永久删除 ' + result.deleted + ' 项，清理 ' + result.removed_images +
        ' 张图片，保留 ' + result.retained_images + ' 张受保护图片。' : result.message)
      location.reload()
    } catch (error) {
      alert(error.message || '操作失败，请刷新后重试。')
      trash.inert = false
    }
  })
}
