const topic = document.documentElement.dataset.topic;
const isRegions = topic === '06';
const imageName = isRegions ? 'redacted.png' : 'components.png';
const reportName = isRegions ? 'report.json' : 'components.json';
const form = document.querySelector('#form');
const output = document.querySelector('#out');
const status = document.querySelector('#status');
const results = document.querySelector('#results');
const buttons = [...form.querySelectorAll('button')];
let worker;
let urls = [];

function busy(value) {
  buttons.forEach(button => { button.disabled = value; });
  output.setAttribute('aria-busy', String(value));
}

function addDownload(name, url) {
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.textContent = 'Скачать ' + name;
  results.append(link);
}

function show({ summary, image, report }) {
  status.textContent = isRegions
    ? `Областей: ${summary.regionCount}, закрыто пикселей: ${summary.coveredPixels}, вне областей: ${summary.unchangedPixels}.`
    : `Областей: ${summary.count}, белых пикселей: ${summary.whitePixels}.`;
  urls = [
    URL.createObjectURL(new Blob([image], { type: 'image/png' })),
    URL.createObjectURL(new Blob([report], { type: 'application/json' })),
  ];
  const preview = document.createElement('img');
  preview.alt = 'Результат обработки PNG';
  preview.src = urls[0];
  results.append(preview);
  addDownload(imageName, urls[0]);
  addDownload(reportName, urls[1]);
}

function run(image, regions) {
  worker ??= new Worker('processor-worker.js');
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => {
      worker.terminate();
      worker = undefined;
      reject(new Error('Время обработки истекло. Попробуйте ещё раз.'));
    }, 75_000);
    worker.onmessage = ({ data }) => {
      clearTimeout(timeout);
      if (data.error) reject(new Error(data.error));
      else resolve(data);
    };
    worker.onerror = () => {
      clearTimeout(timeout);
      worker.terminate();
      worker = undefined;
      reject(new Error('Не удалось загрузить Python. Проверьте подключение к интернету и попробуйте ещё раз.'));
    };
    worker.postMessage({ image, regions, imageName, reportName }, regions ? [image, regions] : [image]);
  });
}

async function exampleFile(name) {
  const response = await fetch(name);
  if (!response.ok) throw new Error('Не удалось загрузить пример.');
  return response.arrayBuffer();
}

async function submit(example) {
  busy(true);
  status.textContent = 'Подготовка Python и обработка файла…';
  results.replaceChildren();
  urls.forEach(url => URL.revokeObjectURL(url));
  urls = [];
  try {
    const imageInput = document.querySelector('#image').files[0];
    const regionsInput = document.querySelector('#regions')?.files[0];
    if (!example && (imageInput.size > 10 * 1024 * 1024 || regionsInput?.size > 1024 * 1024)) {
      throw new Error('Выберите PNG до 10 МиБ и файл JSON до 1 МиБ.');
    }
    const [image, regions] = await Promise.all([
      example ? exampleFile(document.documentElement.dataset.example) : imageInput.arrayBuffer(),
      isRegions ? (example ? exampleFile('regions.json') : regionsInput.arrayBuffer()) : null,
    ]);
    show(await run(image, regions));
  } catch (error) {
    status.textContent = error.message;
  } finally {
    busy(false);
  }
}

form.addEventListener('submit', event => {
  event.preventDefault();
  submit(false);
});
document.querySelector('#example').addEventListener('click', () => submit(true));
