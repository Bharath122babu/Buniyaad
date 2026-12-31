/*
 * Test harness for ff/devices/browser/node_backend.py: runs the real indexer.js on static HTML in
 * jsdom, driven over stdin/stdout with one JSON object per line.
 *
 *   request  {"id": 1, "cmd": "load", "tab": "t1", "url": "...", "html": "..."}
 *   response {"id": 1, "ok": true, "result": {...}}  or  {"id": 1, "ok": false, "error": "..."}
 *
 * jsdom has no layout engine, so this harness installs a small, deterministic block layout: every
 * rendered element is a full-width box stacked under the previous one; a leaf with text or a form
 * control is 20px tall unless its CSS gives a pixel height; hidden elements have an empty box. The
 * viewport is jsdom's 1024x768, and window scrolling moves the boxes. That is enough to exercise the
 * indexer's visibility, in-viewport and pages-above/below logic for real.
 *
 * Fixture pages run their own scripts (runScripts: "dangerously"). This backend exists for tests on
 * fixture HTML written for them and must never load untrusted pages.
 */
'use strict';
const fs = require('fs');
const path = require('path');
const readline = require('readline');

const jsdomDir = process.argv[2];
const indexerPath = process.argv[3];
const {JSDOM, VirtualConsole} = require(path.join(jsdomDir, 'jsdom'));
const INDEXER = fs.readFileSync(indexerPath, 'utf8').trim().replace(/;\s*$/, '');

const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'HEAD', 'META', 'LINK', 'TITLE']);
const CONTROLS = new Set(['INPUT', 'BUTTON', 'SELECT', 'IMG']);
const tabs = new Map();

function px(value) {
  const m = /^(-?\d+(?:\.\d+)?)px$/.exec(String(value || '').trim());
  return m ? parseFloat(m[1]) : null;
}

// ---- fake layout ---------------------------------------------------------------------------------

function installLayout(win, viewportH) {
  if (win.__ffLayout) {
    win.__ffLayout.vh = viewportH;
    return win.__ffLayout;
  }
  const L = {rects: new WeakMap(), scrollY: 0, pageH: 0, vh: viewportH, vw: win.innerWidth || 1024};
  win.__ffLayout = L;
  const proto = win.Element.prototype;
  proto.getBoundingClientRect = function () {
    const r = L.rects.get(this);
    const top = r ? r.top - L.scrollY : 0;
    const h = r ? r.height : 0;
    const w = r ? L.vw : 0;
    return {x: 0, y: top, left: 0, top: top, width: w, height: h, right: w, bottom: top + h, toJSON() { return this; }};
  };
  Object.defineProperty(proto, 'scrollHeight', {configurable: true, get() {
    if (this === win.document.documentElement || this === win.document.body) return Math.max(L.pageH, L.vh);
    const r = L.rects.get(this);
    return r ? r.height : 0;
  }});
  Object.defineProperty(proto, 'clientHeight', {configurable: true, get() {
    if (this === win.document.documentElement) return L.vh;
    const r = L.rects.get(this);
    return r ? r.height : 0;
  }});
  const getY = () => L.scrollY;
  Object.defineProperty(win, 'scrollY', {configurable: true, get: getY});
  Object.defineProperty(win, 'pageYOffset', {configurable: true, get: getY});
  Object.defineProperty(win, 'innerHeight', {configurable: true, get: () => L.vh});
  const clamp = (y) => Math.max(0, Math.min(y, Math.max(0, L.pageH - L.vh)));
  win.scrollTo = function (x, y) {
    const target = typeof x === 'object' && x ? (x.top || 0) : (y || 0);
    L.scrollY = clamp(target);
    win.dispatchEvent(new win.Event('scroll'));
  };
  win.scrollBy = function (x, y) {
    const dy = typeof x === 'object' && x ? (x.top || 0) : (y || 0);
    win.scrollTo(0, L.scrollY + dy);
  };
  proto.scrollIntoView = function () {
    const r = L.rects.get(this);
    if (r) win.scrollTo(0, r.top);
  };
  return L;
}

