// Runs the scripts of an exported topology file (the offline viewer) against
// a stand-in page, does what a person would do in Path Mode, and prints, as
// JSON, the trace requests the viewer hands its path tracer ("asked") and what
// each "look" step saw ("seen"). viewer_harness.py runs it for a test.
//
//   node viewer_harness.js <exported.html> '<steps as JSON>' ['<users as JSON>']
//
// Steps, in order: {"set": {id: text}} types into each named traffic box
// (p-proto, p-port, p-user) and leaves it, {"pick": text} types into the
// subnet box (a listed subnet is picked at once), {"enter": text} types and
// presses Enter, {"click": n} clicks the n-th place offered under the box (-1:
// the last), {"device": label} finds a device in the search box and clicks it,
// {"look": true} notes what the page shows. A step may do several, in this
// order. Path Mode is turned on first, unless the file opened with a path.
// The tracer itself is not run: the worker the viewer starts is a stand-in
// that says it is ready and keeps each request it is sent. Given users, the
// name of the connected user of each address, it also answers each request as
// allowed, from the user asked about or else the one of the source.
'use strict';
const fs = require('fs');
const vm = require('vm');

const html = fs.readFileSync(process.argv[2], 'utf8');
const steps = JSON.parse(process.argv[3]);
const users = process.argv[4] ? JSON.parse(process.argv[4]) : null;

function Element(tag) {
  this.tagName = String(tag).toUpperCase();
  this.children = [];
  this.attributes = {};
  this.listeners = {};
  this.style = {};
  this.dataset = {};
  this.value = '';
  this.className = '';
  this.text = '';
  const el = this;
  this.classList = {
    names: {},
    add(name) { this.names[name] = true; },
    remove(name) { delete this.names[name]; },
    contains(name) { return !!this.names[name]; },
    toggle(name, on) {
      const next = on === undefined ? !this.names[name] : !!on;
      if (next) this.names[name] = true; else delete this.names[name];
      return next;
    },
  };
  Object.defineProperty(this, 'textContent', {
    get() { return el.text + el.children.map((c) => c.textContent).join(''); },
    set(value) { el.children = []; el.text = String(value); },
  });
  Object.defineProperty(this, 'innerHTML', {
    get() { return el.text; },
    set(value) { el.children = []; el.text = String(value); },
  });
  Object.defineProperty(this, 'firstChild', { get() { return el.children[0] || null; } });
  Object.defineProperty(this, 'lastChild', { get() { return el.children[el.children.length - 1] || null; } });
  Object.defineProperty(this, 'childNodes', { get() { return el.children; } });
}
Element.prototype = {
  clientWidth: 1200, clientHeight: 800, offsetWidth: 1200, offsetHeight: 800, scrollTop: 0, scrollHeight: 0,
  appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
  insertBefore(child, before) {
    const at = this.children.indexOf(before);
    this.children.splice(at < 0 ? this.children.length : at, 0, child);
    child.parentNode = this;
    return child;
  },
  removeChild(child) { this.children = this.children.filter((c) => c !== child); return child; },
  remove() { if (this.parentNode) this.parentNode.removeChild(this); },
  setAttribute(name, value) { this.attributes[name] = String(value); },
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; },
  removeAttribute(name) { delete this.attributes[name]; },
  hasAttribute(name) { return name in this.attributes; },
  addEventListener(type, handler) { (this.listeners[type] = this.listeners[type] || []).push(handler); },
  removeEventListener() {},
  querySelector() { return null; },
  querySelectorAll() { return []; },
  getBoundingClientRect() { return { left: 0, top: 0, right: 1200, bottom: 800, width: 1200, height: 800 }; },
  getContext() { return drawing; },
  contains() { return false; },
  focus() {}, blur() {}, click() { fire(this, 'click'); }, select() {}, scrollIntoView() {},
  setPointerCapture() {}, releasePointerCapture() {},
};
// A canvas context that takes every call and draws nothing.
const drawing = new Proxy({}, {
  get(kept, name) {
    if (name === 'measureText') return (text) => ({ width: String(text).length * 6 });
    if (name in kept) return kept[name];
    return () => drawing;
  },
  set(kept, name, value) { kept[name] = value; return true; },
});
function fire(el, type, event) {
  const ev = Object.assign({ type: type, target: el, preventDefault() {}, stopPropagation() {} }, event);
  (el.listeners[type] || []).slice().forEach((handler) => handler.call(el, ev));
}

// The page: every element the file's markup gives an id, a script block with
// the text it holds. Tags are read in order as a browser reads them: names in
// any case, comments skipped, and a script's text (which may hold markup) runs
// to its end tag, "</script >" included.
const byId = {};
const tracerFiles = [];
const scripts = [];
const lower = html.toLowerCase();
function endOf(mark, from) {
  const at = html.indexOf(mark, from);
  return at < 0 ? html.length : at + mark.length;
}
function scriptEnd(from) {
  let at = lower.indexOf('</script', from);
  while (at >= 0 && !' \t\r\n\f/>'.includes(lower.charAt(at + 8))) at = lower.indexOf('</script', at + 8);
  return at < 0 ? html.length : at;
}
for (let at = html.indexOf('<'); at >= 0; at = html.indexOf('<', at)) {
  if (html.startsWith('<!--', at)) { at = endOf('-->', at + 4); continue; }
  const name = /^[a-z][a-z0-9]*/.exec(lower.slice(at + 1, at + 33));
  if (!name) { at += 1; continue; }
  const next = endOf('>', at);
  const tag = html.slice(at, next);
  const id = /\sid="([^"]+)"/i.exec(tag);
  at = next;
  if (name[0] !== 'script') {
    if (!id || byId[id[1]]) continue;
    const hint = /\splaceholder="([^"]*)"/i.exec(tag);
    byId[id[1]] = new Element(name[0]);
    byId[id[1]].placeholder = hint ? hint[1] : '';
    continue;
  }
  const end = scriptEnd(next);
  const block = new Element('script');
  block.text = html.slice(next, end);
  if (id) byId[id[1]] = block;
  const file = /\sdata-tracer-file="([^"]+)"/i.exec(tag);
  if (file) { block.attributes['data-tracer-file'] = file[1]; tracerFiles.push(block); }
  if (!/\stype=/i.test(tag)) scripts.push(block.text);
  at = endOf('>', end);
}

