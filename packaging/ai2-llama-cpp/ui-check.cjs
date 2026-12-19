// Check the chat page in a real browser: it is chat-only, also for someone who
// had MCP switched on in the page AI-2 shipped before.
//
//   NODE_PATH=$(npm root -g) node ui-check.cjs llama-b13368-ui-ai2.tar.gz
//   ... --api http://127.0.0.1:8080    against a running llama-server
//   ... --control                      expect the opposite (a page WITH tools)
//   ... --shots DIR                    keep a picture of every step
//
// Why. build-ui.sh builds the page with VITE_PUBLIC_AGENTIC=false (no tools, no
// MCP, no agent loop; Rafael, 2026-12-19). The files of such a build still
// carry the words of what is left out ("Enable MCP", "Sign in with Hugging
// Face", "Browser Tools") as text nothing shows, so a search of the files
// cannot tell. And the page AI-2 shipped until b12977 kept the MCP servers
// someone added in the browser's storage, where the new page finds them. This
// opens the page as that person's browser would and checks what it does:
//
//   1. nothing on the first screen, in the "+" menu or in any part of the
//      settings names MCP, Hugging Face or Browser Tools, and the settings have
//      no part called Tools, Agent or Extensions (help texts of display options
//      that mention "tool calls" are listed as notes, not refused);
//   2. no request leaves the page's own address (the stored MCP server is
//      never called), and none goes to /tools, /cors-proxy or /mcp;
//   3. a message is answered, and the request for it offers the model no tools.
//
// It runs twice: with servers stored as b12977 left them (no "enableMcp" yet,
// which the new page reads as "on"), and with MCP switched on outright.
//
// Without --api the engine is played from ui-check.fixture.json: replies of a
// real llama-server (b12977, Qwen2.5 0.5B) to the page's own requests. With
// --control the same steps must FIND tools. Run that against a build of the
// same tag made WITHOUT VITE_PUBLIC_AGENTIC=false: on 2026-12-19, with b13368
// and AI-2's own server, such a page called the stored MCP server 8 times and
// offered the model 4 tools for each of the two states. That is what proves
// the stored state is one that switches MCP on, and what this build leaves out.
//
// Needs Node and Playwright with its Chromium (npm i -g playwright).
'use strict';
const { chromium } = require('playwright');
const http = require('http'), fs = require('fs'), os = require('os'), path = require('path');
const { execFileSync } = require('child_process');

const args = process.argv.slice(2);
const flag = n => { const i = args.indexOf(n); if (i < 0) return null; return args.splice(i, 2)[1]; };
const control = args.includes('--control'); if (control) args.splice(args.indexOf('--control'), 1);
const api = flag('--api'), shots = flag('--shots');
const source = args[0];
if (!source) { console.error('usage: node ui-check.cjs <archive.tar.gz | folder> [--api URL] [--control] [--shots DIR]'); process.exit(2); }

const MCP_URL = 'https://mcp.example.test/mcp';            // .test never resolves (RFC 6761)
const SERVERS = JSON.stringify([{ id: 'mcp-server-1', enabled: true, url: MCP_URL, name: 'Example', useProxy: false }]);
const STATES = {
  'servers stored by the page of b12977': { mcpServers: SERVERS },
  'MCP switched on': { mcpServers: SERVERS, enableMcp: true }
};
const WORDS = /\bMCP\b|Hugging ?Face|Browser Tools/i;       // nowhere on the page
const PARTS = /^(tools?|agent|extensions?|mcp.*)$/i;         // no part of the settings by these names
const MENTIONS = /\btools?\b|\bagent(ic)?\b/i;               // elsewhere: reported, not refused
const PATHS = /^\/(tools|cors-proxy|mcp)\b/;
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2', '.ico': 'image/x-icon',
  '.webmanifest': 'application/manifest+json' };