function layoutDocument(win, viewportH) {
  const L = installLayout(win, viewportH);
  const doc = win.document;
  function lay(el, y) {
    if (SKIP.has(el.tagName)) return y;
    const cs = win.getComputedStyle(el);
    if (el.hidden || cs.display === 'none') { L.rects.delete(el); return y; }
    const explicit = px(el.style.height) !== null ? px(el.style.height) : px(cs.height);
    let h;
    if (el.tagName === 'IFRAME') {
      h = explicit !== null ? explicit : 150;
      prepareFrame(el, h);
    } else {
      const kids = el.shadowRoot ? [...el.shadowRoot.children, ...el.children] : [...el.children];
      if (kids.length) {
        let cy = y;
        for (const k of kids) cy = lay(k, cy);
        h = Math.max(explicit || 0, cy - y);
      } else if (explicit !== null) {
        h = explicit;
      } else if (el.tagName === 'TEXTAREA') {
        h = 40;
      } else {
        h = CONTROLS.has(el.tagName) || isEditable(el) || (el.textContent || '').trim() ? 20 : 0;
      }
    }
    L.rects.set(el, {top: y, height: h});
    return y + h;
  }
  L.pageH = doc.documentElement ? lay(doc.documentElement, 0) : 0;
  if (L.scrollY > Math.max(0, L.pageH - L.vh)) L.scrollY = Math.max(0, L.pageH - L.vh);
}

function prepareFrame(iframe, height) {
  const fw = iframe.contentWindow;
  if (!fw) return;
  if (!iframe.__ffFilled) {
    iframe.__ffFilled = true;
    const src = iframe.getAttribute('srcdoc');
    if (src !== null) {
      const fd = fw.document;
      fd.open();
      fd.write(src);
      fd.close();
    }
    const tab = tabOfWindow(iframe.ownerDocument.defaultView);
    if (tab) instrumentWindow(fw, tab);
  }
  layoutDocument(fw, height);
}

function tabOfWindow(win) {
  for (const t of tabs.values()) if (t.windows.has(win)) return t;
  return null;
}

// ---- dialogs, popups and form submissions ---------------------------------------------------------

function instrumentWindow(win, tab) {
  tab.windows.add(win);
  function dialog(type, message, defaultText) {
    const arm = tab.arm;
    tab.arm = null;
    const text = String(message === undefined ? '' : message).slice(0, 500);
    let accept = !!(arm && arm.accept);
    let needsApproval = false;
    if (accept && arm.refuse && arm.refuse.test(text)) { accept = false; needsApproval = true; }
    tab.events.push({kind: 'dialog', type: type, message: text, accepted: accept, needs_approval: needsApproval});
    if (type === 'prompt') return accept ? (arm.text !== null && arm.text !== undefined ? arm.text : (defaultText || '')) : null;
    return accept;
  }
  win.alert = (m) => { dialog('alert', m); };
  win.confirm = (m) => dialog('confirm', m);
  win.prompt = (m, d) => dialog('prompt', m, d);
  win.open = (url) => {
    tab.pending.open.push(new win.URL(String(url || 'about:blank'), win.location.href).href);
    return null;
  };
  win.addEventListener('submit', (e) => {
    if (e.defaultPrevented) return;
    const form = e.target;
    const fields = {};
    for (const el of form.elements) {
      if (!el.name || el.disabled) continue;
      const t = (el.getAttribute('type') || '').toLowerCase();
      if ((t === 'checkbox' || t === 'radio') && !el.checked) continue;
      if (t === 'submit' || t === 'button' || t === 'image' || t === 'reset') continue;
      fields[el.name] = t === 'password' ? '<hidden>' : String(el.value);
    }
    tab.pending.submitted.push({action: form.action, method: (form.getAttribute('method') || 'get').toLowerCase(),
      fields: fields, submitter: e.submitter ? (e.submitter.getAttribute('name') || e.submitter.textContent.trim()) : null});
  });
}

// ---- element helpers ------------------------------------------------------------------------------

function deepQuery(doc, selector) {
  const hit = doc.querySelector(selector);
  if (hit) return hit;
  for (const el of doc.querySelectorAll('*')) {
    if (el.shadowRoot) {
      const inner = deepQuery(el.shadowRoot, selector);
      if (inner) return inner;
    }
    if (el.tagName === 'IFRAME' && el.contentDocument) {
      const inner = deepQuery(el.contentDocument, selector);
      if (inner) return inner;
    }
  }
  return null;
}

function byRef(tab, ref) {
  if (!/^e\d{1,7}$/.test(String(ref))) throw new Error('bad ref');
  const el = deepQuery(tab.dom.window.document, '[data-ff-ref="' + ref + '"]');
  if (!el) throw new Error('element ' + ref + ' is not on the page');
  return el;
}

