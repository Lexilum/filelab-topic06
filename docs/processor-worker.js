importScripts('https://cdn.jsdelivr.net/pyodide/v0.27.7/full/pyodide.js');

async function loadProcessor() {
  const runtime = await loadPyodide({
    indexURL: 'https://cdn.jsdelivr.net/pyodide/v0.27.7/full/',
  });
  for (const name of ['processor.py', 'png.py']) {
    const response = await fetch(name);
    if (!response.ok) throw new Error('Не удалось загрузить обработчик.');
    runtime.FS.writeFile('/home/pyodide/' + name, new Uint8Array(await response.arrayBuffer()));
  }
  runtime.runPython(`
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, "/home/pyodide")
import processor

def run_demo(image, regions, image_name, report_name):
    with TemporaryDirectory() as work:
        path = Path(work)
        (path / "input.png").write_bytes(image.to_bytes())
        if regions is not None:
            (path / "regions.json").write_bytes(regions.to_bytes())
        try:
            summary = processor.process(path)
        except (getattr(processor, "InvalidInput", ValueError),
                getattr(processor, "InvalidMask", ValueError)) as error:
            return (json.dumps({"error": str(error)}), None, None)
        return (json.dumps(summary), (path / "output" / image_name).read_bytes(),
                (path / "output" / report_name).read_bytes())
`);
  return runtime;
}

const ready = loadProcessor();

self.onmessage = async ({ data }) => {
  let run;
  let result;
  try {
    const runtime = await ready;
    run = runtime.globals.get('run_demo');
    result = run(new Uint8Array(data.image), data.regions ? new Uint8Array(data.regions) : null,
      data.imageName, data.reportName);
    const [json, image, report] = result.toJs();
    const summary = JSON.parse(json);
    if (summary.error) {
      self.postMessage({ error: summary.error });
      return;
    }
    self.postMessage({ summary, image, report }, [image.buffer, report.buffer]);
  } catch (error) {
    console.error(error);
    self.postMessage({ error: 'Обработка не завершилась. Обновите страницу и повторите попытку.' });
  } finally {
    result?.destroy();
    run?.destroy();
  }
};