function pageRoot() {
  if (fs.statSync(source).isDirectory()) return source;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ai2-ui-check.'));
  execFileSync('tar', ['xzf', source, '-C', dir, '--strip-components', '1']);
  process.on('exit', () => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function serve(root, seen) {
  const fixture = api ? null : JSON.parse(fs.readFileSync(path.join(__dirname, 'ui-check.fixture.json'), 'utf8'));
  return http.createServer((req, res) => {
    const name = req.url.split('?')[0];
    const file = path.join(root, name === '/' ? 'index.html' : name);
    if (file.startsWith(root) && fs.existsSync(file) && fs.statSync(file).isFile()) {
      res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
      return res.end(fs.readFileSync(file));
    }
    const chunks = [];
    req.on('data', c => chunks.push(c));
    req.on('end', () => {
      const body = Buffer.concat(chunks);
      seen.push({ method: req.method, path: name, body: body.toString() });
      if (api) {
        const to = new URL(api);
        const out = http.request({ host: to.hostname, port: to.port, path: req.url, method: req.method,
          headers: { ...req.headers, host: to.host } }, r => { res.writeHead(r.statusCode, r.headers); r.pipe(res); });
        out.on('error', e => { res.writeHead(502); res.end(String(e)); });
        return out.end(body);
      }
      const reply = fixture[req.method + ' ' + name];
      if (!reply) { res.writeHead(404, { 'content-type': 'application/json' }); return res.end('{"error":{"message":"not found"}}'); }
      res.writeHead(reply.status, { 'content-type': reply.type });
      res.end(reply.body);
    });
  });
}

// What a person can see or reach: the text of every element that is drawn
// on the page, scrolled to or not, and the names of its controls.
const visibleText = () => {
  const out = [];
  const shown = el => {
    if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true, contentVisibilityAuto: true })) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    const t = n.textContent.trim();
    if (t && n.parentElement && shown(n.parentElement)) out.push(t);
  }
  for (const el of document.querySelectorAll('[aria-label],[title],[placeholder]')) {
    if (!shown(el)) continue;
    for (const a of ['aria-label', 'title', 'placeholder']) if (el.getAttribute(a)) out.push(el.getAttribute(a).trim());
  }
  return out;
};

