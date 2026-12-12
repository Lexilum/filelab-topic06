const upload = document.querySelector('#upload');
const search = document.querySelector('#search');
const feedback = document.querySelector('#feedback');
const listFeedback = document.querySelector('#list-feedback');
const jobView = document.querySelector('#jobs');
const states = {queued: 'В очереди', running: 'Выполняется', succeeded: 'Готово', failed: 'Ошибка'};
const utc = new Intl.DateTimeFormat('ru-RU', {
  dateStyle: 'short', timeStyle: 'medium', timeZone: 'UTC',
});
let activeId = '';
let refreshing = false;
let refreshAgain = false;

async function request(path, options) {
  const response = await fetch(path, options);
  const body = await response.json().catch(() => null);
  if (!response.ok || !body) {
    const message = response.status === 413 ? 'Файл превышает лимит загрузки.' : 'Сервер временно недоступен.';
    throw new Error(body?.error?.message || message);
  }
  return body;
}

function element(tag, value, className) {
  const node = document.createElement(tag);
  node.textContent = value;
  if (className) node.className = className;
  return node;
}

function renderJob(job) {
  const item = element('article', '', 'job');
  const title = element('div', '', 'job-head');
  title.append(
    element('h3', job.files?.[0]?.name || 'Изображение'),
    element('span', states[job.state] || job.state, 'state ' + job.state),
  );
  item.append(title, element('p', job.id, 'muted'));
  const dates = [
    ['Принято', job.createdAt], ['Начато', job.startedAt], ['Завершено', job.finishedAt],
  ].filter(([, value]) => value).map(([label, value]) => label + ' ' + utc.format(new Date(value)));
  item.append(element('p', dates.join(' · ') + ' UTC', 'muted'));
  if (job.error) item.append(element('p', job.error.message, 'error'));
  if (job.summary) {
    item.append(element('p', `Областей: ${job.summary.regionCount}, закрыто пикселей: ${job.summary.coveredPixels}`));
  }
  const results = element('div', '', 'results');
  for (const result of job.results) {
    const link = element('a', `${result.name} (${result.size.toLocaleString('ru-RU')} Б)`);
    link.href = '/api/jobs/' + encodeURIComponent(job.id) + '/results/' + encodeURIComponent(result.name);
    link.download = result.name;
    if (result.name === 'redacted.png') {
      const preview = element('img', '', 'preview');
      preview.src = link.href;
      preview.alt = 'Изображение с закрытыми областями';
      preview.loading = 'lazy';
      item.append(preview);
    }
    results.append(link);
  }
  if (job.results.length) item.append(results);
  return item;
}

async function refresh() {
  if (refreshing) {
    refreshAgain = true;
    return;
  }
  refreshing = true;
  const id = activeId;
  try {
    const jobs = id ? [await request('/api/jobs/' + encodeURIComponent(id))] : (await request('/api/jobs')).jobs;
    if (activeId !== id) return;
    listFeedback.textContent = jobs.length ? '' : 'Заданий пока нет.';
    // Keep focus on links during a periodic refresh with no data changes.
    const snapshot = JSON.stringify(jobs);
    if (jobView.dataset.snapshot !== snapshot) {
      jobView.replaceChildren(...jobs.map(renderJob));
      jobView.dataset.snapshot = snapshot;
    }
  } catch (error) {
    if (activeId === id) listFeedback.textContent = error.message;
  } finally {
    refreshing = false;
    if (refreshAgain) {
      refreshAgain = false;
      refresh();
    }
  }
}

upload.addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = upload.querySelector('button');
  const form = new FormData(upload);
  form.append('params', '{}');
  button.disabled = true;
  feedback.classList.remove('error');
  feedback.textContent = 'Отправляем файл…';
  try {
    const job = await request('/api/jobs', {method: 'POST', body: form});
    feedback.textContent = 'Принято. Номер ' + job.id;
    activeId = job.id;
    document.querySelector('#job-id').value = job.id;
    refresh();
  } catch (error) {
    feedback.classList.add('error');
    feedback.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

search.addEventListener('submit', (event) => {
  event.preventDefault();
  const id = document.querySelector('#job-id').value.trim();
  if (!/^[A-Za-z0-9_-]{1,128}$/.test(id)) {
    listFeedback.textContent = 'Введите номер задания латиницей.';
    return;
  }
  activeId = id;
  refresh();
});

document.querySelector('#reload').addEventListener('click', () => {
  activeId = '';
  document.querySelector('#job-id').value = '';
  refresh();
});
refresh();
setInterval(refresh, 3000);
