import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, realpath, rm, rmdir, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, isAbsolute, join, relative } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const run = promisify(execFile);
const folder = dirname(fileURLToPath(import.meta.url));
const renderer = join(folder, 'word_preview.ps1');
const python = join(folder, '..', '.venv', 'Scripts', 'python.exe');
const configuredRoot = process.argv[2];
const jobPattern = /^[a-z0-9][a-z0-9-]{0,63}$/;
const digestPattern = /^[0-9a-f]{64}$/;
const maximumBytes = 30 * 1024 * 1024;

if (!configuredRoot || !isAbsolute(configuredRoot)) throw new Error('必须指定绝对路径的 Word 验收资料目录。');

const reopenTool = {
  name: 'reopen_word',
  description: '用本机 Microsoft Word 只读打开本次已登记的一份 DOCX，返回版本、原件 SHA-256、Word 导出的 PDF 路径及页数。体验验收先开 student，专业盲解完成前只开 student。任务方会告知登记的 review_id。',
  inputSchema: {
    type: 'object',
    additionalProperties: false,
    required: ['review_id', 'audience', 'sha256'],
    properties: {
      review_id: { type: 'string', pattern: jobPattern.source },
      audience: { enum: ['student', 'teacher'] },
      sha256: { type: 'string', pattern: digestPattern.source },
    },
  },
  annotations: { readOnlyHint: true, openWorldHint: false },
};

async function directPath(parent, name) {
  const candidate = await realpath(join(parent, name));
  if (relative(parent, candidate) !== name) throw new Error('验收资料目录含重定向。');
  return candidate;
}

async function reopenWord(args) {
  const { review_id: id, audience, sha256: digest } = args ?? {};
  if (typeof id !== 'string' || !jobPattern.test(id) || !['student', 'teacher'].includes(audience)
      || typeof digest !== 'string' || !digestPattern.test(digest)) {
    throw new Error('请提供登记的 review_id、student 或 teacher，以及该原件的 SHA-256。');
  }
  const root = await realpath(configuredRoot);
  const review = await directPath(root, id);
  const manifestPath = await directPath(review, 'manifest.json');
  const manifestInfo = await stat(manifestPath);
  if (!manifestInfo.isFile() || manifestInfo.size > 4096) throw new Error('验收登记文件无效。');
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
  if (typeof manifest?.version !== 'string' || !manifest.version.trim() || manifest.version.length > 120
      || !digestPattern.test(manifest.student) || (manifest.teacher !== undefined && !digestPattern.test(manifest.teacher))
      || manifest.student === manifest.teacher) {
    throw new Error('Word 验收登记无效。');
  }
  if (audience === 'teacher' && !manifest.teacher) {
    throw new Error('教师件待学生卷盲解回执后登记。');
  }
  if (manifest[audience] !== digest) {
    throw new Error('文件哈希与本轮登记不符。');
  }
  const source = await directPath(review, `${audience}.docx`);
  const sourceInfo = await stat(source);
  if (!sourceInfo.isFile() || sourceInfo.size > maximumBytes) throw new Error('验收 Word 无效或超过大小限制。');
  const bytes = await readFile(source);
  if (createHash('sha256').update(bytes).digest('hex') !== digest) throw new Error('Word 原件已变化。');

  const scratch = await mkdtemp(join(tmpdir(), 'tutoros-review-word-'));
  const input = join(scratch, `${audience}.docx`);
  const pdf = join(scratch, `${audience}.pdf`);
  try {
    await writeFile(input, bytes, { flag: 'wx' });
    await run('powershell.exe', ['-NoProfile', '-NonInteractive', '-File', renderer, input, pdf], {
      timeout: 40000,
      windowsHide: true,
    });
    const { stdout } = await run(python, ['-c', 'import pypdfium2 as p, sys; print(len(p.PdfDocument(sys.argv[1])))', pdf], {
      timeout: 8000,
      windowsHide: true,
    });
    const pages = Number(stdout.trim());
    if (!Number.isSafeInteger(pages) || pages < 1) throw new Error('Word 未生成可读的 PDF 页。');
    await rm(input, { force: true });
    return { application: 'Microsoft Word', read_only: true, review_id: id, version: manifest.version, audience, sha256: digest, pages, pdf };
  } catch (error) {
    await Promise.allSettled([rm(input, { force: true }), rm(pdf, { force: true })]);
    await rmdir(scratch).catch(() => {});
    throw new Error(error.killed ? '本机 Word 打开超时。' : '本机 Word 未能重新打开该文件并完成分页。');
  }
}

function reply(id, result) {
  process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id, ...result }) + '\n');
}

const input = createInterface({ input: process.stdin });
for await (const line of input) {
  let request;
  try { request = JSON.parse(line); } catch { continue; }
  const { id, method, params } = request ?? {};
  if (id === undefined) continue;
  if (method === 'initialize') {
    reply(id, { result: {
      protocolVersion: params?.protocolVersion === '2025-03-26' ? '2025-03-26' : '2024-11-05',
      capabilities: { tools: {} },
      serverInfo: { name: 'tutoros-review-word', version: '1.0.0' },
    } });
  } else if (method === 'ping') {
    reply(id, { result: {} });
  } else if (method === 'tools/list') {
    reply(id, { result: { tools: [reopenTool] } });
  } else if (method === 'tools/call' && params?.name === reopenTool.name) {
    try {
      const opened = await reopenWord(params.arguments);
      reply(id, { result: { content: [{ type: 'text', text: JSON.stringify(opened) }] } });
    } catch (error) {
      const message = error.code === 'ENOENT' ? '没有找到本次登记或相应 Word 原件。' : error.message;
      reply(id, { result: { isError: true, content: [{ type: 'text', text: message }] } });
    }
  } else {
    reply(id, { error: { code: -32601, message: 'Method not found' } });
  }
}