async function run(browser, origin, seen, label, config) {
  const found = [], steps = [], notes = new Set();
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const outside = [];
  await context.route('**/*', route => {
    const url = route.request().url();
    if (url.startsWith(origin + '/') || /^(data|blob|about):/.test(url)) return route.continue();
    outside.push(url);
    return route.abort();
  });
  await context.addInitScript(cfg => {
    if (localStorage.getItem('ai2-ui-check')) return;
    localStorage.setItem('ai2-ui-check', '1');
    // both names: "LlamaCppWebui" until the app was renamed, "LlamaUi" since
    for (const key of ['LlamaUi.config', 'LlamaCppWebui.config']) localStorage.setItem(key, JSON.stringify(cfg));
  }, config);
  const page = await context.newPage();
  let n = 0;
  const look = async where => {
    await page.waitForTimeout(700);
    const texts = await page.evaluate(visibleText);
    for (const t of texts) {
      if (WORDS.test(t)) found.push(`${where}: "${t.slice(0, 80)}"`);
      else if (MENTIONS.test(t)) notes.add(`${where}: "${t.slice(0, 90)}"`);
    }
    steps.push(where);
    if (shots) await page.screenshot({ fullPage: true, path: path.join(shots, `${label.replace(/\W+/g, '-')}-${++n}.png`) });
  };
  const start = seen.length;

  await page.goto(origin + '/');
  await page.getByRole('textbox', { name: /Type a message/ }).waitFor({ timeout: 30000 });
  await page.waitForTimeout(3000);
  await look('first screen');

  await page.getByRole('button', { name: /^Add / }).first().click();
  await look('the "+" menu');
  await page.keyboard.press('Escape');

  // the settings: the short page, then every part of the long one
  await page.goto(origin + '/#/settings');
  await page.getByText('Send message on Enter').waitFor({ timeout: 30000 });
  await look('settings');
  const more = page.getByText(/advanced|all settings|more settings/i).first();
  if (await more.isVisible().catch(() => false)) {
    await more.click();
    await look('settings, the long page');
    const parts = await page.evaluate(() => [...document.querySelectorAll('nav button, nav a, [role=tab], aside button, aside a')]
      .filter(b => b.getBoundingClientRect().width > 0).map(b => (b.innerText || '').trim()).filter(Boolean));
    for (const part of [...new Set(parts)]) {
      const item = page.locator('nav, [role=tablist], aside').getByText(part, { exact: true }).first();
      if (!(await item.isVisible().catch(() => false))) continue;
      if (PARTS.test(part)) found.push(`a part of the settings named "${part}"`);
      await item.click().catch(() => {});
      await look(`settings, ${part}`);
    }
  }
  await page.keyboard.press('Escape');
  await page.goto(origin + '/');

  // one message and its reply
  const box = page.getByRole('textbox', { name: /Type a message/ });
  await box.waitFor({ timeout: 30000 });
  await page.waitForTimeout(2000);
  await box.click();
  await page.keyboard.type('Say the word hello.');
  await page.keyboard.press('Enter');
  let asked = null;
  for (let i = 0; i < 120 && !asked; i++) {
    asked = seen.slice(start).find(r => r.method === 'POST' && /chat\/completions$/.test(r.path));
    if (!asked) await page.waitForTimeout(500);
  }
  await page.waitForTimeout(api ? 20000 : 3000);
  await look('after a message');

  const mine = seen.slice(start);
  for (const url of outside) found.push(`request outside the page: ${url}`);
  for (const r of mine) if (PATHS.test(r.path)) found.push(`request to ${r.method} ${r.path}`);
  let offered = null;
  if (!asked) { if (!control) found.push('the message was never sent to the model'); }
  else {
    const body = JSON.parse(asked.body);
    offered = Array.isArray(body.tools) ? body.tools.length : 0;
    if (offered || 'tool_choice' in body) found.push(`the message offered the model ${offered} tools`);
  }
  const kept = await page.evaluate(() => JSON.parse(localStorage.getItem('LlamaUi.config') || '{}').mcpServers || null);
  await context.close();
  return { label, found, steps, requests: [...new Set(mine.map(r => `${r.method} ${r.path}`))], outside, asked: !!asked, offered, kept, notes: [...notes] };
}

(async () => {
  if (shots) fs.mkdirSync(shots, { recursive: true });
  const seen = [];
  const server = serve(pageRoot(), seen);
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  const origin = 'http://127.0.0.1:' + server.address().port;
  const browser = await chromium.launch();
  let bad = 0;
  try {
    for (const [label, config] of Object.entries(STATES)) {
      const r = await run(browser, origin, seen, label, config);
      console.log(`== ${label}`);
      console.log(`   looked at: ${r.steps.join(' | ')}`);
      console.log(`   requests: ${r.requests.join(', ')}`);
      console.log(`   outside the page: ${r.outside.length}; message sent: ${r.asked}; tools offered: ${r.offered}`);
      console.log(`   the stored servers stay in the browser, unused: ${r.kept ? 'yes' : 'no'}`);
      for (const f of r.found) console.log(`   FOUND ${f}`);
      for (const t of r.notes) console.log(`   note, a text that mentions tools: ${t}`);
      if (control ? r.found.length === 0 : r.found.length > 0) bad++;
      if (!control && r.steps.length < 4) { console.log('   too few steps looked at, the page has changed: adapt this check'); bad++; }
    }
  } finally { await browser.close(); server.close(); }
  if (control) console.log(bad ? 'CONTROL FAILED: this page shows no tools for that stored state' : 'control ok: this page does show tools for that stored state');
  else console.log(bad ? 'REFUSED: the page is not chat-only' : 'ok: the page is chat-only');
  process.exit(bad ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
