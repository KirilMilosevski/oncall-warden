#!/usr/bin/env node
// Renders index.html to the GIFs in docs/img/ and an MP4 (full cut, kept out of git). macOS, no packages:
// Node 22+, Chrome or a Chromium that takes --headless (CHROME=<path>), and for the MP4 Swift (Xcode's command line tools).
//   CHROME=<path> node docs/demo/render.mjs gif                      every GIF: demo (the short cut) and the other stories
//   CHROME=<path> node docs/demo/render.mjs gif <out.gif> [cut]      one cut (default: short)
//   CHROME=<path> node docs/demo/render.mjs mp4 <out.mp4>
// Any frame with cut-off text stops the render.
import { spawn, spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync, rmSync, copyFileSync, existsSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import zlib from "node:zlib";

const here = dirname(fileURLToPath(import.meta.url));
const [kind, outArg] = process.argv.slice(2);
const GIFS = { short: "demo", investigate: "investigate", ask: "ask" };  // cut id in index.html -> docs/img/<name>.gif
const cutArg = process.argv[4];
const gifs = outArg ? [[cutArg || "short", outArg]] : Object.entries(GIFS).map(([cut, name]) => [cut, join(here, `../img/${name}.gif`)]);
const out = kind === "gif" ? gifs[0][1] : outArg;
const chrome = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
if (!["gif", "mp4"].includes(kind) || !out || (cutArg && !Object.hasOwn(GIFS, cutArg))) {
  console.error(`usage: render.mjs gif [out.gif [${Object.keys(GIFS).join("|")}]] | mp4 <out.mp4>`); process.exit(2);
}
if (!existsSync(chrome)) { console.error("set CHROME to a Chrome or Chromium binary"); process.exit(2); }

if (!existsSync(dirname(out))) { console.error(`no folder ${dirname(out)}`); process.exit(2); }

const FPS = kind === "gif" ? 10 : 30, SCALE = kind === "gif" ? 0.5 : 1, W = 1920, H = 1080;
const work = mkdtempSync(join(tmpdir(), "demo-render-"));
const children = [];
const timed = (promise, what) => Promise.race([promise, new Promise((_, no) => setTimeout(() => no(new Error(`${what}: no answer in 30 s`)), 30000).unref())]);
let ws, id = 0;
const waiting = new Map();
let pageError = "";
const send = (method, params = {}, sessionId) => timed(new Promise((ok, no) => { waiting.set(++id, [ok, no]); ws.send(JSON.stringify({ id, method, params, sessionId })); }), method);

async function openBrowser() {
  const browser = spawn(chrome, ["--headless", "--remote-debugging-port=0", `--user-data-dir=${join(work, "profile")}`, "--hide-scrollbars", "--force-color-profile=srgb", "--disable-lcd-text", "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
  children.push(browser);
  const url = await timed(new Promise((ok, no) => {
    let text = "";
    browser.stderr.on("data", d => { text += d; const m = /listening on (ws:\S+)/.exec(text); if (m) ok(m[1]); });
    browser.on("error", no); browser.on("exit", () => no(new Error("the browser did not start: " + text)));
  }), "the browser");
  ws = new WebSocket(url);
  await timed(new Promise((ok, no) => { ws.addEventListener("open", ok); ws.addEventListener("error", () => no(new Error("no connection to the browser"))); }), "the browser");
  ws.addEventListener("message", e => { const m = JSON.parse(e.data), w = waiting.get(m.id); if (m.method === "Runtime.exceptionThrown") pageError ||= m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text; if (w) { waiting.delete(m.id); m.error ? w[1](new Error(m.error.message)) : w[0](m.result); } });
  ws.addEventListener("close", () => { for (const [, no] of waiting.values()) no(new Error("the browser closed")); });
}

async function frames(cut, each) {
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  const call = (m, p) => send(m, p, sessionId);
  const run = async expression => {
    const r = await call("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result.value;
  };
  await call("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: SCALE, mobile: false });
  await call("Page.enable"); await call("Runtime.enable");
  const url = pathToFileURL(join(here, "index.html")).href + "?render=1" + (cut ? `&cut=${cut}` : "");
  await call("Page.navigate", { url });
  const until = Date.now() + 15000;
  while (!(await run("typeof seek === 'function' && document.readyState === 'complete'").catch(() => false))) {
    if (Date.now() > until) throw new Error("the page did not load: is there a script error?");
    await new Promise(r => setTimeout(r, 50));
  }
  if (pageError) throw new Error(`the page has an error: ${pageError}`);
  const total = await run("TOTAL"), count = Math.round(total * FPS);
  for (let i = 0; i < count; i++) {
    const bad = await run(`seek(${i / FPS}); clipped()`);
    if (bad.length) throw new Error(`cut off at ${(i / FPS).toFixed(1)} s: ${bad.join(", ")}`);
    const shot = await call("Page.captureScreenshot", { format: "png", optimizeForSpeed: kind === "mp4" });
    await each(Buffer.from(shot.data, "base64"), i);
  }
  console.log(`${count} frames, ${total.toFixed(1)} s, no text cut off`);
}

function decodePng(buf) {
  let pos = 8, w, h, bpp; const idat = [];
  while (pos < buf.length) {
    const len = buf.readUInt32BE(pos), type = buf.toString("ascii", pos + 4, pos + 8), data = buf.subarray(pos + 8, pos + 8 + len);
    if (type === "IHDR") { w = data.readUInt32BE(0); h = data.readUInt32BE(4); bpp = data[9] === 6 ? 4 : 3; }
    if (type === "IDAT") idat.push(data);
    pos += 12 + len;
  }
  const raw = zlib.inflateSync(Buffer.concat(idat)), stride = w * bpp, px = Buffer.alloc(stride * h);
  for (let y = 0; y < h; y++) {
    const filter = raw[y * (stride + 1)], row = y * stride;
    for (let x = 0; x < stride; x++) {
      const a = x >= bpp ? px[row + x - bpp] : 0, b = y ? px[row + x - stride] : 0, c = x >= bpp && y ? px[row + x - stride - bpp] : 0;
      let add = 0;
      if (filter === 1) add = a; else if (filter === 2) add = b; else if (filter === 3) add = (a + b) >> 1;
      else if (filter === 4) { const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c); add = pa <= pb && pa <= pc ? a : pb <= pc ? b : c; }
      px[row + x] = raw[y * (stride + 1) + 1 + x] + add;
    }
  }
  const rgb = new Uint32Array(w * h);
  for (let i = 0; i < rgb.length; i++) rgb[i] = (px[i * bpp] << 16) | (px[i * bpp + 1] << 8) | px[i * bpp + 2];
  return { w, h, rgb };
}

// Median cut over the colours of all frames, at 5 bits a channel. Returns 255 colours.
function makePalette(counts) {
  const list = [...counts].map(([key, n]) => ({ c: [(key >> 16) & 255, (key >> 8) & 255, key & 255], n: Math.sqrt(n) }));
  const boxes = [list];
  const spread = box => { let best = [0, 0]; for (let k = 0; k < 3; k++) { let lo = 255, hi = 0; for (const e of box) { lo = Math.min(lo, e.c[k]); hi = Math.max(hi, e.c[k]); } if (hi - lo > best[0]) best = [hi - lo, k]; } return best; };
  while (boxes.length < 255) {
    let pick = -1, score = 0;
    boxes.forEach((b, i) => { const s = spread(b)[0] * Math.sqrt(b.reduce((t, e) => t + e.n, 0)); if (b.length > 1 && s > score) { score = s; pick = i; } });
    if (pick < 0) break;
    const box = boxes[pick], k = spread(box)[1]; box.sort((a, b) => a.c[k] - b.c[k]);
    const half = box.reduce((t, e) => t + e.n, 0) / 2; let sum = 0, at = 0;
    while (at < box.length - 2 && (sum += box[at].n) < half) at++;
    boxes.splice(pick, 1, box.slice(0, at + 1), box.slice(at + 1));
  }
  return boxes.map(b => { const big = b.reduce((m, e) => (e.n > m.n ? e : m)); return big.c; });
}

function lzw(pixels) {
  const bytes = []; let cur = 0, bits = 0, size = 9, next = 258, dict = new Map();
  const emit = code => { cur |= code << bits; bits += size; while (bits >= 8) { bytes.push(cur & 255); cur >>>= 8; bits -= 8; } };
  emit(256); let prefix = pixels[0];
  for (let i = 1; i < pixels.length; i++) {
    const key = (prefix << 8) | pixels[i], hit = dict.get(key);
    if (hit !== undefined) { prefix = hit; continue; }
    emit(prefix);
    if (next < 4096) { dict.set(key, next); if (next === 1 << size && size < 12) size++; next++; }
    else { emit(256); dict = new Map(); size = 9; next = 258; }
    prefix = pixels[i];
  }
  emit(prefix); emit(257); if (bits) bytes.push(cur & 255);
  const parts = [Buffer.from([8])];
  for (let i = 0; i < bytes.length; i += 255) { const b = bytes.slice(i, i + 255); parts.push(Buffer.from([b.length]), Buffer.from(b)); }
  parts.push(Buffer.from([0])); return Buffer.concat(parts);
}

async function gif(cut, out) {
  const kept = [], counts = new Map(); let prev = null;
  await frames(cut, png => {
    if (prev && png.equals(prev)) { kept.at(-1).delay++; return; }
    prev = png; const f = decodePng(png);
    for (const c of f.rgb) counts.set(c, (counts.get(c) || 0) + 1);
    kept.push({ ...f, delay: 1 });
  });
  const palette = makePalette(counts), near = new Map();
  for (const c of counts.keys()) {
    let best = 0, dist = Infinity;
    palette.forEach((p, i) => { const d = 2 * (p[0] - (c >> 16)) ** 2 + 4 * (p[1] - ((c >> 8) & 255)) ** 2 + 3 * (p[2] - (c & 255)) ** 2; if (d < dist) { dist = d; best = i; } });
    near.set(c, best);
  }
  const { w, h } = kept[0], u16 = n => [n & 255, n >> 8];
  const table = Buffer.alloc(768); palette.forEach((p, i) => table.set(p, i * 3));
  const parts = [Buffer.from("GIF89a"), Buffer.from([...u16(w), ...u16(h), 0xf7, 0, 0]), table, Buffer.from([0x21, 0xff, 11]), Buffer.from("NETSCAPE2.0"), Buffer.from([3, 1, 0, 0, 0])];
  let shown = null;
  for (const f of kept) {
    const idx = Uint8Array.from(f.rgb, c => near.get(c));
    let x0 = w, y0 = h, x1 = 0, y1 = 0;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (!shown || shown[y * w + x] !== idx[y * w + x]) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
    if (x1 < x0) { x0 = y0 = x1 = y1 = 0; }
    const bw = x1 - x0 + 1, bh = y1 - y0 + 1, px = new Uint8Array(bw * bh);
    for (let y = 0; y < bh; y++) for (let x = 0; x < bw; x++) { const at = (y + y0) * w + x + x0; px[y * bw + x] = shown && shown[at] === idx[at] ? 255 : idx[at]; }
    parts.push(Buffer.from([0x21, 0xf9, 4, 0x05, ...u16(f.delay * 100 / FPS), 255, 0, 0x2c, ...u16(x0), ...u16(y0), ...u16(bw), ...u16(bh), 0]), lzw(px));
    shown = idx;
  }
  parts.push(Buffer.from([0x3b])); writeFileSync(out, Buffer.concat(parts));
}

async function mp4() {
  const bin = join(work, "encode");
  const built = spawnSync("swiftc", ["-O", "-suppress-warnings", join(here, "encode.swift"), "-o", bin], { stdio: "inherit" });
  if (built.status !== 0) throw new Error("swiftc failed");
  const part = join(work, "out.mp4");  // the real file appears only when it is whole
  const enc = spawn(bin, [part, String(W), String(H), String(FPS)], { stdio: ["pipe", "inherit", "inherit"] });
  children.push(enc);
  enc.stdin.on("error", () => {});
  const ended = new Promise((ok, no) => { enc.on("error", no); enc.on("exit", c => (c === 0 ? ok() : no(new Error("the encoder failed")))); });
  ended.catch(() => {});
  await frames("", async png => {
    const len = Buffer.alloc(4); len.writeUInt32BE(png.length);
    enc.stdin.write(len);
    if (!enc.stdin.write(png)) await timed(Promise.race([new Promise(r => enc.stdin.once("drain", r)), ended]), "the encoder");
  });
  enc.stdin.end(); await timed(ended, "the encoder");
  copyFileSync(part, out);
}

for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(sig, () => {
  for (const c of children) c.kill("SIGKILL");
  rmSync(work, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  process.exit(1);
});

try {
  await openBrowser();
  const size = file => console.log(`${file}: ${(readFileSync(file).length / 1e6).toFixed(2)} MB`);
  if (kind === "gif") for (const [cut, file] of gifs) { await gif(cut, file); size(file); }
  else { await mp4(); size(out); }
} catch (e) { console.error(e.message); process.exitCode = 1; } finally {
  for (const c of children) if (c.exitCode === null && c.signalCode === null) { const gone = new Promise(r => c.once("exit", r)); c.kill("SIGKILL"); await gone; }
  rmSync(work, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  process.exit();
}
