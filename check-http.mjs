// Creates one authorized teaching job and downloads data only. No code execution.
// Usage: node check-http.mjs BASE_URL CASE_DIRECTORY NEW_OUTPUT_DIRECTORY
import {readFile, writeFile, mkdir, stat} from 'node:fs/promises';
import path from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';
import {createHash} from 'node:crypto';

const [baseArg, caseArg, outputArg] = process.argv.slice(2);
if (!baseArg || !caseArg || !outputArg) {
  console.error('Usage: node check-http.mjs BASE_URL CASE_DIRECTORY NEW_OUTPUT_DIRECTORY');
  process.exit(2);
}
const base = new URL(baseArg);
if (!['http:', 'https:'].includes(base.protocol) || base.username || base.password || (base.pathname !== '/' && base.pathname !== '')) {
  throw new Error('Use an HTTP(S) origin without credentials or a path.');
}
const caseDir = path.resolve(caseArg);
const output = path.resolve(outputArg);
await mkdir(output, {recursive: false}); // Never overwrite an existing report.
const report = {startedAt: new Date().toISOString(), origin: base.origin, case: path.basename(caseDir), checks: [], downloads: [], outcome: 'incomplete'};
const headers = process.env.FILELAB_TOKEN ? {'Authorization': `Bearer ${process.env.FILELAB_TOKEN}`} : {};
const saveReport = () => writeFile(path.join(output, 'report.json'), JSON.stringify(report, null, 2) + '\n');

async function bytes(response, limit) {
  const reader = response.body?.getReader();
  if (!reader) return Buffer.alloc(0);
  const chunks = [];
  let length = 0;
  try {
    while (true) {
      const item = await reader.read();
      if (item.done) break;
      length += item.value.byteLength;
      if (length > limit) throw new Error(`Response exceeds ${limit} bytes`);
      chunks.push(Buffer.from(item.value));
    }
    return Buffer.concat(chunks);
  } finally { await reader.cancel().catch(() => {}); }
}

async function request(relative, options = {}, expectedStatus = 200, limit = 1024 * 1024) {
  const url = new URL(relative, base);
  if (url.origin !== base.origin) throw new Error('Cross-origin URL rejected');
  const response = await fetch(url, {...options, headers: {...headers, ...options.headers}, redirect: 'error', signal: AbortSignal.timeout(20_000)});
  const data = await bytes(response, limit);
  if (response.status !== expectedStatus) throw new Error(`${options.method || 'GET'} ${url.pathname}: expected ${expectedStatus}, got ${response.status}`);
  return data;
}

const json = async (...args) => JSON.parse((await request(...args)).toString('utf8'));
function check(condition, message) {
  if (!condition) throw new Error(message);
  report.checks.push(message);
}