const asked = [];
function Worker() {
  const worker = this;
  const say = (data) => setTimeout(() => worker.onmessage({ data: data }), 0);
  this.postMessage = function (msg) {
    if (msg.type === 'init') say({ type: 'ready', load_ms: 0, build_ms: 0 });
    if (msg.type !== 'trace') return;
    asked.push(msg.request);
    if (users) say({ type: 'result', id: msg.id, result: JSON.stringify(allowed(msg.request)), ms: 1 });
  };
  this.terminate = function () {};
}
function allowed(request) {
  return {
    applies: true, verdict: 'allowed', summary: 'sent', source_user: request.source_user || users[request.source] || '',
    source: { address: request.source }, destination: { address: request.destination },
    request: { verdict: 'allowed', summary: 'sent', hops: [] },
  };
}

const page = {
  console: console,
  setTimeout: setTimeout, clearTimeout: clearTimeout, setInterval: setInterval, clearInterval: clearInterval,
  performance: performance,
  getComputedStyle() { return { getPropertyValue() { return ''; } }; },
  requestAnimationFrame() { return 0; },
  cancelAnimationFrame() {},
  devicePixelRatio: 1, innerWidth: 1200, innerHeight: 800,
  matchMedia() { return { matches: false, addEventListener() {}, addListener() {} }; },
  addEventListener() {}, removeEventListener() {},
  navigator: { userAgent: 'viewer-harness', platform: '' },
  location: { href: 'file:///exported.html', hash: '', search: '' },
  Worker: Worker,
  Blob: function Blob(parts) { this.parts = parts; },
  URL: { createObjectURL() { return 'blob:viewer-harness'; }, revokeObjectURL() {} },
  document: {
    body: new Element('body'),
    documentElement: new Element('html'),
    getElementById(id) { return byId[id] || null; },
    createElement(tag) { return new Element(tag); },
    createTextNode(text) { const node = new Element('#text'); node.text = String(text); return node; },
    querySelectorAll(selector) { return selector === 'script[data-tracer-file]' ? tracerFiles : []; },
    querySelector() { return null; },
    addEventListener() {}, removeEventListener() {},
  },
};
page.window = page;
page.self = page;
vm.createContext(page);
scripts.forEach((source, at) => vm.runInContext(source, page, { filename: 'exported-script-' + at + '.js' }));

// Timers of 0 run in the order they were set, so this many turns let the
// stand-in tracer start and answer whatever the machine is busy with.
async function settle() {
  for (let turn = 0; turn < 12; turn++) await new Promise((resolve) => setTimeout(resolve, 0));
}
function need(id) {
  if (!byId[id]) throw new Error('the exported file has no element "' + id + '"');
  return byId[id];
}
function within(el) { return [el].concat(...el.children.map(within)); }
// What the page shows of Path Mode: the places offered under the subnet box
// (title and detail), the entries of its list, and the panel with its leg
// headings and its table rows as cells.
function look() {
  const shown = within(need('p-body'));
  return {
    offered: need('p-hosts').children.map((row) => [row.text, row.children.map((c) => c.textContent).join('')]),
    // A keyboard reaches and picks a button, not a plain element.
    offered_tags: need('p-hosts').children.map((row) => row.tagName),
    options: need('subnet-options').children.map((option) => option.value),
    placeholder: need('p-subnet').placeholder,
    headings: shown.filter((el) => el.tagName === 'SUMMARY').map((el) => el.textContent),
    rows: shown.filter((el) => el.tagName === 'TR').map((row) => row.children.map((cell) => cell.textContent)),
    text: need('p-body').textContent,
  };
}
// The search looks a moment after the typing stops, then lists the devices.
async function clickDevice(label) {
  need('q').value = label;
  fire(need('q'), 'input');
  await new Promise((resolve) => setTimeout(resolve, 200));
  const row = need('list').children.find((item) => item.children[0] && item.children[0].textContent === label);
  if (!row) throw new Error('the search finds no device "' + label + '"');
  fire(row, 'click');
}
async function run() {
  const seen = [];
  if (!need('btn-path').classList.contains('on')) fire(need('btn-path'), 'click');
  const box = need('p-subnet');
  for (const step of steps) {
    Object.keys(step.set || {}).forEach((id) => { need(id).value = step.set[id]; fire(need(id), 'change'); });
    if ('pick' in step) { box.value = step.pick; fire(box, 'input'); }
    if ('enter' in step) { box.value = step.enter; fire(box, 'keydown', { key: 'Enter' }); }
    if ('click' in step) {
      const row = need('p-hosts').children.at(step.click);
      if (!row) throw new Error('no place ' + step.click + ' is offered under the subnet box');
      fire(row, 'mousedown');
      fire(row, 'click');
    }
    if ('device' in step) await clickDevice(step.device);
    await settle();
    if (step.look) seen.push(look());
  }
  await settle();
  process.stdout.write(JSON.stringify({ asked: asked, seen: seen }));
  process.exit(0);
}
run().catch((err) => { process.stderr.write(String((err && err.stack) || err) + '\n'); process.exit(1); });
