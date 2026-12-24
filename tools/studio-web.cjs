/** Local HTTP entry. Stream multipart bodies directly to the loopback API. */
const http = require('node:http');
const path = require('node:path');
const { createRequire } = require('node:module');
const web = path.resolve(__dirname, '../ai-fusion-video-web');
const host = '127.0.0.1';
const qa = process.argv[2] === '--qa';
const port = qa ? 3301 : 3300;
const backend = qa ? 18081 : 18080;
const state = path.resolve(__dirname, '../data/local-dev', qa ? 'qa' : '.');
process.chdir(web);
process.env.NODE_ENV = 'production';
process.env.STUDIO_LOCAL = '1';
process.env.NEXT_TELEMETRY_DISABLED = '1';
process.env.OUTLINE_BACKEND_URL = `http://${host}:${backend}`;
process.env.OUTLINE_PREVIEW_ROOT = path.join(state, 'data/outline-workflows');
const next = createRequire(path.join(web, 'package.json'))('next');
const app = next({ dev: false, hostname: host, port, dir: web });
const handle = app.getRequestHandler();
async function start() {
  await app.prepare();
  const server = http.createServer((req, res) => {
    const url = req.url || '/';
    const pathname = url.split('?', 1)[0];
    if (!/^\/(?:api|media)\//.test(pathname) || /^\/api\/outline\/workflow\/jobs\/[a-f0-9]{32}\/preview$/.test(pathname)) {
      return handle(req, res);
    }
    const headers = { ...req.headers, host: `${host}:${backend}` };
    delete headers.connection;
    const outbound = http.request({ host, port: backend, method: req.method, path: url, headers }, response => {
      res.writeHead(response.statusCode, response.headers);
      response.on('error', () => res.destroy());
      response.pipe(res);
    });
    req.on('aborted', () => outbound.destroy());
    res.on('close', () => { if (!res.writableFinished) outbound.destroy(); });
    outbound.on('error', () => {
      if (res.headersSent) return res.destroy();
      res.writeHead(502, { 'Content-Type': 'application/json; charset=utf-8' });
      res.end(JSON.stringify({ code: 502, msg: '本机服务暂时不可用，请检查后端状态。' }));
    });
    req.pipe(outbound);
  });
  server.requestTimeout = 1200000;
  server.listen(port, host, () => console.log(`叙影成章 http://${host}:${port}`));
}
start().catch(error => { console.error(error.message); process.exitCode = 1; });
