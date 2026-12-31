/*
 * Founders Factory v5 page indexer (ff/devices/browser/indexer.js).
 *
 * Design sources, re-implemented here (no code copied):
 *   - browser-use 0.11 (MIT): page state with pages above/below, page stats, indexed interactive
 *     elements, elements new since the last state marked, interactive detection order
 *     (tags, event-handler attributes and tabindex, ARIA roles, contenteditable, cursor:pointer last).
 *   - Playwright MCP (Apache-2.0): stable element refs of the form "e12", and roles and accessible
 *     names in the spirit of the accessibility snapshot.
 *
 * Contract: evaluating this file (it is one expression) yields the API object
 *   {version, index(opts), find(opts), describe(opts), describeActive(), text(opts)}.
 * The Python side evaluates it as `(<this file>)[op](arg)`, so it must stay a single expression with
 * no trailing semicolon. It is stateless code: state that must survive between calls (the ref
 * counter, the element -> ref cache, the refs seen in the last committed index) lives on the top
 * window under a non-enumerable property and is reset by every navigation.
 *
 * Refs: each interactive element gets `data-ff-ref="eN"`; same-origin iframes get
 * `data-ff-frame="fN"`. A ref stays the same while the element's role and name are unchanged; when
 * either changes the element gets a new ref. Attributes on elements that are no longer interactive
 * are removed, so a ref names at most one element.
 *
 * Page text read by this script is untrusted data. Nothing here acts on it.
 */