function activeElement(doc) {
  let a = doc.activeElement;
  for (let i = 0; a && i < 20; i++) {
    if (a.shadowRoot && a.shadowRoot.activeElement) { a = a.shadowRoot.activeElement; continue; }
    if (a.tagName === 'IFRAME' && a.contentDocument && a.contentDocument.activeElement &&
        a.contentDocument.activeElement !== a.contentDocument.body) { a = a.contentDocument.activeElement; continue; }
    break;
  }
  return a;
}

function isEditable(el) {
  const ce = el.getAttribute('contenteditable');
  return ce !== null && (ce === '' || ce === 'true' || ce === 'plaintext-only');
}

function fire(el, type, init) {
  const w = el.ownerDocument.defaultView;
  const Ctor = type.startsWith('key') ? w.KeyboardEvent : (type === 'click' || type.startsWith('mouse')) ? w.MouseEvent : w.Event;
  return el.dispatchEvent(new Ctor(type, Object.assign({bubbles: true, cancelable: true, composed: true}, init || {})));
}

function closestAnchor(el) {
  for (let n = el; n; n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null) {
    if (n.tagName === 'A' && n.hasAttribute('href')) return n;
  }
  return null;
}

function click(tab, el) {
  if (typeof el.focus === 'function') el.focus();
  fire(el, 'mousedown');
  fire(el, 'mouseup');
  const notPrevented = fire(el, 'click');
  const a = closestAnchor(el);
  if (!notPrevented || !a) return;
  const url = new URL(a.href);
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return;
  const here = new URL(a.ownerDocument.defaultView.location.href);
  if (url.hash && url.origin + url.pathname + url.search === here.origin + here.pathname + here.search) return;
  if (a.hasAttribute('download')) {
    tab.pending.downloads.push({url: url.href, name: a.getAttribute('download') || url.pathname.split('/').pop()});
  } else if ((a.getAttribute('target') || '').toLowerCase() === '_blank') {
    tab.pending.open.push(url.href);
  } else if (a.ownerDocument === tab.dom.window.document) {
    tab.pending.navigate = url.href;
  }
}

function implicitSubmit(el) {
  const form = el.form;
  if (!form) return;
  for (const c of form.elements) {
    const t = (c.getAttribute('type') || (c.tagName === 'BUTTON' ? 'submit' : '')).toLowerCase();
    if ((c.tagName === 'BUTTON' && t === 'submit') || (c.tagName === 'INPUT' && (t === 'submit' || t === 'image'))) {
      if (!c.disabled) fire(c, 'click');
      return;
    }
  }
  fire(form, 'submit');
}

function pressKey(tab, el, key) {
  const notPrevented = fire(el, 'keydown', {key: key});
  if (notPrevented) {
    const tag = el.tagName;
    const t = (el.getAttribute && (el.getAttribute('type') || '').toLowerCase()) || '';
    if (key === 'Enter') {
      if (tag === 'INPUT' && !['button', 'submit', 'reset', 'checkbox', 'radio', 'file', 'image'].includes(t)) implicitSubmit(el);
      else if (tag === 'BUTTON' || tag === 'A' || (tag === 'INPUT' && ['button', 'submit', 'image', 'reset'].includes(t))) click(tab, el);
    } else if (key === ' ' && (tag === 'BUTTON' || (tag === 'INPUT' && ['button', 'submit', 'checkbox', 'radio'].includes(t)))) {
      click(tab, el);
    }
  }
  fire(el, 'keyup', {key: key});
}

// ---- commands -------------------------------------------------------------------------------------

function freshPending() {
  return {navigate: null, open: [], downloads: [], submitted: []};
}

function takePending(tab) {
  const p = tab.pending;
  tab.pending = freshPending();
  return p;
}

function relayout(tab) {
  const win = tab.dom.window;
  layoutDocument(win, 768);
}

