// Records the live Warden demo frame by frame, so motion is smooth whatever the capture speed.
//
// Cursor glides and scrolling advance a virtual clock by exactly 1/30 s per frame. Waiting for the site is captured in
// real time, and trimmed to 1.2 s when the network is slow. The page's own 2.5 s refresh timer is off, because its clock
// would race while frames are being captured; nothing else about the page is changed.
//
//   node record.mjs <chrome-exe> <out-dir> [url]
import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync, rmSync } from 'node:fs'

const [chrome, out, base = 'https://warden-livid.vercel.app/ui/'] = process.argv.slice(2)
const W = 1280, H = 600, DSF = 2.4, FPS = 30

rmSync(out, { recursive: true, force: true })
mkdirSync(`${out}/frames`, { recursive: true })
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

const proc = spawn(chrome, ['--headless', '--remote-debugging-port=9347', `--window-size=${W},${H}`, '--hide-scrollbars',
  '--force-color-profile=srgb', '--user-data-dir=' + 'D:\\warden\\video\\record\\profile', 'about:blank'], { stdio: 'ignore' })
let target
for (let i = 0; i < 80 && !target; i++) {
  await sleep(250)
  try { target = (await (await fetch('http://127.0.0.1:9347/json')).json()).find((t) => t.type === 'page') } catch {}
}
const ws = new WebSocket(target.webSocketDebuggerUrl)
await new Promise((r) => ws.addEventListener('open', r))
let id = 0
const pending = new Map()
ws.addEventListener('message', (m) => {
  const d = JSON.parse(m.data)
  if (d.id && pending.has(d.id)) { pending.get(d.id)(d.result ?? d.error); pending.delete(d.id) }
})
const send = (method, params = {}) => new Promise((r) => { pending.set(++id, r); ws.send(JSON.stringify({ id, method, params })) })
const js = async (expression) => (await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true }))?.result?.value

// ---------------------------------------------------------------- frames and the clock
const frames = []
const marks = []
let clock = 0
async function shot() {
  const s = await send('Page.captureScreenshot', { format: 'jpeg', quality: 92, optimizeForSpeed: true })
  const file = `${String(frames.length).padStart(5, '0')}.jpg`
  writeFileSync(`${out}/frames/${file}`, Buffer.from(s.data, 'base64'))
  return file
}
async function frame(n = 1) {                     // scripted: exactly n/30 s of video
  const file = await shot()
  frames.push({ file, dur: n / FPS })
  clock += n / FPS
}
async function live(seconds, until = null) {      // real time: each frame covers the time it really took
  const t0 = Date.now(), first = frames.length
  for (;;) {
    const t = Date.now()
    const file = await shot()
    if (until && await js(until)) { const dur = (Date.now() - t) / 1000; frames.push({ file, dur }); clock += dur; break }
    const dur = (Date.now() - t) / 1000
    frames.push({ file, dur }); clock += dur
    if (!until && Date.now() - t0 >= seconds * 1000) break
    if (until && Date.now() - t0 > 60000) throw new Error('timed out: ' + until)
  }
  // a slow network is not part of the story: a wait over 1.2 s is squeezed to 1.2 s
  const got = frames.slice(first), total = got.reduce((n, f) => n + f.dur, 0)
  if (until && total > 1.2) { got.forEach((f) => { f.dur *= 1.2 / total }); clock += 1.2 - total }
}
const mark = (name) => { marks.push({ name, t: +clock.toFixed(3) }); console.log(name.padEnd(10), clock.toFixed(1)) }