(function () {
  'use strict';
  var VERSION = 1;
  var STATE_KEY = '__ffIndexerState';
  var TOP = window;

  var ARIA_INTERACTIVE = {
    button: 1, link: 1, checkbox: 1, radio: 1, 'switch': 1, tab: 1, menuitem: 1, menuitemcheckbox: 1,
    menuitemradio: 1, option: 1, combobox: 1, textbox: 1, searchbox: 1, slider: 1, spinbutton: 1,
    listbox: 1, treeitem: 1
  };
  var NAME_FROM_CONTENT = {
    button: 1, link: 1, checkbox: 1, radio: 1, 'switch': 1, tab: 1, menuitem: 1, menuitemcheckbox: 1,
    menuitemradio: 1, option: 1, treeitem: 1, heading: 1, cell: 1, generic: 1, img: 0
  };
  var HANDLER_ATTRS = ['onclick', 'onmousedown', 'onmouseup', 'ondblclick', 'onkeydown', 'onkeyup',
    'onkeypress', 'onpointerdown', 'onpointerup', 'ontouchstart'];
  var SKIP_TAGS = {SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, TEMPLATE: 1, HEAD: 1, META: 1, LINK: 1, TITLE: 1};
  var BLOCK_TAGS = {P: 1, DIV: 1, LI: 1, UL: 1, OL: 1, TR: 1, TABLE: 1, SECTION: 1, ARTICLE: 1, HEADER: 1,
    FOOTER: 1, NAV: 1, MAIN: 1, ASIDE: 1, FORM: 1, FIELDSET: 1, H1: 1, H2: 1, H3: 1, H4: 1, H5: 1, H6: 1,
    BR: 1, HR: 1, DT: 1, DD: 1, BLOCKQUOTE: 1, PRE: 1, FIGURE: 1, LABEL: 1, DETAILS: 1, SUMMARY: 1};
  var TEXT_INPUT_TYPES = {text: 1, email: 1, tel: 1, url: 1, search: 1, password: 1, number: 1, '': 1,
    date: 1, time: 1, 'datetime-local': 1, month: 1, week: 1};
  var NAME_MAX = 80;

  function state() {
    var s = TOP[STATE_KEY];
    if (s && s.version === VERSION) return s;
    s = {version: VERSION, counter: 0, frameCounter: 0, cache: new WeakMap(), frames: new WeakMap(), prev: null};
    try {
      Object.defineProperty(TOP, STATE_KEY, {value: s, configurable: true, enumerable: false, writable: false});
    } catch (e) {
      // The page froze the window object. Refs then restart on every call; stale attributes are
      // still cleared by the walk, so a ref never names two elements.
    }
    return s;
  }

  function norm(text) {
    return (text || '').replace(/\s+/g, ' ').trim();
  }

  function clip(text, max) {
    text = norm(text);
    return text.length > max ? text.slice(0, max - 1) + '\u2026' : text;
  }

  function styleOf(el) {
    var win = el.ownerDocument && el.ownerDocument.defaultView;
    try { return win ? win.getComputedStyle(el) : null; } catch (e) { return null; }
  }

  function attr(el, name) {
    var v = el.getAttribute(name);
    return v === null ? null : v;
  }

  function isEditableRoot(el) {
    var ce = attr(el, 'contenteditable');
    if (ce === null) return false;
    ce = ce.toLowerCase();
    if (ce !== '' && ce !== 'true' && ce !== 'plaintext-only') return false;
    var p = el.parentElement;
    if (!p) return true;
    var pce = attr(p, 'contenteditable');
    return !(pce !== null && (pce === '' || pce.toLowerCase() === 'true' || pce.toLowerCase() === 'plaintext-only'));
  }

  function inputType(el) {
    return (attr(el, 'type') || 'text').toLowerCase();
  }

  function roleOf(el) {
    var explicit = norm(attr(el, 'role')).split(' ')[0].toLowerCase();
    if (explicit && explicit !== 'presentation' && explicit !== 'none') return explicit;
    switch (el.tagName) {
      case 'A': return el.hasAttribute('href') ? 'link' : 'generic';
      case 'BUTTON': case 'SUMMARY': return 'button';
      case 'SELECT': return (el.multiple || el.size > 1) ? 'listbox' : 'combobox';
      case 'TEXTAREA': return 'textbox';
      case 'IMG': return 'img';
      case 'OPTION': return 'option';
      case 'INPUT':
        var t = inputType(el);
        if (t === 'button' || t === 'submit' || t === 'reset' || t === 'image' || t === 'file' || t === 'color') return 'button';
        if (t === 'checkbox') return 'checkbox';
        if (t === 'radio') return 'radio';
        if (t === 'range') return 'slider';
        if (t === 'number') return 'spinbutton';
        if (el.hasAttribute('list')) return 'combobox';
        if (t === 'search') return 'searchbox';
        return 'textbox';
    }
    if (isEditableRoot(el)) return 'textbox';
    return 'generic';
  }

  function isDisabled(el) {
    try { if (el.matches(':disabled')) return true; } catch (e) { /* not a form control */ }
    return attr(el, 'aria-disabled') === 'true';
  }

  // Why an element is interactive, or '' when it is not.
  function interactiveReason(el, st, parentPointer, insideInteractive) {
    var tag = el.tagName;
    if (tag === 'INPUT') return inputType(el) === 'hidden' ? '' : 'tag';
    if (tag === 'BUTTON' || tag === 'SELECT' || tag === 'TEXTAREA' || tag === 'SUMMARY') return 'tag';
    if (tag === 'A' && el.hasAttribute('href')) return 'tag';
    for (var i = 0; i < HANDLER_ATTRS.length; i++) if (el.hasAttribute(HANDLER_ATTRS[i])) return 'handler';
    var tabindex = attr(el, 'tabindex');
    if (tabindex !== null && parseInt(tabindex, 10) >= 0) return 'tabindex';
    var role = norm(attr(el, 'role')).split(' ')[0].toLowerCase();
    if (ARIA_INTERACTIVE[role]) return 'role';
    if (isEditableRoot(el)) return 'contenteditable';
    if (st && st.cursor === 'pointer' && !parentPointer && !insideInteractive) return 'cursor';
    return '';
  }

  // ---- accessible names ------------------------------------------------------------------------

  function rootOf(el) {
    return el.getRootNode ? el.getRootNode() : el.ownerDocument;
  }

  function byId(el, id) {
    var root = rootOf(el);
    if (root.getElementById) return root.getElementById(id);
    try { return root.querySelector('#' + (window.CSS && CSS.escape ? CSS.escape(id) : id)); } catch (e) { return null; }
  }

  function subtreeText(node, budget) {
    var out = [];
    var left = budget;
    function walk(n) {
      if (left <= 0) return;
      if (n.nodeType === 3) {
        out.push(n.nodeValue);
        left -= n.nodeValue.length;
        return;
      }
      if (n.nodeType !== 1 && n.nodeType !== 11) return;
      if (n.nodeType === 1) {
        if (SKIP_TAGS[n.tagName]) return;
        if (attr(n, 'aria-hidden') === 'true' || n.hidden) return;
        var st = styleOf(n);
        if (st && (st.display === 'none' || st.visibility === 'hidden')) return;
        if (n.tagName === 'IMG') { out.push(' ' + (attr(n, 'alt') || '') + ' '); return; }
        if (n.tagName === 'INPUT' || n.tagName === 'SELECT' || n.tagName === 'TEXTAREA') return;
        if (n.shadowRoot) walk(n.shadowRoot);
      }
      var kids = n.childNodes;
      for (var i = 0; i < kids.length; i++) walk(kids[i]);
    }
    walk(node);
    return norm(out.join(''));
  }

  function labelText(el) {
    var parts = [];
    if (el.id) {
      var root = rootOf(el);
      var labels = root.querySelectorAll ? root.querySelectorAll('label[for]') : [];
      for (var i = 0; i < labels.length; i++) if (labels[i].getAttribute('for') === el.id) parts.push(subtreeText(labels[i], 200));
    }
    var p = el.parentElement;
    while (p) {
      if (p.tagName === 'LABEL') { parts.push(subtreeText(p, 200)); break; }
      p = p.parentElement;
    }
    return norm(parts.join(' '));
  }

  // Returns {name, from}; `from` says which source gave the name.
  function accName(el, role) {
    var ids = norm(attr(el, 'aria-labelledby'));
    if (ids) {
      var bits = ids.split(' ').map(function (id) { var t = byId(el, id); return t ? subtreeText(t, 200) : ''; });
      var joined = norm(bits.join(' '));
      if (joined) return {name: joined, from: 'labelledby'};
    }
    var aria = norm(attr(el, 'aria-label'));
    if (aria) return {name: aria, from: 'aria-label'};
    var tag = el.tagName;
    if (tag === 'INPUT') {
      var t = inputType(el);
      if (t === 'submit' || t === 'reset' || t === 'button') {
        var v = norm(el.value);
        if (v) return {name: v, from: 'value'};
        if (t === 'submit') return {name: 'Submit', from: 'default'};
        if (t === 'reset') return {name: 'Reset', from: 'default'};
      }
      if (t === 'image') {
        var alt = norm(attr(el, 'alt'));
        if (alt) return {name: alt, from: 'alt'};
      }
    }
    if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || tag === 'BUTTON' || tag === 'METER' || tag === 'PROGRESS') {
      var lab = labelText(el);
      if (lab) return {name: lab, from: 'label'};
    }
    if (tag === 'IMG') {
      var ialt = norm(attr(el, 'alt'));
      if (ialt) return {name: ialt, from: 'alt'};
    }
    if (NAME_FROM_CONTENT[role] && tag !== 'INPUT' && tag !== 'SELECT' && tag !== 'TEXTAREA' && !isEditableRoot(el)) {
      var txt = subtreeText(el, 200);
      if (txt) return {name: txt, from: 'content'};
    }
    var title = norm(attr(el, 'title'));
    if (title) return {name: title, from: 'title'};
    var ph = norm(attr(el, 'placeholder') || attr(el, 'aria-placeholder') || attr(el, 'data-placeholder'));
    if (ph) return {name: ph, from: 'placeholder'};
    if (tag === 'INPUT' && inputType(el) === 'file') return {name: 'Choose file', from: 'default'};
    return {name: '', from: ''};
  }

  // ---- geometry --------------------------------------------------------------------------------

  function hasLayout(doc) {
    var de = doc.documentElement;
    if (!de || !de.getBoundingClientRect) return false;
    var r = de.getBoundingClientRect();
    if (r.width > 0 || r.height > 0) return true;
    var b = doc.body && doc.body.getBoundingClientRect();
    return !!(b && (b.width > 0 || b.height > 0));
  }

  function rectIn(el, frame) {
    var r = el.getBoundingClientRect();
    return {x: r.left + frame.dx, y: r.top + frame.dy, w: r.width, h: r.height};
  }

  function viewport() {
    var de = TOP.document.documentElement;
    var vh = TOP.innerHeight || (de && de.clientHeight) || 0;
    var vw = TOP.innerWidth || (de && de.clientWidth) || 0;
    return {w: vw, h: vh};
  }

  function scrollInfo() {
    var doc = TOP.document;
    var de = doc.documentElement;
    var vp = viewport();
    var pageH = Math.max(de ? de.scrollHeight : 0, doc.body ? doc.body.scrollHeight : 0, vp.h);
    var y = TOP.scrollY || TOP.pageYOffset || (de && de.scrollTop) || 0;
    var h = vp.h || 1;
    var above = Math.max(0, y / h);
    var below = Math.max(0, (pageH - y - h) / h);
    return {pages_above: Math.round(above * 10) / 10, pages_below: Math.round(below * 10) / 10,
      y: Math.round(y), viewport_h: Math.round(vp.h), page_h: Math.round(pageH)};
  }

  // ---- the walk --------------------------------------------------------------------------------

  // Visits every rendered element of the top document, open shadow roots and same-origin iframes,
  // calling visit(el, st, ctx). ctx: {frame: {path, dx, dy, layout}, parentPointer, insideInteractive}.
  function walkPage(visit, onText) {
    var s = state();
    var stats = {iframes: 0, cross_origin_iframes: 0, shadow_roots: 0};
    function walkChildren(parent, ctx) {
      var kids = parent.childNodes;
      for (var i = 0; i < kids.length; i++) {
        var k = kids[i];
        if (k.nodeType === 1) walkEl(k, ctx);
        else if (k.nodeType === 3 && onText) onText(k, ctx);
      }
    }
    function walkEl(el, ctx) {
      if (SKIP_TAGS[el.tagName]) return;
      if (el.hidden || attr(el, 'aria-hidden') === 'true' || el.hasAttribute('inert')) {
        clearRefs(el);
        return;
      }
      var st = styleOf(el);
      if (st && st.display === 'none') { clearRefs(el); return; }
      var here = visit(el, st, ctx);
      var childCtx = {frame: ctx.frame, parentPointer: !!(st && st.cursor === 'pointer'),
        insideInteractive: ctx.insideInteractive || here === true};
      if (el.shadowRoot) {
        stats.shadow_roots++;
        walkChildren(el.shadowRoot, childCtx);
      }
      if (el.tagName === 'IFRAME' || el.tagName === 'FRAME') {
        stats.iframes++;
        var doc = null;
        try { doc = el.contentDocument; } catch (e) { doc = null; }
        if (!doc || !doc.documentElement) { stats.cross_origin_iframes++; return; }
        var fid = s.frames.get(el);
        if (!fid) { fid = 'f' + (++s.frameCounter); s.frames.set(el, fid); }
        if (el.getAttribute('data-ff-frame') !== fid) el.setAttribute('data-ff-frame', fid);
        var r = el.getBoundingClientRect();
        var frame = {path: ctx.frame.path.concat([fid]), dx: ctx.frame.dx + r.left, dy: ctx.frame.dy + r.top,
          layout: ctx.frame.layout};
        walkChildren(doc.documentElement, {frame: frame, parentPointer: false, insideInteractive: false});
        return;
      }
      walkChildren(el, childCtx);
    }
    var top = TOP.document;
    var layout = hasLayout(top);
    if (top.documentElement) {
      walkChildren(top.documentElement, {frame: {path: [], dx: 0, dy: 0, layout: layout}, parentPointer: false,
        insideInteractive: false});
    }
    stats.layout = layout;
    return stats;
  }

  function clearRefs(root) {
    // A hidden subtree loses its refs, so a stale ref can never be resolved to a hidden element.
    if (root.getAttribute && root.getAttribute('data-ff-ref') !== null) root.removeAttribute('data-ff-ref');
    var marked = root.querySelectorAll ? root.querySelectorAll('[data-ff-ref]') : [];
    for (var i = 0; i < marked.length; i++) marked[i].removeAttribute('data-ff-ref');
  }

  function elementValue(el, role, entry) {
    var tag = el.tagName;
    if (tag === 'INPUT') {
      var t = inputType(el);
      if (t === 'checkbox' || t === 'radio') { entry.checked = !!el.checked; return; }
      if (t === 'password') { entry.password = true; return; }
      if (t === 'file') { if (el.files && el.files.length) entry.value = el.files.length + ' file(s)'; return; }
      if (t === 'submit' || t === 'button' || t === 'reset' || t === 'image') return;
      if (el.value) entry.value = clip(el.value, 120);
      if (t !== 'text') entry.type = t;
      return;
    }
    if (tag === 'TEXTAREA') { if (el.value) entry.value = clip(el.value, 120); return; }
    if (tag === 'SELECT') {
      var sel = [], opts = [];
      for (var i = 0; i < el.options.length; i++) {
        var o = el.options[i];
        var label = clip(o.label || o.text || o.value, 40);
        if (o.selected) sel.push(label);
        if (opts.length < 8) opts.push(label);
      }
      if (sel.length) entry.value = sel.join(', ');
      entry.options = opts;
      if (el.options.length > 8) entry.more_options = el.options.length - 8;
      return;
    }
    if (isEditableRoot(el)) {
      var txt = subtreeText(el, 200);
      if (txt) entry.value = clip(txt, 120);
      return;
    }
    var ac = attr(el, 'aria-checked');
    if (ac === 'true' || ac === 'false' || ac === 'mixed') entry.checked = ac === 'mixed' ? 'mixed' : ac === 'true';
    var vn = attr(el, 'aria-valuenow');
    if (vn !== null) entry.value = clip(vn, 40);
  }

  function collect(opts) {
    var s = state();
    var all = !!(opts && opts.all);
    var maxElements = (opts && opts.max_elements) || 1000;
    var vp = viewport();
    var seen = [];
    var listed = [];
    var offAbove = 0, offBelow = 0, links = 0, total = 0, textChars = 0;
    var prev = s.prev;
    var stats = walkPage(function (el, st, ctx) {
      if (el.tagName === 'A' && el.hasAttribute('href')) links++;
      var reason = interactiveReason(el, st, ctx.parentPointer, ctx.insideInteractive);
      if (!reason) {
        if (el.getAttribute('data-ff-ref') !== null) el.removeAttribute('data-ff-ref');
        return false;
      }
      var visible = !(st && (st.visibility === 'hidden' || st.visibility === 'collapse'));
      var box = rectIn(el, ctx.frame);
      if (ctx.frame.layout && (box.w <= 0 || box.h <= 0)) visible = false;
      if (!visible) {
        if (el.getAttribute('data-ff-ref') !== null) el.removeAttribute('data-ff-ref');
        return false;
      }
      var role = roleOf(el);
      var nm = accName(el, role);
      var name = clip(nm.name, NAME_MAX);
      var cached = s.cache.get(el);
      var ref;
      if (cached && cached.role === role && cached.name === name) {
        ref = cached.ref;
      } else {
        ref = 'e' + (++s.counter);
        s.cache.set(el, {ref: ref, role: role, name: name});
      }
      if (el.getAttribute('data-ff-ref') !== ref) el.setAttribute('data-ff-ref', ref);
      total++;
      seen.push(ref);
      if (total > maxElements) return true;
      var inView = !ctx.frame.layout ||
        (box.y + box.h > 0 && box.y < vp.h && box.x + box.w > 0 && box.x < vp.w);
      if (ctx.frame.layout && !inView) {
        if (box.y + box.h <= 0) offAbove++; else offBelow++;
      }
      if (!inView && !all) return true;
      var entry = {ref: ref, role: role, name: name, tag: el.tagName.toLowerCase()};
      elementValue(el, role, entry);
      if (nm.from !== 'placeholder') {
        var ph = norm(attr(el, 'placeholder'));
        if (ph) entry.placeholder = clip(ph, 60);
      }
      if (isDisabled(el)) entry.disabled = true;
      var exp = attr(el, 'aria-expanded');
      if (exp === 'true' || exp === 'false') entry.expanded = exp === 'true';
      var pressed = attr(el, 'aria-pressed');
      if (pressed === 'true' || pressed === 'false') entry.pressed = pressed === 'true';
      if (attr(el, 'aria-selected') === 'true') entry.selected = true;
      if (el.required || attr(el, 'aria-required') === 'true') entry.required = true;
      if (el.readOnly || attr(el, 'aria-readonly') === 'true') entry.readonly = true;
      if (el.tagName === 'A' && el.hasAttribute('href')) entry.href = clip(attr(el, 'href'), 100);
      if (ctx.frame.path.length) entry.frame = ctx.frame.path.slice();
      entry.in_viewport = inView;
      entry.new = !!(prev && !prev[ref]);
      entry.bbox = {x: Math.round(box.x), y: Math.round(box.y), w: Math.round(box.w), h: Math.round(box.h)};
      listed.push(entry);
      return true;
    }, function (textNode) {
      var p = textNode.parentElement;
      if (p && !SKIP_TAGS[p.tagName]) {
        var st = styleOf(p);
        if (!(st && st.visibility === 'hidden')) textChars += norm(textNode.nodeValue).length;
      }
    });
    return {seen: seen, listed: listed, offAbove: offAbove, offBelow: offBelow, links: links, total: total,
      textChars: textChars, stats: stats};
  }

  function fingerprint(refs) {
    // FNV-1a over the ordered ref list: changes when an element appears, goes or is renamed.
    var h = 0x811c9dc5;
    var str = refs.join(',');
    for (var i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = (h + ((h << 1) + (h << 4) + (h << 7) + (h << 8) + (h << 24))) >>> 0;
    }
    return ('00000000' + h.toString(16)).slice(-8) + ':' + refs.length;
  }

  function index(opts) {
    var s = state();
    var c = collect(opts);
    var commit = !(opts && opts.commit === false);
    if (commit) {
      var prev = {};
      for (var i = 0; i < c.seen.length; i++) prev[c.seen[i]] = 1;
      s.prev = prev;
    }
    var doc = TOP.document;
    var empty = c.total === 0 && c.textChars < 50;
    return {
      url: String(TOP.location.href),
      title: clip(doc.title || '', 200),
      scroll: scrollInfo(),
      stats: {links: c.links, interactive: c.total, iframes: c.stats.iframes,
        cross_origin_iframes: c.stats.cross_origin_iframes, shadow_roots: c.stats.shadow_roots,
        text_chars: c.textChars, empty: empty, layout: c.stats.layout},
      elements: c.listed,
      offscreen: {above: c.offAbove, below: c.offBelow},
      truncated_elements: Math.max(0, c.total - ((opts && opts.max_elements) || 1000)),
      fingerprint: fingerprint(c.seen)
    };
  }

  // ---- lookups ---------------------------------------------------------------------------------

  function deepQuery(selector) {
    var found = null;
    function search(root) {
      if (found) return;
      var hit = root.querySelector(selector);
      if (hit) { found = hit; return; }
      var all = root.querySelectorAll('*');
      for (var i = 0; i < all.length && !found; i++) {
        var el = all[i];
        if (el.shadowRoot) search(el.shadowRoot);
        if ((el.tagName === 'IFRAME' || el.tagName === 'FRAME') && !found) {
          var doc = null;
          try { doc = el.contentDocument; } catch (e) { doc = null; }
          if (doc && doc.documentElement) search(doc);
        }
      }
    }
    search(TOP.document);
    return found;
  }

  function byRef(ref) {
    if (!/^e\d{1,7}$/.test(String(ref))) return null;
    return deepQuery('[data-ff-ref="' + ref + '"]');
  }

  function closestForm(el) {
    if (el.form) return el.form;
    var p = el;
    while (p) {
      if (p.tagName === 'FORM') return p;
      p = p.parentElement || (p.getRootNode && p.getRootNode().host) || null;
    }
    return null;
  }

  function formHasPassword(form) {
    if (!form) return false;
    var els = form.elements || form.querySelectorAll('input');
    for (var i = 0; i < els.length; i++) if (els[i].tagName === 'INPUT' && inputType(els[i]) === 'password') return true;
    return false;
  }

  // A form that only searches: role=search, a search field, a q/query/search field, or a /search action.
  function formIsSearch(form) {
    if (!form) return false;
    if ((attr(form, 'role') || '').toLowerCase() === 'search') return true;
    if (/\/search\b|[?&]q=/i.test(attr(form, 'action') || '')) return true;
    var els = form.elements || [];
    for (var i = 0; i < els.length; i++) {
      var e = els[i];
      if (e.tagName !== 'INPUT') continue;
      var nm = (attr(e, 'name') || '').toLowerCase();
      if (inputType(e) === 'search' || attr(e, 'role') === 'searchbox' || nm === 'q' || nm === 'query' || nm === 'search' || nm === 's') return true;
    }
    return false;
  }

  function describeEl(el) {
    if (!el || el.nodeType !== 1) return {found: false};
    var role = roleOf(el);
    var tag = el.tagName;
    var t = tag === 'INPUT' ? inputType(el) : (tag === 'BUTTON' ? (attr(el, 'type') || 'submit').toLowerCase() : null);
    var form = closestForm(el);
    var isSubmit = !!form && ((tag === 'BUTTON' && t === 'submit') || (tag === 'INPUT' && (t === 'submit' || t === 'image')));
    var st = styleOf(el);
    var hidden = false;
    for (var n = el; n && n.nodeType === 1; n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null) {
      var nst = n === el ? st : styleOf(n);
      if (n.hidden || attr(n, 'aria-hidden') === 'true' || n.hasAttribute('inert') ||
          (nst && nst.display === 'none')) { hidden = true; break; }
    }
    if (st && st.visibility === 'hidden') hidden = true;
    var editable = isEditableRoot(el) || tag === 'TEXTAREA' ||
      (tag === 'INPUT' && !!TEXT_INPUT_TYPES[t]) || role === 'textbox' || role === 'searchbox' ||
      (role === 'combobox' && tag !== 'SELECT');
    var nm = accName(el, role);
    return {
      found: true,
      ref: attr(el, 'data-ff-ref'),
      tag: tag.toLowerCase(),
      type: t,
      role: role,
      name: clip(nm.name, NAME_MAX),
      text: clip(subtreeText(el, 300), 200),
      disabled: isDisabled(el),
      hidden: hidden,
      editable: editable,
      readonly: !!(el.readOnly || attr(el, 'aria-readonly') === 'true'),
      is_password: tag === 'INPUT' && t === 'password',
      is_file: tag === 'INPUT' && t === 'file',
      is_select: tag === 'SELECT',
      autocomplete: (attr(el, 'autocomplete') || '').toLowerCase(),
      input_name: attr(el, 'name') || '',
      id: el.id || '',
      placeholder: norm(attr(el, 'placeholder')),
      label: clip(labelText(el), 120),
      href: tag === 'A' ? (el.href || attr(el, 'href') || '') : '',
      download: tag === 'A' && el.hasAttribute('download'),
      target: attr(el, 'target') || '',
      in_form: !!form,
      is_submit: isSubmit,
      form_action: form ? String(form.action || attr(form, 'action') || '') : '',
      form_method: form ? String(attr(form, 'method') || 'get').toLowerCase() : '',
      form_has_password: formHasPassword(form),
      form_is_search: formIsSearch(form)
    };
  }

  function describe(opts) {
    return describeEl(byRef(opts && opts.ref));
  }

  function describeActive() {
    var a = TOP.document.activeElement;
    for (var guard = 0; a && guard < 20; guard++) {
      if (a.shadowRoot && a.shadowRoot.activeElement) { a = a.shadowRoot.activeElement; continue; }
      if (a.tagName === 'IFRAME' || a.tagName === 'FRAME') {
        var doc = null;
        try { doc = a.contentDocument; } catch (e) { doc = null; }
        if (doc && doc.activeElement && doc.activeElement !== doc.body) { a = doc.activeElement; continue; }
      }
      break;
    }
    if (!a || a === TOP.document.body || a === TOP.document.documentElement) return {found: false};
    return describeEl(a);
  }

  function nearestRef(el) {
    for (var n = el; n; n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null) {
      if (n.nodeType === 1 && n.getAttribute('data-ff-ref') !== null) return n.getAttribute('data-ff-ref');
    }
    return null;
  }

  function find(opts) {
    var needle = norm(opts && opts.text).toLowerCase();
    var limit = Math.min(Math.max((opts && opts.limit) || 10, 1), 50);
    if (!needle) return {query: '', matches: [], total: 0};
    collect({all: true});   // assign refs without committing, so matches can name their control
    var vp = viewport();
    var y = TOP.scrollY || TOP.pageYOffset || 0;
    var matches = [];
    var total = 0;
    walkPage(function () { return false; }, function (textNode, ctx) {
      var p = textNode.parentElement;
      if (!p || SKIP_TAGS[p.tagName]) return;
      var st = styleOf(p);
      if (st && st.visibility === 'hidden') return;
      var text = norm(textNode.nodeValue);
      var at = text.toLowerCase().indexOf(needle);
      if (at < 0) return;
      total++;
      if (matches.length >= limit) return;
      var start = Math.max(0, at - 60);
      var snippet = (start > 0 ? '\u2026' : '') + text.slice(start, at + needle.length + 60) +
        (at + needle.length + 60 < text.length ? '\u2026' : '');
      var box = rectIn(p, ctx.frame);
      var inView = !ctx.frame.layout || (box.y + box.h > 0 && box.y < vp.h);
      var m = {snippet: snippet, in_viewport: inView};
      if (ctx.frame.layout && vp.h) m.page = Math.round(((box.y + y) / vp.h) * 10) / 10;
      var ref = nearestRef(p);
      if (ref) m.ref = ref;
      if (ctx.frame.path.length) m.frame = ctx.frame.path.slice();
      matches.push(m);
    });
    return {query: needle, matches: matches, total: total};
  }

  // Visible text of the page for the Reader: block structure kept, headings and list items marked,
  // links followed by their address in angle brackets.
  function text(opts) {
    var max = Math.min(Math.max((opts && opts.max_chars) || 20000, 100), 200000);
    var out = [];
    var size = 0;
    var truncated = false;
    function push(str) {
      if (truncated) return;
      if (size + str.length > max) { out.push(str.slice(0, max - size)); truncated = true; size = max; return; }
      out.push(str);
      size += str.length;
    }
    function walk(n, inLink) {
      if (truncated) return;
      if (n.nodeType === 3) {
        var t = n.nodeValue.replace(/\s+/g, ' ');
        if (t.trim()) push(t);
        return;
      }
      if (n.nodeType !== 1 && n.nodeType !== 11 && n.nodeType !== 9) return;
      if (n.nodeType === 1) {
        if (SKIP_TAGS[n.tagName]) return;
        if (n.hidden || attr(n, 'aria-hidden') === 'true') return;
        var st = styleOf(n);
        if (st && (st.display === 'none' || st.visibility === 'hidden')) return;
        var tag = n.tagName;
        if (BLOCK_TAGS[tag]) push('\n');
        if (/^H[1-6]$/.test(tag)) push('#'.repeat(+tag[1]) + ' ');
        if (tag === 'LI') push('- ');
        if (tag === 'IMG' && attr(n, 'alt')) push('[image: ' + clip(attr(n, 'alt'), 100) + ']');
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
        if (tag === 'IFRAME' || tag === 'FRAME') {
          var doc = null;
          try { doc = n.contentDocument; } catch (e) { doc = null; }
          if (doc && doc.body) walk(doc.body, false);
          return;
        }
        if (n.shadowRoot) walk(n.shadowRoot, inLink);
        var isLink = tag === 'A' && n.hasAttribute('href') && !inLink;
        var kids = n.childNodes;
        for (var i = 0; i < kids.length; i++) walk(kids[i], inLink || isLink);
        if (isLink) push(' <' + clip(n.href || attr(n, 'href'), 160) + '>');
        if (BLOCK_TAGS[tag]) push('\n');
        return;
      }
      var children = n.childNodes;
      for (var j = 0; j < children.length; j++) walk(children[j], inLink);
    }
    if (TOP.document.body) walk(TOP.document.body, false);
    var joined = out.join('').replace(/[ \t]+\n/g, '\n').replace(/\n[ \t]+/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
    return {url: String(TOP.location.href), title: clip(TOP.document.title || '', 200), text: joined,
      truncated: truncated};
  }

  return {version: VERSION, index: index, find: find, describe: describe, describeActive: describeActive, text: text};
})()