try {
  const testCase = JSON.parse(await readFile(path.join(caseDir, 'case.json'), 'utf8'));
  const health = await json('/api/health');
  check(health.status === 'ok', 'health.status is ok');
  check(typeof health.version === 'string' && health.version.length > 0, 'version is present');
  check(health.topic !== 'demo', 'server is not the infrastructure demonstration');
  report.health = health;
  const expectedTopic = testCase.code.split('-')[0];
  check(typeof health.topic === 'string' && health.topic === expectedTopic, 'health.topic matches the case');
  const form = new FormData();
  form.append('params', JSON.stringify(testCase.params));
  check(testCase.files.length > 0 && testCase.files.length <= 10, 'case has 1..10 files');
  let totalBytes = 0;
  for (const relative of testCase.files) {
    const filename = path.resolve(caseDir, relative);
    const info = await stat(filename);
    if (!info.isFile() || info.size > 10 * 1024 * 1024) throw new Error('Invalid or oversized local fixture');
    const content = await readFile(filename);
    totalBytes += content.length;
    form.append('files', new Blob([content]), path.basename(filename));
  }
  check(totalBytes <= 50 * 1024 * 1024, 'input total is within the teaching limit');
  const accepted = await json('/api/jobs', {method: 'POST', body: form}, 202);
  check(typeof accepted.id === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(accepted.id), 'job id is a safe nonempty string');
  check(['queued', 'running', 'succeeded'].includes(accepted.state), 'POST returns an accepted state');
  report.jobId = accepted.id;
  await saveReport();
  const jobPath = `/api/jobs/${encodeURIComponent(accepted.id)}`;
  const deadline = Date.now() + 180_000;
  let job;
  let previous = null;
  report.observedStates = [];
  while (Date.now() < deadline) {
    job = await json(jobPath);
    check(job.id === accepted.id, 'GET returns the requested job id');
    if (!['queued', 'running', 'succeeded', 'failed'].includes(job.state)) throw new Error('Unknown job state');
    if (job.state !== previous) {
      report.observedStates.push({time: new Date().toISOString(), state: job.state});
      previous = job.state;
    }
    if (['succeeded', 'failed'].includes(job.state)) break;
    await delay(1000);
  }
  report.job = job;
  if (!job || !['succeeded', 'failed'].includes(job.state)) throw new Error('Observation timeout: job has no final state within 180 seconds');
  check(job.state === 'succeeded', `job completed successfully${job.error ? ': ' + String(job.error.code) : ''}`);
  check(job.error === null, 'successful job has null error');
  for (const field of ['createdAt', 'startedAt', 'finishedAt']) {
    check(typeof job[field] === 'string' && Number.isFinite(Date.parse(job[field])), `${field} is a timestamp`);
  }
  check(Date.parse(job.createdAt) <= Date.parse(job.startedAt) && Date.parse(job.startedAt) <= Date.parse(job.finishedAt), 'job timestamps are ordered');
  check(Array.isArray(job.results) && job.results.length > 0 && job.results.length <= 100, 'results contains 1..100 artifacts');
  let downloadBytes = 0;
  for (const [index, artifact] of job.results.entries()) {
    if (typeof artifact.name !== 'string' || artifact.name.length === 0) throw new Error('Artifact name must be a nonempty string');
    if (typeof artifact.url !== 'string' || !artifact.url.startsWith(jobPath + '/results/')) throw new Error('Artifact URL does not belong to this job');
    const target = new URL(artifact.url, base);
    if (target.origin !== base.origin || !target.pathname.startsWith(jobPath + '/results/')) throw new Error('Normalized artifact URL escapes job path');
    if (!Number.isSafeInteger(artifact.size) || artifact.size < 0 || artifact.size > 64 * 1024 * 1024) throw new Error('Invalid artifact size');
    const data = await request(artifact.url, {}, 200, 64 * 1024 * 1024);
    check(data.length === artifact.size, `artifact ${index + 1} size matches`);
    downloadBytes += data.length;
    if (downloadBytes > 128 * 1024 * 1024) throw new Error('Total downloads exceed review limit');
    // Server-provided names never become paths on the reviewer's machine.
    const ext = typeof artifact.name === 'string' && /\.(png|wav|json|jsonl|csv|txt|zip)$/i.test(artifact.name) ? path.extname(artifact.name).toLowerCase() : '.bin';
    const local = `artifact-${String(index + 1).padStart(3, '0')}${ext}`;
    await writeFile(path.join(output, local), data, {flag: 'wx'});
    report.downloads.push({serverName: artifact.name, localName: local, size: data.length, sha256: createHash('sha256').update(data).digest('hex')});
  }
  const listing = await json('/api/jobs');
  check(Array.isArray(listing.jobs) && listing.jobs.length <= 100, 'job listing respects its contract');
  report.outcome = 'transport_passed_semantic_review_required';
  report.note = 'Downloaded files are untrusted data. Compare their contents with expected.json. This report does not check Linux setup, recovery or algorithm correctness.';
} catch (error) {
  report.outcome = 'check_failed';
  report.error = String(error.message);
  process.exitCode = 1;
} finally {
  report.finishedAt = new Date().toISOString();
  report.checks = [...new Set(report.checks)];
  await saveReport();
  console.log(`${report.outcome}: ${path.join(output, 'report.json')}`);
}