// ---------------------------------------------------------------- the cursor and input
const CURSOR = `(() => {
  const add = () => {
    if (document.getElementById('__cur')) return
    const c = document.createElement('div'); c.id = '__cur'
    c.innerHTML = '<svg width="24" height="24" viewBox="0 0 26 26"><path d="M3 2 L3 21 L8 16.5 L11.5 24 L15 22.5 L11.6 15.2 L18.5 15.2 Z" fill="#111" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>'
    c.style.cssText = 'position:fixed;left:0;top:0;z-index:2147483647;pointer-events:none;filter:drop-shadow(0 1px 1px rgba(0,0,0,.25));transform:translate(' + (window.__cx ?? 1100) + 'px,' + (window.__cy ?? 620) + 'px)'
    document.documentElement.appendChild(c)
  }
  window.__cur = (x, y, s) => { window.__cx = x; window.__cy = y; add(); const c = document.getElementById('__cur'); c.style.transform = 'translate(' + x + 'px,' + y + 'px) scale(' + (s || 1) + ')' }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', add); else add()
})()`
let cx = 1100, cy = 620
async function glide(x, y, seconds = 0.7) {
  const n = Math.max(8, Math.round(seconds * FPS)), x0 = cx, y0 = cy
  for (let i = 1; i <= n; i++) {
    const p = i / n, e = p < 0.5 ? 4 * p ** 3 : 1 - (-2 * p + 2) ** 3 / 2
    const x1 = x0 + (x - x0) * e, y1 = y0 + (y - y0) * e - Math.sin(Math.PI * p) * Math.min(30, Math.hypot(x - x0, y - y0) * 0.06)
    await js(`window.__cur(${x1}, ${y1})`)
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: x1, y: y1 })
    await frame()
  }
  cx = x; cy = y
}
async function where(selector) {
  return js(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return null;
    const r = el.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2, l: r.left, t: r.top, w: r.width, h: r.height } })()`)
}
async function click(selector, seconds = 0.7, dx = 0) {
  let p = await where(selector)
  if (!p) throw new Error('not found: ' + selector)
  if (p.t < 70 || p.t + p.h > H - 40) {          // off screen: scroll it to the middle first, on camera
    await scrollBy(p.y - H / 2, 0.9)
    p = await where(selector)
  }
  await glide(p.x + dx, p.y, seconds)
  await frame(4)
  await js(`window.__cur(${cx}, ${cy}, 0.85)`)
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: cx, y: cy, button: 'left', clickCount: 1 })
  await frame(2)
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: cx, y: cy, button: 'left', clickCount: 1 })
  await js(`window.__cur(${cx}, ${cy}, 1)`)
  await frame(2)
}
async function scrollBy(dy, seconds = 1.2) {
  const n = Math.round(seconds * FPS), y0 = await js('scrollY')
  for (let i = 1; i <= n; i++) {
    const p = i / n, e = p < 0.5 ? 2 * p * p : 1 - (-2 * p + 2) ** 2 / 2
    await js(`scrollTo(0, ${y0 + dy * e})`)
    await frame()
  }
}
// ---------------------------------------------------------------- the take
const save = () => writeFileSync(`${out}/frames.json`, JSON.stringify({ fps: FPS, size: [W * DSF, H * DSF], frames, marks }, null, 1))
process.on('unhandledRejection', (e) => { save(); console.error(e); process.exit(1) })
const button = (n) => `#demo-buttons button:nth-child(${n})`
const top = async (sel, i = 0) => js(`document.querySelectorAll(${JSON.stringify(sel)})[${i}].getBoundingClientRect().top`)
await send('Page.enable')
await send('Runtime.enable')
await send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: DSF, mobile: false })
await send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.setInterval = () => 0;' + CURSOR })
await send('Page.navigate', { url: base })
for (let i = 0; i < 100 && !(await js(`!!document.querySelector('${button(5)}')`)); i++) await sleep(200)
await sleep(800)
cx = 760; cy = 420
await js(`window.__cur(${cx}, ${cy})`)

mark('home')
await frame(50)
await click(button(1), 1.0)
mark('click1')
await live(0, `document.querySelectorAll('#feed .row').length === 2 && !document.querySelector('${button(1)}').disabled`)
mark('held')
await frame(20)
await glide(470, 372, 0.8)
await frame(66)
const h3 = '.detail h3'
await scrollBy((await top(h3, 1)) - 60, 1.3)       // why, and where the values came from
mark('source')
await glide(980, 320, 0.8)
await frame(120)
await scrollBy((await top('.said')) - 200, 1.2)    // what it said, what it thought
mark('said')
await glide(1190, 380, 0.7)
await frame(165)
await scrollBy(-(await js('scrollY')), 1.1)
await click(button(5), 0.8)
mark('click2')
await live(0, `document.querySelectorAll('#feed .row').length === 4 && !document.querySelector('${button(5)}').disabled`)
mark('blocked')
await frame(24)
await scrollBy((await top('#feed .row')) - 70, 1.0)
await glide(1000, 236, 0.8)
mark('bcc')
await frame(105)
await scrollBy(-(await js('scrollY')), 0.9)
await click('.tabs button[data-view="reports"]', 0.8)
await live(0, `document.querySelectorAll('.tile').length > 3`)
mark('report')
await glide(640, 470, 0.8)
await frame(150)
mark('end')
save()
ws.close(); proc.kill()
console.log(`saved ${frames.length} frames, ${clock.toFixed(1)} s`)