const commands = {
  load(msg) {
    const old = tabs.get(msg.tab);
    if (old) old.dom.window.close();
    const vc = new VirtualConsole();   // page console and jsdom's "not implemented" notices are dropped
    const tab = {windows: new Set(), events: old ? old.events : [], arm: old ? old.arm : null, pending: freshPending(), dom: null};
    tabs.set(msg.tab, tab);
    tab.dom = new JSDOM(msg.html, {url: msg.url, runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole: vc,
      beforeParse(win) { instrumentWindow(win, tab); }});
    relayout(tab);
    return {url: tab.dom.window.location.href};
  },
  close(msg) {
    const tab = tabs.get(msg.tab);
    if (tab) { tab.dom.window.close(); tabs.delete(msg.tab); }
    return {};
  },
  eval(msg, tab) {
    relayout(tab);
    const api = tab.dom.window.eval(INDEXER);
    if (typeof api[msg.op] !== 'function') throw new Error('unknown indexer op ' + msg.op);
    return api[msg.op](msg.arg || {});
  },
  click(msg, tab) {
    relayout(tab);
    click(tab, byRef(tab, msg.ref));
    return takePending(tab);
  },
  type(msg, tab) {
    relayout(tab);
    const el = byRef(tab, msg.ref);
    el.focus();
    if (isEditable(el)) {
      if (msg.clear) el.textContent = '';
      el.textContent += msg.text;
    } else {
      if (msg.clear) el.value = '';
      el.value += msg.text;
    }
    fire(el, 'input');
    fire(el, 'change');
    if (msg.submit) pressKey(tab, el, 'Enter');
    return takePending(tab);
  },
  select(msg, tab) {
    relayout(tab);
    const el = byRef(tab, msg.ref);
    if (el.tagName !== 'SELECT') throw new Error('element is not a select');
    const wanted = new Set(msg.values.map(String));
    const matched = [];
    for (const o of el.options) {
      const hit = wanted.has(o.value) || wanted.has(o.label) || wanted.has(o.text.trim());
      if (hit && (el.multiple || matched.length === 0)) { o.selected = true; matched.push(o.value); }
      else if (el.multiple) o.selected = false;
    }
    if (!matched.length) throw new Error('no option matches ' + JSON.stringify(msg.values));
    fire(el, 'input');
    fire(el, 'change');
    return Object.assign(takePending(tab), {selected: matched});
  },
  press(msg, tab) {
    relayout(tab);
    const doc = tab.dom.window.document;
    const el = activeElement(doc) || doc.body;
    pressKey(tab, el, msg.key);
    return takePending(tab);
  },
  scroll(msg, tab) {
    relayout(tab);
    const win = tab.dom.window;
    const L = win.__ffLayout;
    const dy = msg.pages * L.vh;
    if (msg.ref) {
      const el = byRef(tab, msg.ref);
      el.scrollTop = (el.scrollTop || 0) + dy;
      fire(el, 'scroll');
    } else {
      win.scrollBy(0, dy);
    }
    return takePending(tab);
  },
  has_text(msg, tab) {
    const body = tab.dom.window.document.body;
    return {found: !!body && body.textContent.toLowerCase().includes(String(msg.text).toLowerCase())};
  },
  arm(msg, tab) {
    tab.arm = {accept: !!msg.accept, text: msg.text === undefined ? null : msg.text,
      refuse: msg.refuse ? new RegExp(msg.refuse, 'i') : null};
    return {};
  },
  upload(msg, tab) {
    const el = byRef(tab, msg.ref);
    el.setAttribute('data-ff-uploaded', msg.name);
    fire(el, 'change');
    return takePending(tab);
  },
  disarm(msg, tab) {
    tab.arm = null;
    return {};
  },
  info(msg, tab) {
    const win = tab.dom.window;
    return {url: win.location.href, title: win.document.title || ''};
  },
  events(msg, tab) {
    const out = tab.events;
    tab.events = [];
    return {events: out};
  }
};

const rl = readline.createInterface({input: process.stdin});
rl.on('line', (line) => {
  let msg;
  try { msg = JSON.parse(line); } catch (e) { return; }
  let reply;
  try {
    const fn = commands[msg.cmd];
    if (!fn) throw new Error('unknown command ' + msg.cmd);
    let tab = null;
    if (msg.cmd !== 'load' && msg.cmd !== 'close') {
      tab = tabs.get(msg.tab);
      if (!tab) throw new Error('no tab ' + msg.tab);
    }
    reply = {id: msg.id, ok: true, result: fn(msg, tab)};
  } catch (e) {
    reply = {id: msg.id, ok: false, error: String(e && e.message || e)};
  }
  process.stdout.write(JSON.stringify(reply) + '\n');
});
rl.on('close', () => process.exit(0));
