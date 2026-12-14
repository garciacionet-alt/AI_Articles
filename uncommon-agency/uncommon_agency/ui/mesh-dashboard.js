/* ==========================================================================
   Uncommon Agency · control plane dashboard
   Canonical script source. index.html inlines this file so that GET /ui
   works with no extra static routes. Keep the two in sync (see ui/inline.py).

   If you would rather serve the script separately, replace the inline
   script block in index.html with a tag pointing at mesh-dashboard.js
   (and make sure the gateway serves /ui/mesh-dashboard.js).

   No dependencies. No secrets. The gateway exposes read-only data at
   /mesh/ui without a key.
   ========================================================================== */

(function () {
  "use strict";

  /* ------------------------------------------------------------- config -- */

  // Where the gateway lives. Use the page's own origin when it is http(s)
  // (the gateway serves /ui itself); otherwise fall back to loopback.
  // One place to change.
  var API_BASE =
    location.protocol === "http:" || location.protocol === "https:"
      ? location.origin
      : "http://127.0.0.1:8767";

  var POLL_MS = 15000;
  // The activity panel has its own, faster poll: the point of it is to
  // show what is happening RIGHT NOW, and 15s is too coarse for a
  // gauge that is meant to answer "is this box busy at this moment".
  var ACTIVITY_POLL_MS = 5000;
  // The gateway probes every appliance while it builds the snapshot, so a
  // cold /mesh/ui can take a while. The timeout has to clear that, or the
  // dashboard reports "unreachable" while the gateway is perfectly well.
  var REQUEST_TIMEOUT_MS = 30000;
  var THEME_KEY = "uncommon-agency.theme";
  var KEY_KEY = "uncommon-agency.key";
  var MAX_BG_BYTES = 12 * 1024 * 1024;
  var BG_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];

  var CAP_ORDER = ["chat", "embedding", "tts", "asr", "image_gen"];
  var CAP_LABEL = {
    chat: "Chat",
    embedding: "Embedding",
    tts: "Text to speech",
    asr: "Speech to text",
    image_gen: "Image generation"
  };

  /* ------------------------------------------------------------ helpers -- */

  function $(sel, root) {
    return (root || document).querySelector(sel);
  }

  function make(tag, className, text) {
    var n = document.createElement(tag);
    if (className) n.className = className;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  // Only touch the DOM when the value actually changed: the dashboard polls
  // every 15s and must not flash or reflow when nothing moved.
  function setText(node, value) {
    if (!node) return;
    var v = value === undefined || value === null ? "" : String(value);
    if (node.textContent !== v) node.textContent = v;
  }

  function setAttr(node, name, value) {
    if (!node) return;
    if (value === undefined || value === null) {
      if (node.hasAttribute(name)) node.removeAttribute(name);
    } else if (node.getAttribute(name) !== String(value)) {
      node.setAttribute(name, String(value));
    }
  }

  function flash(node) {
    if (!node) return;
    node.classList.remove("flash");
    // force a reflow so the animation restarts on a repeated change
    void node.offsetWidth;
    node.classList.add("flash");
  }

  function clamp(n, lo, hi) {
    return Math.min(hi, Math.max(lo, n));
  }

  function fmtInt(n) {
    if (n === undefined || n === null || isNaN(n)) return "—";
    return Number(n).toLocaleString();
  }

  function fmtMs(n) {
    if (n === undefined || n === null || isNaN(n)) return "—";
    return Number(n) >= 1000
      ? (Number(n) / 1000).toFixed(1) + " s"
      : Math.round(Number(n)) + " ms";
  }

  function fmtMb(mb) {
    if (mb === undefined || mb === null || isNaN(mb)) return null;
    var v = Number(mb);
    if (v >= 1024) return (v / 1024).toFixed(1) + " GiB";
    return Math.round(v) + " MB";
  }

  function fmtPct(n) {
    if (n === undefined || n === null || isNaN(n)) return null;
    return (Math.round(Number(n) * 10) / 10).toFixed(1).replace(/\.0$/, "") + "%";
  }

  function fmtTime(iso) {
    if (!iso) return "—";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  }

  /* -------------------------------------------------------------- theme -- */
  /* Three states: system, light, dark. "system" means "follow the OS",
     and it is stored like the other two so the choice survives a reload.
     The inline bootstrap in <head> reads the same key, so there is no
     flash before this script runs. */

  function readStoredTheme() {
    try {
      var v = localStorage.getItem(THEME_KEY);
      return v === "light" || v === "dark" || v === "system" ? v : null;
    } catch (e) {
      return null;
    }
  }

  function writeStoredTheme(mode) {
    try {
      localStorage.setItem(THEME_KEY, mode);
    } catch (e) {
      /* private mode - the choice simply will not persist */
    }
  }

  // The choice the operator made: an explicit light/dark, or system.
  function themeChoice() {
    var s = readStoredTheme();
    return s === "light" || s === "dark" ? s : "system";
  }

  function osPrefersDark() {
    try {
      return !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    } catch (e) {
      return true;
    }
  }

  // The Hermes preview frame injects --foreground (and friends) before our
  // styles. A non-empty value means we are running inside that frame.
  function frameForeground() {
    try {
      return getComputedStyle(document.documentElement).getPropertyValue("--foreground").trim();
    } catch (e) {
      return "";
    }
  }

  function isEmbedded() {
    return frameForeground() !== "";
  }

  function parseColor(css) {
    if (!css) return null;
    var s = String(css).trim();
    if (s.charAt(0) === "#") {
      var hex = s.slice(1);
      if (hex.length === 3) {
        hex = hex[0] + hex[0] + hex[1] + hex[1] + hex[2] + hex[2];
      }
      if (hex.length !== 6) return null;
      var n = parseInt(hex, 16);
      if (isNaN(n)) return null;
      return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    }
    var m = s.match(/rgba?\(\s*([0-9.]+)\s*[,\s]\s*([0-9.]+)\s*[,\s]\s*([0-9.]+)/i);
    if (m) return [parseFloat(m[1]), parseFloat(m[2]), parseFloat(m[3])];
    return null;
  }

  function luminance(rgb) {
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255;
  }

  // Decide the mode: an explicit choice wins, then the frame's own palette
  // (so the widget matches the chat it is embedded in), then the OS.
  function detectMode() {
    var stored = readStoredTheme();
    if (stored === "light" || stored === "dark") return { mode: stored, source: "user" };
    if (isEmbedded()) {
      var rgb = parseColor(frameForeground());
      // a light foreground means the frame itself is a light theme
      return { mode: rgb && luminance(rgb) > 0.5 ? "light" : "dark", source: "auto" };
    }
    return { mode: osPrefersDark() ? "dark" : "light", source: "auto" };
  }

  var currentMode = "dark";

  function applyMode(mode, source) {
    currentMode = mode;
    var html = document.documentElement;
    html.setAttribute("data-theme", mode);
    html.setAttribute("data-mode-source", source);
    updateThemeControl();
  }

  // The control is a three-way segmented group, built by script because
  // the page is a single inlined file with no static markup to spare.
  function buildThemeControl() {
    var old = $("#theme-toggle");
    if (!old || !old.parentNode) return null;
    var seg = make("div", "seg");
    seg.id = "theme-control";
    seg.setAttribute("role", "radiogroup");
    seg.setAttribute("aria-label", "Theme");
    [["system", "System"], ["light", "Light"], ["dark", "Dark"]].forEach(function (pair) {
      var b = make("button", "seg-btn", pair[1]);
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("data-theme-choice", pair[0]);
      b.setAttribute("aria-checked", "false");
      b.addEventListener("click", function () {
        setTheme(pair[0]);
      });
      seg.appendChild(b);
    });
    old.parentNode.replaceChild(seg, old);
    updateThemeControl();
    return seg;
  }

  function updateThemeControl() {
    var segs = document.querySelectorAll('[data-theme-control="1"], #theme-control');
    var choice = themeChoice();
    for (var s = 0; s < segs.length; s++) {
      var buttons = segs[s].querySelectorAll(".seg-btn");
      for (var i = 0; i < buttons.length; i++) {
        var b = buttons[i];
        var on = b.getAttribute("data-theme-choice") === choice;
        b.setAttribute("aria-checked", on ? "true" : "false");
        b.title =
          b.getAttribute("data-theme-choice") === "system"
            ? "Follow the system appearance"
            : "Always use the " + b.getAttribute("data-theme-choice") + " appearance";
      }
    }
  }

  function setTheme(choice) {
    var c = choice === "light" || choice === "dark" ? choice : "system";
    writeStoredTheme(c);
    var d = detectMode();
    applyMode(d.mode, d.source);
  }

  /* ----------------------------------------------------------- geometry -- */

  /* A policy slot arrives in one of two shapes:
       - the raw string the config holds: "tiiny-a/Qwen/Qwen3.6-35B-A3B"
       - the resolved form the gateway sends:
         { entry: "...", target: "tiiny-a", model: "Qwen/Qwen3.6-35B-A3B" }
     The resolved form is better - it has already split the target from the
     model - but the page must survive either, so accept both. */
  function splitRoute(value) {
    if (value === undefined || value === null || value === "") {
      return { target: "", model: "", entry: "" };
    }
    if (typeof value === "object") {
      var target = value.target ? String(value.target) : "";
      var model = value.model ? String(value.model) : "";
      var entry = value.entry ? String(value.entry) : "";
      if (!entry && target) entry = model ? target + "/" + model : target;
      return { target: target, model: model, entry: entry };
    }
    var s = String(value);
    var i = s.indexOf("/");
    if (i === -1) return { target: s, model: "", entry: s };
    return { target: s.slice(0, i), model: s.slice(i + 1), entry: s };
  }

  function kindFamily(kind) {
    var k = String(kind || "").toLowerCase();
    if (k === "tiiny" || k === "appliance" || k === "device") return "tiiny";
    if (k === "anthropic") return "anthropic";
    if (k === "cloud" || k === "paid" || k === "remote") return "cloud";
    if (k === "openai" || k === "openai-compatible" || k === "ollama" || k === "lmstudio" || k === "local") {
      return "openai";
    }
    return "other";
  }

  function healthState(t) {
    var h = String(t && t.health || "").toLowerCase();
    if (h === "up" || h === "ok" || h === "healthy" || h === "online") return "up";
    if (h === "down" || h === "offline" || h === "error" || h === "failed") return "down";
    if (h) return "degraded";
    return t && t.http && t.http >= 200 && t.http < 400 ? "up" : "down";
  }

  /* -------------------------------------------------------------- state -- */

  var state = {
    data: null,
    error: null,
    lastOk: 0,
    loading: false,
    // A balance the user asked to refresh, held so the periodic poll
    // cannot put the gateway's older cached reading back on screen.
    creditsPinned: null
  };

  var policyCards = new Map();
  var targetCards = new Map();
  var kindByTarget = {};

  var MANIFEST_CLASS_ORDER = [
    "general",
    "code",
    "research",
    "vision",
    "browser",
    "draft",
    "index",
    "text_generation",
    "vision_language",
    "image_gen",
    "ocr",
    "embedding",
    "rerank",
    "classification",
    "asr",
    "tts",
    "video_gen",
    "music_gen",
    "three_d"
  ];
  var MANIFEST_CLASS_LABEL = {
    general: "General",
    code: "Code",
    research: "Research",
    vision: "Vision",
    browser: "Browser",
    draft: "Draft",
    index: "Index",
    text_generation: "Text Generation",
    vision_language: "Vision-Language",
    image_gen: "Image Generation",
    ocr: "OCR",
    embedding: "Embedding",
    rerank: "Reranking",
    classification: "Classification",
    asr: "Speech Recognition (ASR)",
    tts: "Text-to-Speech (TTS)",
    video_gen: "Video Generation",
    music_gen: "Music Generation",
    three_d: "3D Generation"
  };

  // What the editor needs to know about the estate: the targets by id and
  // the models each target offers for each capability.
  var targetInfo = {};
  var targetOrder = [];
  var modelsByCap = {};

  function indexTargets(targets) {
    targetInfo = {};
    targetOrder = [];
    var list = Array.isArray(targets) ? targets : [];
    list.forEach(function (t) {
      if (!t || !t.id) return;
      targetInfo[t.id] = t;
      targetOrder.push(t.id);
    });
  }

  function indexModels(capabilities) {
    modelsByCap = {};
    Object.keys(capabilities || {}).forEach(function (cap) {
      var info = capabilities[cap] || {};
      var available = Array.isArray(info.available) ? info.available : [];
      var byTarget = {};
      available.forEach(function (meshId) {
        var parts = splitRoute(meshId);
        if (!parts.target) return;
        if (!byTarget[parts.target]) byTarget[parts.target] = [];
        byTarget[parts.target].push(parts.model);
      });
      modelsByCap[cap] = byTarget;
    });
  }

  // A short, human name for a target, taken from its own note:
  // "Box A - the pinned vault box. ..." -> "Box A".
  function shortName(t) {
    var note = String((t && t.note) || "");
    var s = note.split(/[.:;]/)[0];
    s = s.split(" - ")[0];
    s = s.trim();
    if (!s) return (t && t.id) || "target";
    if (s.length > 34) s = s.slice(0, 33) + "…";
    return s;
  }

  /* ------------------------------------------------------------- render -- */

  function computeRoles(policy) {
    var map = {};
    function add(targetId, cap, role) {
      if (!targetId) return;
      if (!map[targetId]) map[targetId] = { primary: [], secondary: [] };
      if (map[targetId][role].indexOf(cap) === -1) map[targetId][role].push(cap);
    }
    Object.keys(policy || {}).forEach(function (cap) {
      var entry = policy[cap] || {};
      add(splitRoute(entry.primary).target, cap, "primary");
      add(splitRoute(entry.secondary).target, cap, "secondary");
    });
    return map;
  }

  function kindColorFor(targetId) {
    var family = kindByTarget[targetId];
    if (!family) return "var(--tm-kind-other, #94a3b8)";
    return "var(--tm-kind-" + family + ", #94a3b8)";
  }

  function buildPolicyCard(cap) {
    var card = make("article", "card policy-card");
    card.setAttribute("data-cap", cap);

    var head = make("div", "pc-head");
    var h3 = make("h3", null, CAP_LABEL[cap] || cap);
    h3.id = "pc-h-" + cap;
    head.appendChild(h3);
    var meta = make("span", "pc-meta");
    head.appendChild(meta);

    var route = make("div", "route");

    var roleP = make("span", "role primary", "Primary");
    var chipP = make("span", "chip chip-primary");
    var dotP = make("span", "kdot");
    var tP = make("span", "t");
    var sepP = make("span", "sep", "/");
    var mP = make("span", "m");
    chipP.appendChild(dotP);
    chipP.appendChild(tP);
    chipP.appendChild(sepP);
    chipP.appendChild(mP);

    var link = make("div", "route-link");
    link.setAttribute("aria-hidden", "true");

    var roleS = make("span", "role", "Secondary");
    var chipS = make("span", "chip chip-secondary");
    var dotS = make("span", "kdot");
    var tS = make("span", "t");
    var sepS = make("span", "sep", "/");
    var mS = make("span", "m");
    chipS.appendChild(dotS);
    chipS.appendChild(tS);
    chipS.appendChild(sepS);
    chipS.appendChild(mS);

    var note = make("p", "pc-note");

    var details = make("details", "more");
    var summary = make("summary", null, "available models");
    var list = make("ul");
    details.appendChild(summary);
    details.appendChild(list);
    details.hidden = true;

    route.appendChild(roleP);
    route.appendChild(chipP);
    route.appendChild(link);
    route.appendChild(roleS);
    route.appendChild(chipS);
    route.appendChild(note);

    card.appendChild(head);
    card.appendChild(route);

    var refs = {
      el: card,
      meta: meta,
      chipP: chipP, dotP: dotP, tP: tP, sepP: sepP, mP: mP,
      link: link,
      roleS: roleS, chipS: chipS, dotS: dotS, tS: tS, sepS: sepS, mS: mS,
      note: note,
      details: details, summary: summary, list: list,
      lastPrimary: null, lastSecondary: null, lastAvail: null
    };

    card.appendChild(buildPolicyEditor(refs, cap));
    card.appendChild(details);

    return refs;
  }

  function fillRouteChip(card, which, value) {
    var isPrimary = which === "primary";
    var chip = isPrimary ? card.chipP : card.chipS;
    var dot = isPrimary ? card.dotP : card.dotS;
    var t = isPrimary ? card.tP : card.tS;
    var sep = isPrimary ? card.sepP : card.sepS;
    var m = isPrimary ? card.mP : card.mS;

    if (!value) {
      chip.hidden = true;
      t.textContent = "";
      m.textContent = "";
      dot.style.background = "";
      return;
    }
    chip.hidden = false;
    var parts = splitRoute(value);
    setText(t, parts.target);
    setText(m, parts.model);
    sep.hidden = !parts.model;
    dot.style.background = kindColorFor(parts.target);
    chip.setAttribute(
      "title",
      (isPrimary ? "Primary: " : "Secondary: ") + (parts.entry || parts.target)
    );
  }

  /* ---------------------------------------------------------- activity -- */
  /* "Is this Tiiny working right now?" - answered by the appliance, not
     by the reservation. The reservation says who CLAIMED the box; the
     NPU telemetry says whether it is actually running something, and
     the sparkline shows the last few minutes so a box that was busy a
     minute ago does not read as idle. */

  var activityCards = new Map();

  function fmtDuration(seconds) {
    if (seconds === null || seconds === undefined || isNaN(seconds)) return "—";
    var s = Math.round(Number(seconds));
    if (s < 60) return s + "s";
    var m = Math.floor(s / 60);
    if (m < 60) return m + "m " + (s % 60) + "s";
    var h = Math.floor(m / 60);
    return h + "h " + (m % 60) + "m";
  }

  function stateLabel(state) {
    if (state === "busy") return "BUSY";
    if (state === "offline") return "OFFLINE";
    if (state === "idle") return "IDLE";
    return "UNKNOWN";
  }

  // A sparkline of the recent NPU load. Pure SVG, no dependencies, and
  // it keeps its stroke width even though the viewBox is stretched -
  // vector-effect does that, so the line stays 1.5px at any width.
  function buildSparkline(history) {
    var values = [];
    (history || []).forEach(function (h) {
      var u = h && h.u !== null && h.u !== undefined ? Number(h.u) : 0;
      if (isNaN(u)) u = 0;
      values.push(clamp(u, 0, 100));
    });

    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "spark");
    svg.setAttribute("viewBox", "0 0 100 30");
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-hidden", "true");

    // the baseline, so an empty chart still reads as a chart
    var base = document.createElementNS("http://www.w3.org/2000/svg", "line");
    base.setAttribute("x1", "0");
    base.setAttribute("x2", "100");
    base.setAttribute("y1", "29.5");
    base.setAttribute("y2", "29.5");
    base.setAttribute("class", "spark-base");
    svg.appendChild(base);

    if (!values.length) return svg;

    var step = values.length > 1 ? 100 / (values.length - 1) : 100;
    var points = values.map(function (v, i) {
      var x = values.length > 1 ? i * step : 100;
      var y = 29 - (v / 100) * 28;
      return x.toFixed(2) + "," + y.toFixed(2);
    }).join(" ");

    var area = document.createElementNS("http://www.w3.org/2000/svg", "polygon");
    area.setAttribute("points", "0,30 " + points + " 100,30");
    area.setAttribute("class", "spark-area");
    svg.appendChild(area);

    var line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    line.setAttribute("points", points);
    line.setAttribute("class", "spark-line");
    line.setAttribute("vector-effect", "non-scaling-stroke");
    svg.appendChild(line);

    return svg;
  }

  function activityRow(label, value, cls) {
    var row = make("div", "act-row");
    row.appendChild(make("span", "act-k", label));
    row.appendChild(make("span", "act-v" + (cls ? " " + cls : ""), value));
    return row;
  }

  // The appliance's own disk accounting, read from the appliance's own
  // storage route. The slices are named by the appliance's categories -
  // see diskSlices below.
var STORAGE = {};

  // The appliance's own disk accounting, under the appliance's own
  // names.
  //
  // The first version of this donut called the appliance's "Other
  // Dockers" category "the Vault" and folded "System" into "Other".
  // That was wrong in both directions. "Other Dockers" is the OTHER
  // CONTAINERS - the model runtimes and the appliance's own images -
  // and it is the same size on a box holding 7,149 corpus sources as on
  // one holding 261, which is exactly why it read as the Vault's share
  // and was not. The corpus store is counted by the appliance inside
  // "System", because it lives in the appliance's own data directory
  // and not in a container image.
  function diskSlices(rec) {
    if (!rec || !rec.ok) return null;
    var byName = {};
    (rec.categories || []).forEach(function (c) {
      byName[c.name] = c.size_bytes || 0;
    });
    // ext4 reserves ~5% of the disk for the root user; the appliance
    // includes it in ``total_bytes`` but not in ``used_bytes`` or
    // ``remaining_bytes``.  We add it as its own slice so the donut
    // accounts for the full disk, not just used + free.
    //
    // The category names match the appliance's own reporting so a
    // reader can see the breakdown line up with the appliance's df.
    return [
      { name: "LLM",         bytes: byName.LLM || 0,          color: "var(--tm-accent)" },
      { name: "Agent",       bytes: byName.Agent || 0,        color: "var(--tm-ok)" },
      { name: "Other Dockers", bytes: byName["Other Dockers"] || 0, color: "var(--tm-warn)" },
      { name: "System",      bytes: byName.System || 0,        color: "var(--tm-muted, #98a3b8)" },
      // Reserved is dimmed well below System's grey on purpose: the two
      // are both "not yours" but they mean different things, and two
      // near-identical greys in one donut are one donut where a reader
      // cannot tell the slices apart.
      { name: "Reserved",    bytes: rec.reserved_bytes || 0,  color: "var(--tm-reserved, #4a5468)" },
      { name: "Free",        bytes: rec.remaining_bytes || 0, color: "var(--tm-surface-3)" }
    ];
  }

  // What the mesh knows about the corpus on this appliance: the sources
  // it owns, the chunks they produced, and the bytes of the documents.
  // The appliance's own store of them - the chunks' text, their
  // vectors, and the rows a purge deleted and compaction has not
  // reclaimed - is counted by the appliance inside "System" above.
  var VAULT_MEASURE = {};

  function renderVaultLine(card) {
    if (!card || !card.vault) return;
    card.vault.textContent = "";
    if (!card.entry) return;
    var m = VAULT_MEASURE[card.entry.target];
    if (!m) return;
    var line = make("div", "vault-line");
    line.appendChild(make("span", "vl-name", "Vault corpus"));
    line.appendChild(make("span", "vl-detail",
      m.sources + " sources \u00b7 " + m.chunks + " chunks \u00b7 " +
      fmtBytes(m.bytes) + " of documents"));
    card.vault.appendChild(line);
    card.vault.appendChild(make("div", "vault-note",
      "the appliance\u2019s own store of these \u2014 the chunks\u2019 text, their " +
      "vectors, and anything a purge has not compacted \u2014 is counted in " +
      "System above"));
  }

  function fmtBytes(bytes) {
    var n = Number(bytes) || 0;
    // The appliance reports decimal GB; we show binary GiB because the
    // mesh works in raw bytes and the panel never converts to decimal —
    // GiB avoids the GB/GiB confusion that made an operator think 28 GB
    // had vanished from the disk (it was 384 GiB labelled "GB").
    if (n >= 1073741824) return (n / 1073741824).toFixed(1) + " GiB";
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MiB";
    if (n >= 1024) return (n / 1024).toFixed(1) + " KiB";
    return n + " B";
  }

  function buildDonut(slices) {
    var NS = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(NS, "svg");
    svg.setAttribute("class", "donut");
    svg.setAttribute("viewBox", "0 0 100 100");
    svg.setAttribute("role", "img");
    var total = slices.reduce(function (a, s) { return a + (s.bytes || 0); }, 0);
    svg.setAttribute("aria-label", "Disk: " + slices.map(function (s) {
      return s.name + " " + fmtBytes(s.bytes);
    }).join(", "));
    var CIRC = 2 * Math.PI * 38;
    var acc = 0;
    slices.forEach(function (s) {
      if (!s.bytes) return;
      var len = total ? (s.bytes / total) * CIRC : 0;
      var c = document.createElementNS(NS, "circle");
      c.setAttribute("cx", "50");
      c.setAttribute("cy", "50");
      c.setAttribute("r", "38");
      c.setAttribute("fill", "none");
      c.setAttribute("stroke", s.color);
      c.setAttribute("stroke-width", "13");
      c.setAttribute("stroke-dasharray", len + " " + (CIRC - len));
      c.setAttribute("stroke-dashoffset", String(-acc));
      c.setAttribute("transform", "rotate(-90 50 50)");
      svg.appendChild(c);
      acc += len;
    });
    return svg;
  }

  function renderDisk(card) {
    if (!card || !card.disk) return;
    card.disk.textContent = "";
    var rec = STORAGE[card.entry ? card.entry.target : ""];
    if (!rec || !rec.ok) return;
    var slices = diskSlices(rec);
    if (!slices) return;
    var wrap = make("div", "donut-wrap");
    wrap.appendChild(buildDonut(slices));
    var legend = make("ul", "donut-legend");
    slices.forEach(function (s) {
      var li = make("li");
      var sw = make("span", "swatch");
      sw.style.background = s.color;
      li.appendChild(sw);
      li.appendChild(make("span", "dl-name", s.name));
      li.appendChild(make("span", "dl-val", fmtBytes(s.bytes)));
      legend.appendChild(li);
    });
    wrap.appendChild(legend);

    // The chart and its legend go in FIRST. The two summary rows below
    // are a summary OF the chart, so they belong under it - and DOM order
    // is visual order, so appending them first would draw them above the
    // donut they describe.
    card.disk.appendChild(wrap);

    // The appliance's own df output, so the reader can compare the
    // breakdown against the appliance's total/used/free.
    //
    // ONE UNIT, EVERYWHERE.  The appliance reports decimal GB and the
    // donut renders GiB, so printing the appliance's numbers as it sent
    // them put "GB" and "GiB" in the same card - the same confusion that
    // made 28 GB look like it had vanished from the disk.  Both numbers
    // come from the same raw bytes through the same formatter, and if
    // the byte counts are missing the row is omitted rather than shown
    // in a second unit.
    if (rec.total_bytes && rec.used_bytes && rec.remaining_bytes) {
      var df = make("div", "act-df");
      df.appendChild(make("span", "act-k", "appliance df"));
      df.appendChild(make("span", "act-v",
        fmtBytes(rec.total_bytes) + " total \u00b7 " +
        fmtBytes(rec.used_bytes) + " used \u00b7 " +
        fmtBytes(rec.remaining_bytes) + " available"));
      card.disk.appendChild(df);
    }

    // WHEN the reading was taken.  A storage figure with no time on it
    // is a claim about the present; with one it is a measurement.  The
    // timestamp was being captured and then thrown away.
    if (STORAGE._fetched_at) {
      var stamp = make("div", "act-df");
      stamp.appendChild(make("span", "act-k", "read at"));
      // fmtClock expects a Date, not epoch milliseconds - it calls
      // getHours() on what it is given.
      stamp.appendChild(make("span", "act-v", fmtClock(new Date(STORAGE._fetched_at))));
      card.disk.appendChild(stamp);
    }
  }

  function fetchStorage() {
    fetch(API_BASE + "/mesh/storage", { cache: "no-store", headers: authHeaders() })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        // Store the appliance's own numbers and a timestamp so the reader
        // can see this is a reading taken at a moment, not a live truth.
        STORAGE = data || {};
        STORAGE._fetched_at = Date.now();
        activityCards.forEach(function (card) { renderDisk(card); });
      })
      .catch(function () { /* the disk is decoration; its absence is not an error */ });
  }

  function buildActivityCard(entry) {
    var card = make("article", "card activity-card");
    card.setAttribute("data-state", entry.state || "unknown");

    var head = make("div", "card-head");
    var dot = make("span", "dot " + (entry.state || "unknown"));
    head.appendChild(dot);
    head.appendChild(make("h3", null, entry.target));
    var badge = make("span", "badge act-" + (entry.state || "unknown"),
                     stateLabel(entry.state));
    head.appendChild(badge);
    var pct = make("span", "lat");
    head.appendChild(pct);
    card.appendChild(head);

    // the load meter: compute utilisation, not memory
    var meter = make("div", "load-meter");
    var fill = make("div", "load-fill");
    meter.appendChild(fill);
    card.appendChild(meter);

    var spark = make("div", "spark-wrap");
    card.appendChild(spark);

    var detail = make("div", "act-detail");
    card.appendChild(detail);

    var tasks = make("div", "act-tasks");
    card.appendChild(tasks);

    var reserve = make("div", "act-reserve");
    card.appendChild(reserve);

    // the disk: a donut, the numbers beside it, and what the mesh
    // knows about the corpus
    var disk = make("div", "act-disk");
    card.appendChild(disk);
    var vault = make("div", "act-vault");
    card.appendChild(vault);

    return {
      el: card, dot: dot, badge: badge, pct: pct, fill: fill, spark: spark,
      detail: detail, tasks: tasks, reserve: reserve, disk: disk, vault: vault,
      entry: null, lastState: null, lastHist: null
    };
  }

  function renderActivity(data) {
    var grid = $("#activity-grid");
    if (!grid) return;
    var list = (data && data.targets) || [];
    var empty = $("#activity-empty");
    if (empty) empty.hidden = list.length > 0;

    var seen = {};
    list.forEach(function (entry) {
      if (!entry || !entry.target) return;
      seen[entry.target] = true;
      var card = activityCards.get(entry.target);
      if (!card) {
        card = buildActivityCard(entry);
        activityCards.set(entry.target, card);
        grid.appendChild(card.el);
      }
      updateActivityCard(card, entry);
    });

    activityCards.forEach(function (card, id) {
      if (!seen[id]) {
        card.el.remove();
        activityCards.delete(id);
      }
    });
  }

  function updateActivityCard(card, entry) {
    if (card.lastState !== entry.state) {
      card.lastState = entry.state;
      card.el.setAttribute("data-state", entry.state || "unknown");
      // the dot carries the state too - leaving it on the class it was
      // built with shows an amber dot beside a green IDLE badge
      card.dot.className = "dot " + (entry.state || "unknown");
      card.badge.className = "badge act-" + (entry.state || "unknown");
      setText(card.badge, stateLabel(entry.state));
    }

    var util = entry.util_percent;
    if (util === null || util === undefined || isNaN(util)) {
      setText(card.pct, "—");
      card.fill.style.width = "0%";
    } else {
      var p = clamp(Number(util), 0, 100);
      setText(card.pct, "NPU " + fmtPct(p));
      if (card.fill.style.width !== p + "%") card.fill.style.width = p + "%";
      var color = p >= 65 ? "var(--tm-warn, #f7b955)" : "var(--tm-ok, #3ddc97)";
      card.fill.style.setProperty("--meter-color", color);
    }

    // the sparkline only redraws when the series actually changed
    var hist = entry.history || [];
    var key = hist.length + ":" + (hist.length ? hist[hist.length - 1].t : 0);
    if (key !== card.lastHist) {
      card.lastHist = key;
      card.spark.textContent = "";
      card.spark.appendChild(buildSparkline(hist));
    }

    card.entry = entry;
    card.detail.textContent = "";
    var requests = entry.active_requests || 0;
    if (entry.state === "offline") {
      card.detail.appendChild(activityRow("state", entry.error || "unreachable", "warn"));
    } else {
      card.detail.appendChild(activityRow(
        "requests in flight", String(requests),
        requests > 0 ? "hot" : ""));
      // The CPU is collected by the sampler and was being thrown away.
      // A box that is busy on the CPU while its NPU idles is the case
      // the operator is looking for, and it cannot be seen without this.
      var cpu = entry.cpu_percent;
      if (cpu !== null && cpu !== undefined && !isNaN(cpu)) {
        card.detail.appendChild(activityRow("CPU", fmtPct(Number(cpu))));
      }
      var memUsed = fmtMb(entry.mem_used_mb);
      var memTotal = fmtMb(entry.mem_total_mb);
      if (memUsed) {
        card.detail.appendChild(activityRow(
          "NPU memory resident", memUsed + (memTotal ? " of " + memTotal : "")));
      }
      if (entry.busy_since) {
        card.detail.appendChild(activityRow(
          "busy for", fmtDuration((entry.sampled_at || 0) - entry.busy_since)));
      }
    }

    renderDisk(card);
    renderVaultLine(card);

    card.tasks.textContent = "";
    var taskList = entry.tasks || [];
    if (taskList.length) {
      card.tasks.appendChild(make("span", "act-k", "running now"));
      taskList.forEach(function (t) {
        var row = make("div", "act-task");
        row.appendChild(make("span", "act-task-model", t.model || "—"));
        var bits = [];
        if (t.modality) bits.push(t.modality);
        if (t.age_s !== null && t.age_s !== undefined) bits.push(fmtDuration(t.age_s));
        row.appendChild(make("span", "act-task-meta", bits.join(" · ")));
        if (t.model && entry.target) {
          var stopBtn = make("button", "btn-stop act-stop-btn", "Stop");
          stopBtn.type = "button";
          stopBtn.title = "Stop " + t.model + " on " + entry.target;
          stopBtn.addEventListener("click", function (e) {
            e.stopPropagation();
            stopModelWithConsent(entry.target, t.model);
          });
          row.appendChild(stopBtn);
        }
        card.tasks.appendChild(row);
      });
    }

    card.reserve.textContent = "";
    // The router pinning a model on the box is NOT a reservation - that
    // is the mesh's own claim file. "model hold: none" sitting directly
    // above "RESERVED by someone" reads as a contradiction, so this row
    // names the mechanism instead of borrowing the word.
    if (entry.held_by) {
      card.reserve.appendChild(make("span", "act-k", "pinned by router"));
      card.reserve.appendChild(make("span", "act-v", entry.held_by));
      if ((entry.held_models || []).length) {
        card.reserve.appendChild(make("span", "act-desc", entry.held_models.join(", ")));
      }
    } else {
      card.reserve.appendChild(make("span", "act-k", "pinned by router"));
      card.reserve.appendChild(make("span", "act-v dim", "nothing pinned"));
    }
  }

  /* --------------------------------------------------------- policy edit -- */
  /* Each capability card gets a PRIMARY and a SECONDARY control. The
     choices are the targets in the mesh: picking one means "this target,
     whichever of its models serves the capability". A slot that already
     names a specific model keeps that model as its own choice, so saving
     an untouched card never silently changes which model serves it. */

  function slotChoices(cap, currentEntry) {
    var out = [];
    out.push({ value: "", label: "Not set", kind: null });
    var cur = splitRoute(currentEntry);
    targetOrder.forEach(function (id) {
      var t = targetInfo[id] || {};
      var label = id;
      var name = shortName(t);
      if (name && name !== id) label = id + " — " + name;
      var models = (modelsByCap[cap] || {})[id] || [];
      if (!models.length) {
        label += "  (no " + (CAP_LABEL[cap] || cap) + " model)";
      }
      out.push({ value: id, label: label, kind: kindFamily(t.kind) });
      // The models this target can actually serve for this capability.
      // A policy entry may name a model - "tiiny-b/Qwen/Qwen3.8-27B"
      // is a live policy value right now - so the picker has to offer
      // them. Without this, pinning a model means hand-editing the
      // config file.
      var avail = (modelsByCap[cap] || {})[id] || [];
      avail.forEach(function (m) {
        var value = id + "/" + m;
        if (cur.entry === value) return;
        out.push({
          value: value,
          label: id + " — " + m,
          kind: kindFamily(t.kind)
        });
      });
      // the model this slot names today, if it names one
      if (cur.entry && cur.target === id && cur.model && cur.entry !== id) {
        out.push({
          value: cur.entry,
          label: id + " — " + cur.model + "  (current)",
          kind: kindFamily(t.kind)
        });
      }
    });
    return out;
  }

  function fillSlotSelect(sel, choices, value) {
    sel.textContent = "";
    choices.forEach(function (c) {
      var opt = make("option", null, c.label);
      opt.value = c.value;
      sel.appendChild(opt);
    });
    sel.value = value;
    if (sel.value !== value) {
      // the value is not on the list any more (the target went away)
      var opt = make("option", null, value + "  (unavailable)");
      opt.value = value;
      sel.appendChild(opt);
      sel.value = value;
    }
  }

  // The line under a control: which target is chosen, what it is, and
  // how much it can do for this capability.
  function describeSlot(node, value, cap) {
    node.textContent = "";
    if (!value) {
      node.appendChild(make("span", "desc", "Not set — the mesh default serves this capability."));
      return;
    }
    var parts = splitRoute(value);
    var t = targetInfo[parts.target] || {};
    var badge = make("span", "badge k-" + kindFamily(t.kind), t.kind || "target");
    badge.setAttribute("title", "kind: " + (t.kind || "unknown"));
    node.appendChild(badge);
    node.appendChild(make("span", "tgt", parts.target));
    var name = shortName(t);
    if (name && name !== parts.target) node.appendChild(make("span", "desc", name));
    if (parts.model) {
      node.appendChild(make("span", "desc", "· " + parts.model));
    } else {
      var models = (modelsByCap[cap] || {})[parts.target] || [];
      if (models.length) {
        node.appendChild(
          make("span", "desc", "· " + models.length + " " + (CAP_LABEL[cap] || cap) + " models")
        );
      }
    }
  }

  function setPcStatus(card, text, kind) {
    if (!card.status) return;
    setText(card.status, text || "");
    card.status.className = "pc-status" + (kind ? " " + kind : "");
  }

  function markDirty(card) {
    if (!card) return;
    card.dirty = true;
    if (card.dirtyTag) card.dirtyTag.hidden = false;
    if (card.saveBtn) card.saveBtn.disabled = false;
  }

  function clearDirty(card) {
    if (!card) return;
    card.dirty = false;
    if (card.dirtyTag) card.dirtyTag.hidden = true;
    if (card.saveBtn) card.saveBtn.disabled = true;
  }

  function buildPolicyEditor(card, cap) {
    var edit = make("div", "pc-edit");

    var selPrimary = null;
    var selSecondary = null;
    var notePrimary = null;
    var noteSecondary = null;

    ["primary", "secondary"].forEach(function (slot) {
      var row = make("div", "pc-slot");
      row.setAttribute("data-slot", slot);
      row.appendChild(make("span", "pc-slot-label", slot === "primary" ? "Primary" : "Secondary"));
      var sel = make("select", "control");
      sel.setAttribute(
        "aria-label",
        (slot === "primary" ? "Primary" : "Secondary") + " target for " + (CAP_LABEL[cap] || cap)
      );
      row.appendChild(sel);
      var note = make("span", "pc-slot-note");
      row.appendChild(note);
      edit.appendChild(row);
      if (slot === "primary") {
        selPrimary = sel;
        notePrimary = note;
      } else {
        selSecondary = sel;
        noteSecondary = note;
      }
      sel.addEventListener("change", function () {
        card.pending[slot] = sel.value;
        markDirty(card);
        describeSlot(note, sel.value, cap);
        setPcStatus(card, "Not saved yet.", "");
      });
    });

    var actions = make("div", "pc-edit-actions");
    var save = make("button", "btn", "Save routing");
    save.type = "button";
    save.disabled = true;
    var dirty = make("span", "pc-dirty", "unsaved");
    dirty.hidden = true;
    var status = make("span", "pc-status");
    actions.appendChild(save);
    actions.appendChild(dirty);
    actions.appendChild(status);
    edit.appendChild(actions);

    card.saveBtn = save;
    card.dirtyTag = dirty;
    card.status = status;
    card.selPrimary = selPrimary;
    card.selSecondary = selSecondary;
    card.notePrimary = notePrimary;
    card.noteSecondary = noteSecondary;
    card.pending = { primary: null, secondary: null };
    card.cap = cap;

    save.addEventListener("click", function () {
      savePolicy(card, cap);
    });

    return edit;
  }

  function syncPolicyEditor(card, cap, entry) {
    if (!card.selPrimary) return;
    var cur = entry || {};
    var choicesP = slotChoices(cap, cur.primary);
    var choicesS = slotChoices(cap, cur.secondary);

    var valP = card.pending.primary !== null ? card.pending.primary : (splitRoute(cur.primary).entry || "");
    var valS = card.pending.secondary !== null ? card.pending.secondary : (splitRoute(cur.secondary).entry || "");

    // a pending choice that is no longer on the list stays on the list
    if (card.pending.primary !== null && !choicesP.some(function (c) { return c.value === card.pending.primary; })) {
      choicesP.push({ value: card.pending.primary, label: card.pending.primary, kind: null });
    }
    if (card.pending.secondary !== null && !choicesS.some(function (c) { return c.value === card.pending.secondary; })) {
      choicesS.push({ value: card.pending.secondary, label: card.pending.secondary, kind: null });
    }

    fillSlotSelect(card.selPrimary, choicesP, valP);
    fillSlotSelect(card.selSecondary, choicesS, valS);
    describeSlot(card.notePrimary, valP, cap);
    describeSlot(card.noteSecondary, valS, cap);
  }

  function savePolicy(card, cap) {
    var key = readKey();
    var primary = card.selPrimary.value;
    var secondary = card.selSecondary.value;

    if (!key) {
      setPcStatus(card, "The gateway needs its key before it will accept a change.", "err");
      revealKeyField();
      return;
    }

    card.saveBtn.disabled = true;
    setPcStatus(card, "Saving…", "");

    apiWrite("/mesh/policy", {
      capability: cap,
      // "" clears the slot; a target id means "this target, whichever of
      // its models serves the capability"
      primary: primary,
      secondary: secondary
    }).then(function (res) {
      if (!res.ok) {
        // keep the operator's selection: a rejected change must not
        // silently revert to what the server happened to hold
        markDirty(card);
        card.saveBtn.disabled = false;
        setPcStatus(card, res.error || "the gateway rejected the change", "err");
        return;
      }
      card.pending.primary = null;
      card.pending.secondary = null;
      clearDirty(card);
      setPcStatus(card, "Saved. The mesh reloaded it from the config file.", "ok");
      fetchMesh();
    }).catch(function (err) {
      card.saveBtn.disabled = false;
      markDirty(card);
      setPcStatus(card, describeError(err), "err");
    });
  }

  function renderPolicy(policy, capabilities) {
    var grid = $("#policy-grid");
    if (!grid) return;
    var data = policy || {};
    var caps = CAP_ORDER.slice();
    Object.keys(data).forEach(function (k) {
      if (caps.indexOf(k) === -1) caps.push(k);
    });
    Object.keys(capabilities || {}).forEach(function (k) {
      if (caps.indexOf(k) === -1) caps.push(k);
    });

    var seen = {};
    caps.forEach(function (cap) {
      var entry = data[cap] || {};
      var card = policyCards.get(cap);
      if (!card) {
        card = buildPolicyCard(cap);
        policyCards.set(cap, card);
        grid.appendChild(card.el);
      }
      seen[cap] = true;

      var primary = entry.primary || null;
      var secondary = entry.secondary || null;

      fillRouteChip(card, "primary", primary);
      fillRouteChip(card, "secondary", secondary);

      card.roleS.hidden = !secondary;
      card.chipS.hidden = !secondary;
      card.link.hidden = !secondary;

      if (!primary) {
        setText(card.note, "Not configured - requests for this capability fall back to the mesh default.");
      } else if (!secondary) {
        setText(card.note, "No secondary - if the primary goes down this capability has nowhere to fall back to.");
      } else {
        setText(card.note, "");
      }

      syncPolicyEditor(card, cap, entry);

      var capInfo = (capabilities || {})[cap] || null;
      var avail = capInfo && Array.isArray(capInfo.available) ? capInfo.available : [];
      setText(
        card.meta,
        avail.length ? avail.length + " available" : primary ? "configured" : ""
      );

      var availKey = avail.join("|");
      if (availKey !== card.lastAvail) {
        card.lastAvail = availKey;
        card.list.textContent = "";
        avail.forEach(function (id) {
          var li = make("li", null, id);
          li.title = id;
          card.list.appendChild(li);
        });
        setText(card.summary, avail.length ? avail.length + " available model" + (avail.length === 1 ? "" : "s") : "available models");
        card.details.hidden = avail.length === 0;
      }

      // the slots are objects now, so compare them by their entry - a
      // reference check would flash the chip on every poll
      var primaryKey = splitRoute(primary).entry;
      var secondaryKey = splitRoute(secondary).entry;
      if (card.lastPrimary !== primaryKey) {
        if (card.lastPrimary !== null) flash(card.chipP);
        card.lastPrimary = primaryKey;
      }
      if (card.lastSecondary !== secondaryKey) {
        if (card.lastSecondary !== null) flash(card.chipS);
        card.lastSecondary = secondaryKey;
      }
    });

    policyCards.forEach(function (card, cap) {
      if (!seen[cap]) {
        card.el.remove();
        policyCards.delete(cap);
      }
    });

    reorder(grid, Array.prototype.slice.call(caps).filter(function (c) {
      return policyCards.has(c);
    }).map(function (c) {
      return policyCards.get(c).el;
    }));
  }

  function buildTargetCard() {
    var card = make("article", "card target");

    var head = make("div", "card-head");
    var dot = make("span", "dot");
    var h3 = make("h3", "tname");
    var badge = make("span", "badge");
    var lat = make("span", "lat");
    head.appendChild(dot);
    head.appendChild(h3);
    head.appendChild(badge);
    head.appendChild(lat);

    var meter = make("div", "meter");
    var meterTop = make("div", "meter-top");
    // This meter is NPU MEMORY - how much of the pool resident models
    // have allocated. It is not a load meter: a box with a model loaded
    // and nothing running reads high here and is idle. The live load
    // lives in the Device activity panel.
    var meterLabel = make("span", null, "NPU memory");
    var meterVal = make("span", "meter-value");
    var meterStrong = make("b", null, "—");
    var meterOf = make("em", null, "");
    meterVal.appendChild(meterStrong);
    meterVal.appendChild(meterOf);
    meterTop.appendChild(meterLabel);
    meterTop.appendChild(meterVal);
    var bar = make("div", "meter-bar");
    var fill = make("div", "meter-fill");
    bar.appendChild(fill);
    meter.appendChild(meterTop);
    meter.appendChild(bar);

    var load = make("div", "tload");
    var loadDot = make("span", "dot");
    var loadText = make("span", null, "");
    load.appendChild(loadDot);
    load.appendChild(loadText);

    var stats = make("div", "target-stats");
    var models = make("span");
    var prio = make("span");
    var mlink = make("button", "tlink", "browse models");
    mlink.type = "button";
    mlink.title = "See every model this target offers";
    stats.appendChild(mlink);
    stats.appendChild(models);
    stats.appendChild(prio);

    var roles = make("div", "chiprow roles");

    var caps = make("div", "chiprow");

    var resident = make("div", "resident");
    var resLabel = make("span", "res-label", "resident");
    resident.appendChild(resLabel);

    var note = make("p", "note");

    card.appendChild(head);
    card.appendChild(meter);
    card.appendChild(load);
    card.appendChild(stats);
    card.appendChild(roles);
    card.appendChild(caps);
    card.appendChild(resident);
    card.appendChild(note);

    return {
      el: card, dot: dot, name: h3, badge: badge, lat: lat,
      meter: meter, meterStrong: meterStrong, meterOf: meterOf, fill: fill,
      load: load, loadDot: loadDot, loadText: loadText,
      models: models, prio: prio, mlink: mlink, roles: roles, caps: caps,
      resident: resident, note: note,
      lastState: null, lastCaps: null, lastRes: null, lastRoles: null,
      lastLoad: null
    };
  }

  function renderTargets(targets, roles) {
    var grid = $("#target-grid");
    if (!grid) return;
    var list = Array.isArray(targets) ? targets.slice() : [];

    list.sort(function (a, b) {
      var pa = a && a.priority !== undefined && a.priority !== null ? a.priority : 999;
      var pb = b && b.priority !== undefined && b.priority !== null ? b.priority : 999;
      if (pa !== pb) return pa - pb;
      return String((a && a.id) || "").localeCompare(String((b && b.id) || ""));
    });

    kindByTarget = {};
    list.forEach(function (t) {
      if (t && t.id) kindByTarget[t.id] = kindFamily(t.kind);
    });

    var seen = {};
    list.forEach(function (t) {
      if (!t || !t.id) return;
      seen[t.id] = true;
      var card = targetCards.get(t.id);
      if (!card) {
        card = buildTargetCard();
        targetCards.set(t.id, card);
        grid.appendChild(card.el);
      }
      updateTargetCard(card, t, roles[t.id]);
    });

    targetCards.forEach(function (card, id) {
      if (!seen[id]) {
        card.el.remove();
        targetCards.delete(id);
      }
    });

    reorder(grid, list.filter(function (t) {
      return t && t.id && targetCards.has(t.id);
    }).map(function (t) {
      return targetCards.get(t.id).el;
    }));
  }

  function updateTargetCard(card, t, roles) {
    var st = healthState(t);
    card.el.setAttribute("data-state", st);
    if (card.lastState !== st) {
      card.dot.className = "dot " + st;
      card.lastState = st;
    }
    setText(card.name, t.id);
    setText(card.badge, t.kind ? String(t.kind) : "target");
    card.badge.className = "badge k-" + kindFamily(t.kind);
    card.badge.setAttribute("title", "kind: " + (t.kind || "unknown"));

    var latText = st === "down" && t.http ? "HTTP " + t.http : fmtMs(t.ms);
    if (card.lat.textContent !== latText) {
      setText(card.lat, latText);
    }

    // NPU meter - only for the appliances that report one.
    var pct = t.npu_used_percent;
    if (pct === undefined || pct === null || isNaN(pct)) {
      card.meter.hidden = true;
    } else {
      card.meter.hidden = false;
      var p = clamp(Number(pct), 0, 100);
      var total = fmtMb(t.npu_total_mb);
      setText(card.meterStrong, fmtPct(p));
      setText(card.meterOf, total ? "of " + total : "");
      var color = p >= 90 ? "var(--tm-down, #ff6f7d)" : p >= 65 ? "var(--tm-warn, #f7b955)" : "var(--tm-ok, #3ddc97)";
      card.fill.style.setProperty("--meter-color", color);
      if (card.fill.style.width !== p + "%") card.fill.style.width = p + "%";
    }

    // live load - the answer to "is this box working right now".
    // It comes from the activity sampler, not from the NPU memory meter
    // above: memory says how much is allocated, this says how much is
    // actually computing.
    var loadPct = t.npu_load_percent;
    var loadState = t.npu_state;
    var loadKey = loadState + ":" + loadPct + ":" + (t.active_requests || 0);
    if (loadKey !== card.lastLoad) {
      card.lastLoad = loadKey;
      if (loadState === "busy") {
        card.load.hidden = false;
        card.loadDot.className = "dot busy";
        setText(card.loadText,
          "busy" + (loadPct === undefined || loadPct === null
            ? "" : " · " + fmtPct(Number(loadPct)) + " NPU load") +
          (t.active_requests ? " · " + t.active_requests + " request" +
            (t.active_requests === 1 ? "" : "s") + " in flight" : ""));
      } else if (loadState === "offline") {
        card.load.hidden = false;
        card.loadDot.className = "dot down";
        setText(card.loadText, "unreachable");
      } else if (loadState === "idle") {
        card.load.hidden = false;
        card.loadDot.className = "dot up";
        setText(card.loadText, "idle" + (loadPct === undefined || loadPct === null
          ? "" : " · " + fmtPct(Number(loadPct)) + " NPU load"));
      } else {
        card.load.hidden = true;
      }
    }

    // model counts
    var served = t.models_served;
    var totalModels = t.models_total;
    if (served === undefined && totalModels === undefined) {
      setText(card.models, "");
    } else {
      // The ROUTING view and the PROVIDER view are different numbers
      // and the card has to say which is which. OpenRouter serves 439
      // models and the allow-list names one, so "1 of 1" would be a
      // lie by omission.
      var offered = t.provider_count;
      setText(
        card.models,
        (served === undefined || served === null ? "?" : fmtInt(served)) +
          " routable" +
          (offered === undefined || offered === null
            ? ""
            : " · " + fmtInt(offered) + " offered")
      );
    }
    if (card.mlink) {
      card.mlink.onclick = function () {
        loadModels(t.id);
        selectTab("models");
      };
    }
    setText(card.prio, t.priority === undefined || t.priority === null ? "" : "priority " + t.priority);

    // policy roles on this target
    var roleKey = roles
      ? roles.primary.join(",") + "|" + roles.secondary.join(",")
      : "";
    if (roleKey !== card.lastRoles) {
      card.lastRoles = roleKey;
      card.roles.textContent = "";
      if (roles) {
        roles.primary.forEach(function (cap) {
          card.roles.appendChild(roleBadge(cap, "primary"));
        });
        roles.secondary.forEach(function (cap) {
          card.roles.appendChild(roleBadge(cap, "secondary"));
        });
      }
    }

    // capabilities
    var capKey = Array.isArray(t.capabilities) ? t.capabilities.join(",") : "";
    if (capKey !== card.lastCaps) {
      card.lastCaps = capKey;
      card.caps.textContent = "";
      (t.capabilities || []).forEach(function (c) {
        card.caps.appendChild(make("span", "cap-chip", c));
      });
    }

    // resident models
    var resKey = Array.isArray(t.resident) ? t.resident.join("|") : "";
    if (resKey !== card.lastRes) {
      card.lastRes = resKey;
      var res = t.resident || [];
      card.resident.textContent = "";
      card.resident.appendChild(make("span", "res-label", "resident"));
      if (!res.length) {
        card.resident.appendChild(make("span", "res-model", "none loaded"));
      } else {
        res.slice(0, 3).forEach(function (m) {
          var chip = make("span", "res-model", m);
          chip.title = m;
          card.resident.appendChild(chip);
        });
        if (res.length > 3) {
          card.resident.appendChild(make("span", "res-model", "+" + (res.length - 3) + " more"));
        }
      }
    }

    setText(card.note, t.note || "");
  }

  function roleBadge(cap, role) {
    var b = make("span", "role-badge " + (role === "primary" ? "p" : "s"));
    b.appendChild(make("span", "sr-only", role === "primary" ? "primary for " : "secondary for "));
    b.appendChild(make("span", null, (role === "primary" ? "▲ " : "▽ ") + cap));
    b.title = (role === "primary" ? "primary" : "secondary") + " for " + cap;
    return b;
  }

  // Keep DOM order in sync with the data order, but only when it actually
  // changed - moving nodes around loses keyboard focus.
  function reorder(parent, ordered) {
    var current = Array.prototype.slice.call(parent.children);
    var same = current.length === ordered.length;
    if (same) {
      for (var i = 0; i < ordered.length; i++) {
        if (current[i] !== ordered[i]) {
          same = false;
          break;
        }
      }
    }
    if (same) return;
    ordered.forEach(function (node) {
      parent.appendChild(node);
    });
  }

  function renderTotals(totals, targets, policy) {
    var t = totals || {};
    var list = targets || [];
    var up = 0;
    list.forEach(function (x) {
      if (healthState(x) === "up") up++;
    });
    var targetCount = t.targets !== undefined && t.targets !== null ? t.targets : list.length;
    var upCount = t.up !== undefined && t.up !== null ? t.up : up;
    var models = t.models;
    if (models === undefined || models === null) {
      models = list.reduce(function (sum, x) {
        return sum + (Number(x && x.models_total) || 0);
      }, 0);
    }
    var chatRoutable = t.chat_routable;

    var upStat = $("#stat-up");
    if (upStat) {
      setText(upStat.querySelector(".v .n"), fmtInt(upCount));
      setText(upStat.querySelector(".v .of"), " / " + fmtInt(targetCount));
      upStat.classList.toggle("good", targetCount > 0 && upCount === targetCount);
      upStat.classList.toggle("warn", targetCount > 0 && upCount < targetCount);
    }
    setText($("#stat-models .v .n"), fmtInt(models));
    setText(
      $("#stat-chat .v .n"),
      chatRoutable === undefined || chatRoutable === null ? "—" : fmtInt(chatRoutable)
    );
    // how many capabilities have a primary route. The gateway counts them;
    // fall back to counting the policy ourselves if it does not say.
    var routed = t.capabilities_routed;
    if (routed === undefined || routed === null) {
      routed = (policy || {}).length;
      Object.keys(policy || {}).forEach(function (cap) {
        var entry = (policy || {})[cap] || {};
        if (entry.primary) routed++;
      });
    }
    setText($("#stat-caps .v .n"), fmtInt(routed));
    var capsStat = $("#stat-caps");
    if (capsStat) {
      var withFallback = t.capabilities_with_fallback;
      capsStat.setAttribute(
        "title",
        withFallback === undefined || withFallback === null
          ? "capabilities with a primary route"
          : fmtInt(routed) + " with a primary route, " + fmtInt(withFallback) + " with a fallback"
      );
    }
  }

  /* ---------------------------------------------------------- background -- */

  function applyBackground(theme) {
    var path = backgroundPath(theme && theme.background_url ? theme.background_url : "");
    paintBackground(path);
    updateBackgroundPreview(path);
  }

  function applyAccent(theme) {
    var accent = theme && theme.accent ? String(theme.accent).trim() : "";
    if (!accent) return;
    if (!/^#(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(accent)) return;
    document.documentElement.style.setProperty("--tm-accent", accent);
  }

  /* ---------------------------------------------------------------- key -- */
  /* The write routes need the gateway's key. It is never printed and
     never written to a file - it lives in this browser's localStorage
     and travels as a bearer header. It can also be handed over in the
     page URL as ?key=..., which is then taken out of the address bar. */

  // The key is kept in MEMORY first and in localStorage second.
  //
  // localStorage is a convenience - it keeps the key across visits - and
  // it is not available everywhere: a browser that blocks storage for a
  // page that is not https, or a private window, refuses it silently and
  // the panel then has no key at all. A page that has just been handed
  // a key in its URL must work with it, whatever the browser feels like
  // about storing it.
  var KEY_IN_MEMORY = "";

  function readKey() {
    if (KEY_IN_MEMORY) return KEY_IN_MEMORY;
    try {
      return localStorage.getItem(KEY_KEY) || "";
    } catch (e) {
      return "";
    }
  }

  function writeKey(value) {
    KEY_IN_MEMORY = value || "";
    try {
      if (value) localStorage.setItem(KEY_KEY, value);
      else localStorage.removeItem(KEY_KEY);
    } catch (e) {
      /* private mode - the key still works, it just will not persist */
    }
  }

  // A key handed over in the URL is a convenience for the first visit:
  // pick it up, keep it, and scrub it from the address bar so it does
  // not linger in history or in a screenshot.
  function takeKeyFromUrl() {
    try {
      var m = /[?&]key=([^&#]*)/.exec(location.search);
      if (!m) return "";
      var value = decodeURIComponent(m[1] || "");
      if (value) writeKey(value);
      try {
        var clean = location.pathname + location.hash;
        history.replaceState(null, "", clean);
      } catch (e) {
        /* history is not ours to rewrite - the key still works */
      }
      return value;
    } catch (e) {
      return "";
    }
  }

  function authHeaders() {
    var headers = { Accept: "application/json" };
    var key = readKey();
    if (key) headers["Authorization"] = "Bearer " + key;
    // The agent name says who this page is acting as. It travels with
    // every request, so a reservation made here can also be released
    // here. It is an identity, not a credential - the key is that.
    var agent = resvAgent();
    if (agent) headers["X-Tiiny-Agent"] = agent;
    return headers;
  }

  /* ---------------------------------------------------------- appearance -- */
  /* The appearance area is built by script: the page is a single inlined
     file, and the section is new, so there is no static markup to edit. */

  var bgBust = 0;         // cache-buster, so a fresh upload is not the old file
  var bgAppliedPath = ""; // the path currently painted on the bg layer

  // The gateway reports the background as an absolute loopback URL; the
  // page paints it from its own origin instead, so the two agree and the
  // background does not flicker on every poll.
  function backgroundPath(url) {
    if (!url) return "";
    var s = String(url);
    var i = s.indexOf("/ui/background");
    if (i !== -1) return s.slice(i);
    var j = s.indexOf("://");
    if (j !== -1) {
      var slash = s.indexOf("/", j + 3);
      return slash === -1 ? "" : s.slice(slash);
    }
    return s.charAt(0) === "/" ? s : "";
  }

  function backgroundSrc(path) {
    if (!path) return "";
    // The background image is an <img> or a CSS background, and neither
    // can put a bearer header on a request. The key travels in the
    // query, which is the same way the page takes it in the first
    // place - and on a LAN bind the gateway requires it.
    var q = [];
    if (bgBust) q.push("v=" + bgBust);
    var key = readKey();
    if (key) q.push("key=" + encodeURIComponent(key));
    return path + (q.length ? "?" + q.join("&") : "");
  }

  function paintBackground(path) {
    var layer = $(".bg-layer");
    if (!layer) return;
    if (!path) {
      layer.style.backgroundImage = "";
      layer.classList.add("bg-fallback");
      bgAppliedPath = "";
      return;
    }
    var src = backgroundSrc(path);
    if (src === bgAppliedPath) return;
    var img = new Image();
    img.onload = function () {
      if (bgAppliedPath !== src) return;
      layer.style.backgroundImage = 'url("' + src.replace(/"/g, "%22") + '")';
      layer.classList.remove("bg-fallback");
    };
    img.onerror = function () {
      if (bgAppliedPath !== src) return;
      layer.style.backgroundImage = "";
      layer.classList.add("bg-fallback");
    };
    bgAppliedPath = src;
    layer.classList.add("bg-fallback");
    img.src = src;
  }

  function setApStatus(text, kind) {
    var node = $("#ap-status");
    if (!node) return;
    setText(node, text || "");
    node.className = "pc-status" + (kind ? " " + kind : "");
  }

  function updateBackgroundPreview(path) {
    var preview = $("#ap-preview");
    if (!preview) return;
    if (path) {
      preview.style.backgroundImage = 'url("' + backgroundSrc(path).replace(/"/g, "%22") + '")';
      preview.classList.remove("empty");
      setText(preview, "");
    } else {
      preview.style.backgroundImage = "";
      preview.classList.add("empty");
      setText(preview, "No background image set.");
    }
    var rm = $("#ap-remove");
    if (rm) rm.disabled = !path;
  }

  function uploadBackground(file) {
    if (!file) return;
    if (BG_TYPES.indexOf(file.type) === -1) {
      setApStatus("That is not a png, jpeg, webp or gif - the gateway only takes those.", "err");
      return;
    }
    if (file.size > MAX_BG_BYTES) {
      setApStatus(
        "That image is " + fmtMb(file.size / 1048576) + " MB - the limit is 12 MB.",
        "err"
      );
      return;
    }
    if (!readKey()) {
      setApStatus("The gateway needs its key before it will accept an upload.", "err");
      revealKeyField();
      return;
    }

    var headers = { "Content-Type": file.type };
    var key = readKey();
    if (key) headers["Authorization"] = "Bearer " + key;

    setApStatus("Uploading…", "");
    fetch(API_BASE + "/ui/background", {
      method: "POST",
      headers: headers,
      body: file
    }).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        try {
          data = text ? JSON.parse(text) : null;
        } catch (e) {
          data = null;
        }
        if (!res.ok) {
          setApStatus((data && data.error) || ("the gateway answered HTTP " + res.status), "err");
          return null;
        }
        return data;
      });
    }).then(function (data) {
      if (!data) return;
      bgBust = Date.now();
      var path = backgroundPath(data.background_url || "/ui/background");
      paintBackground(path);
      updateBackgroundPreview(path);
      setApStatus("Background updated.", "ok");
    }).catch(function (err) {
      setApStatus(describeError(err), "err");
    });
  }

  function removeBackground() {
    if (!readKey()) {
      setApStatus("The gateway needs its key before it will accept a removal.", "err");
      revealKeyField();
      return;
    }
    setApStatus("Removing…", "");
    apiDelete("/ui/background").then(function (res) {
      if (!res.ok) {
        setApStatus(res.error || "the gateway rejected the removal", "err");
        return;
      }
      bgBust = Date.now();
      paintBackground("");
      updateBackgroundPreview("");
      setApStatus("Background removed.", "ok");
    }).catch(function (err) {
      setApStatus(describeError(err), "err");
    });
  }

  function revealKeyField() {
    // Appearance is inside the Overview tab; switch there first so it is visible.
    selectTab("overview");
    var field = $("#ap-key");
    if (!field) return;
    var section = $("#appearance");
    if (section) {
      section.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    try {
      field.focus({ preventScroll: true });
    } catch (e) {
      field.focus();
    }
  }

  function buildAppearance() {
    var section = make("section", "section");
    section.id = "appearance";
    section.setAttribute("aria-labelledby", "h-appearance");

    var head = make("div", "section-head");
    var h2 = make("h2", null, "Appearance");
    h2.id = "h-appearance";
    head.appendChild(h2);
    head.appendChild(make("span", "hint", "theme, background image and the gateway key"));
    section.appendChild(head);

    var grid = make("div", "ap-grid");

    /* -- theme ------------------------------------------------------ */
    var themeCard = make("div", "card ap-card");
    var themeTitleGroup = make("div", "settings-title-group");
    themeTitleGroup.appendChild(make("h3", null, "Theme"));
    var themeHelp = makeCardInfoButton("theme");
    if (themeHelp) themeTitleGroup.appendChild(themeHelp);
    themeCard.appendChild(themeTitleGroup);
    themeCard.appendChild(
      make(
        "p",
        "ap-sub",
        "Follow your operating system's light or dark setting, or pin the panel to Light or Dark."
      )
    );
    var themeSeg = make("div", "seg");
    themeSeg.setAttribute("data-theme-control", "1");
    themeSeg.setAttribute("role", "radiogroup");
    themeSeg.setAttribute("aria-label", "Theme");
    [["system", "System"], ["light", "Light"], ["dark", "Dark"]].forEach(function (pair) {
      var b = make("button", "seg-btn", pair[1]);
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("data-theme-choice", pair[0]);
      b.setAttribute("aria-checked", "false");
      b.addEventListener("click", function () {
        setTheme(pair[0]);
      });
      themeSeg.appendChild(b);
    });
    var themeRow = make("div", "ap-row");
    themeRow.appendChild(themeSeg);
    themeCard.appendChild(themeRow);
    themeCard.appendChild(make("p", "ap-note", "Saved in this browser's local storage and applied before first paint."));
    grid.appendChild(themeCard);

    /* -- background image ------------------------------------------- */
    var bgCard = make("div", "card ap-card");
    var bgTitleGroup = make("div", "settings-title-group");
    bgTitleGroup.appendChild(make("h3", null, "Background image"));
    var bgHelp = makeCardInfoButton("bg_image");
    if (bgHelp) bgTitleGroup.appendChild(bgHelp);
    bgCard.appendChild(bgTitleGroup);
    bgCard.appendChild(
      make(
        "p",
        "ap-sub",
        "A png, jpeg, webp or gif, up to 12 MB. It sits behind the whole page, under a veil so the text stays readable."
      )
    );

    var preview = make("div", "ap-preview empty");
    preview.id = "ap-preview";
    preview.setAttribute("role", "img");
    preview.setAttribute("aria-label", "current background image");
    bgCard.appendChild(preview);

    var row = make("div", "ap-row");
    var file = make("input", "control");
    file.type = "file";
    file.id = "ap-file";
    file.accept = "image/png,image/jpeg,image/webp,image/gif";
    file.addEventListener("change", function () {
      var f = file.files && file.files[0];
      uploadBackground(f);
      // allow the same file to be picked again
      try {
        file.value = "";
      } catch (e) {
        /* some browsers refuse to reset it - harmless */
      }
    });
    row.appendChild(file);

    var remove = make("button", "btn", "Remove");
    remove.type = "button";
    remove.id = "ap-remove";
    remove.disabled = true;
    remove.addEventListener("click", removeBackground);
    row.appendChild(remove);
    bgCard.appendChild(row);

    bgCard.appendChild(make("p", "ap-note", "The image is stored on the gateway and survives a restart."));
    grid.appendChild(bgCard);

    /* -- gateway key ------------------------------------------------ */
    var keyCard = make("div", "card ap-card");
    var keyTitleGroup = make("div", "settings-title-group");
    keyTitleGroup.appendChild(make("h3", null, "Gateway key"));
    var keyHelp = makeCardInfoButton("gateway_key");
    if (keyHelp) keyTitleGroup.appendChild(keyHelp);
    keyCard.appendChild(keyTitleGroup);
    keyCard.appendChild(
      make(
        "p",
        "ap-sub",
        "Reading the dashboard needs no key. Changing the routing policy or the background does."
      )
    );

    var keyRow = make("div", "ap-key-row");
    var keyField = make("input", "control");
    keyField.type = "password";
    keyField.id = "ap-key";
    keyField.placeholder = "paste the gateway key";
    keyField.autocomplete = "off";
    keyField.spellcheck = false;
    keyField.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        keySave.click();
      }
    });
    keyRow.appendChild(keyField);

    var keySave = make("button", "btn", "Save key");
    keySave.type = "button";
    keySave.addEventListener("click", function () {
      var value = keyField.value.trim();
      keyField.value = "";
      if (!value) {
        writeKey("");
        setApStatus("Key cleared.", "");
        return;
      }
      // Validate the key against the gateway before persisting.
      // Use /mesh/storage since it's a light GET endpoint that returns
      // appliance storage data when the key is accepted, or 401 when
      // rejected. Avoid using /mesh/ui here to not interfere with the
      // main poll that carries the shared authHeaders().
      var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
      var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 10000) : null;
      var opts = {
        method: "GET",
        cache: "no-store",
        headers: {
          Accept: "application/json",
          "Authorization": "Bearer " + value
        },
        signal: ctrl ? ctrl.signal : undefined
      };
      fetch(API_BASE + "/mesh/storage", opts).then(function (res) {
        if (timer) clearTimeout(timer);
        return res.text().then(function (text) {
          if (res.ok) {
            writeKey(value);
            keyField.value = "";
            setApStatus("Key saved and validated.", "ok");
            // Reload all panels that depend on auth so a correct key
            // that was entered after a 401 will populate previously
            // empty sections (Tiiny Status, Vaults, Week, Management).
            try { fetchMesh(); } catch (e) { /* non-fatal */ }
            try { fetchActivity(); } catch (e) { /* non-fatal */ }
            try { fetchStorage(); } catch (e) { /* non-fatal */ }
            // Reset the Vaults tab's "loaded once" guard so it
            // re-fetches with the new key on the next tab visit.
            if (vaultTab) { vaultTab.loaded = false; }
          } else {
            keyField.value = value;
            setApStatus(
              (res.status === 401 || res.status === 403)
                ? "Key rejected by the gateway. Please check the value."
                : "Key did not validate (HTTP " + res.status + ").",
              "err"
            );
          }
        });
      }).catch(function (err) {
        keyField.value = value;
        setApStatus("Key validation failed: " + describeError(err), "err");
      });
    });
    keyRow.appendChild(keySave);
    keyCard.appendChild(keyRow);

    // Status line for key validation feedback.
    var keyStatus = make("p", "ap-status");
    keyStatus.id = "ap-key-status";
    keyStatus.textContent = "";
    keyCard.appendChild(keyStatus);

    keyCard.appendChild(
      make(
        "p",
        "ap-note",
        "It stays in this browser's local storage and is sent as a bearer header. You can also open the page once with ?key=… and the dashboard will keep it."
      )
    );
    grid.appendChild(keyCard);

    section.appendChild(grid);

    var status = make("p", "pc-status");
    status.id = "ap-status";
    section.appendChild(status);

    return section;
  }

  /* --------------------------------------------------------------- api -- */

  function describeError(err) {
    if (!err) return "unknown error";
    if (err.name === "AbortError") {
      return "the request timed out after " + Math.round(REQUEST_TIMEOUT_MS / 1000) + "s";
    }
    if (err.name === "TypeError") {
      return "the gateway refused the connection (it may be down, or blocking this origin)";
    }
    return err.message || String(err);
  }

  // A write that speaks JSON. Resolves with {ok, error} - the server's
  // own error text is kept, because it says what was actually wrong.
  function apiWrite(path, body) {
    var headers = authHeaders();
    headers["Content-Type"] = "application/json";
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, REQUEST_TIMEOUT_MS) : null;
    var opts = { method: "POST", headers: headers, body: JSON.stringify(body) };
    if (ctrl) opts.signal = ctrl.signal;

    return fetch(API_BASE + path, opts).then(function (res) {
      if (timer) clearTimeout(timer);
      return res.text().then(function (text) {
        var data = null;
        try {
          data = text ? JSON.parse(text) : null;
        } catch (e) {
          data = null;
        }
        if (!res.ok) {
          return {
            ok: false,
            status: res.status,
            reason: (data && data.reason) || null,
            data: data,
            error: (data && data.error) || ("the gateway answered HTTP " + res.status)
          };
        }
        return { ok: true, status: res.status, data: data };
      });
    });
  }

  function apiDelete(path) {
    var headers = authHeaders();
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, REQUEST_TIMEOUT_MS) : null;
    var opts = { method: "DELETE", headers: headers };
    if (ctrl) opts.signal = ctrl.signal;

    return fetch(API_BASE + path, opts).then(function (res) {
      if (timer) clearTimeout(timer);
      return res.text().then(function (text) {
        var data = null;
        try {
          data = text ? JSON.parse(text) : null;
        } catch (e) {
          data = null;
        }
        if (!res.ok) {
          return {
            ok: false,
            status: res.status,
            error: (data && data.error) || ("the gateway answered HTTP " + res.status)
          };
        }
        return { ok: true, status: res.status, data: data };
      });
    });
  }

  function stopModelWithConsent(target, model, onSuccess) {
    if (!target || !model) return;
    var reqBody = {
      action: "stop",
      target: target,
      model: model
    };
    apiWrite("/mesh/lifecycle", reqBody).then(function (res) {
      if (res.ok) {
        if (typeof onSuccess === "function") onSuccess();
        pollNow();
        if (modelBrowser && modelBrowser.target === target) {
          loadModels(target);
        }
        return;
      }
      var isStrict = (res.status === 409 && (res.reason === "strict_keep_resident" || (res.data && res.data.reason === "strict_keep_resident")));
      if (isStrict) {
        var msg = "Model \"" + model + "\" on " + target + " is configured as Strict Keep Resident.\n\n" +
          "Are you sure you want to stop it? Stopping a Strict Keep Resident model requires explicit user consent.";
        if (window.confirm(msg)) {
          var consentBody = {
            action: "stop",
            target: target,
            model: model,
            consent: true
          };
          apiWrite("/mesh/lifecycle", consentBody).then(function (res2) {
            if (res2.ok) {
              if (typeof onSuccess === "function") onSuccess();
              pollNow();
              if (modelBrowser && modelBrowser.target === target) {
                loadModels(target);
              }
            } else if (res2.status === 403) {
              window.alert("Cannot stop model: agent credentials cannot consent. A panel or master credential is required.");
            } else {
              window.alert("Failed to stop " + model + ": " + (res2.error || ("HTTP " + res2.status)));
            }
          }).catch(function (err) {
            window.alert("Error stopping model: " + describeError(err));
          });
        }
      } else if (res.status === 403) {
        window.alert("Cannot stop model: agent credentials cannot consent. A panel or master credential is required.");
      } else {
        window.alert("Failed to stop " + model + ": " + (res.error || ("HTTP " + res.status)));
      }
    }).catch(function (err) {
      window.alert("Error stopping model: " + describeError(err));
    });
  }

  function fetchMesh() {
    if (state.loading) return;
    state.loading = true;
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, REQUEST_TIMEOUT_MS) : null;

    // The key goes on this call like every other one. A panel that
    // fetches without it gets a 401 on a gateway bound to the network,
    // and the page then renders empty while the gateway is right there -
    // which reads as a broken panel rather than a missing credential.
    var opts = { cache: "no-store", headers: authHeaders() };
    if (ctrl) opts.signal = ctrl.signal;

    fetch(API_BASE + "/mesh/ui", opts)
      .then(function (res) {
        if (timer) clearTimeout(timer);
        if (!res.ok) throw new Error("the gateway answered HTTP " + res.status + " " + (res.statusText || ""));
        return res.text();
      })
      .then(function (text) {
        var data;
        try {
          data = JSON.parse(text);
        } catch (e) {
          throw new Error("the gateway did not return JSON (got " + text.slice(0, 80).replace(/\s+/g, " ") + ")");
        }
        if (!data || typeof data !== "object") throw new Error("unexpected payload from the gateway");
        state.data = data;
        state.error = null;
        state.lastOk = Date.now();
        clearError();
        renderAll(data);
        setConnection("live");
      })
      .catch(function (err) {
        state.error = err;
        setConnection("down", err);
        renderError(err);
      })
      .then(function () {
        state.loading = false;
        fetchStorage();
        scheduleNext();
      });
  }

  function scheduleNext() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(function () {
      if (document.hidden) {
        // idle while the tab is hidden; resume immediately when it returns
        scheduleNext();
        return;
      }
      fetchMesh();
    }, POLL_MS);
  }

  var pollTimer = null;
  var activityTimer = null;
  var historyTimer = null;
  var HISTORY_POLL_MS = 30000;

  /* The activity poll is separate from the main one on purpose: it is
     small, it is about a different question, and it must not be blocked
     by a slow /mesh/ui (which probes every appliance and can take
     seconds on a cold start). */
  function fetchActivity() {
    fetch(API_BASE + "/mesh/activity", { cache: "no-store", headers: authHeaders() })
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      })
      .then(function (data) {
        renderActivity(data);
      })
      .catch(function (err) {
        // The panel keeps whatever it last knew; a failed activity poll
        // must not blank the section or raise a banner.
        var empty = $("#activity-empty");
        if (empty && !activityCards.size) {
          empty.hidden = false;
          empty.textContent = "The gateway did not report device activity: " + describeError(err);
        }
      })
      .then(function () {
        clearTimeout(activityTimer);
        activityTimer = setTimeout(fetchActivity, ACTIVITY_POLL_MS);
      });
  }

  /* ---------------------------------------------------------- rendering -- */

  function renderAMC(amcData) {
    var grid = $("#amc-grid");
    if (!grid) return;
    grid.innerHTML = "";
    var subsystems = (amcData && amcData.subsystems) || [];
    var empty = $("#amc-empty");
    if (empty) empty.hidden = subsystems.length > 0;

    subsystems.forEach(function (s) {
      var card = make("div", "amc-card");
      var head = make("div", "card-head");
      var dot = make("span", "dot " + (s.state || "unknown"));
      var h3 = make("h3", "", s.label || s.id);
      head.appendChild(dot);
      head.appendChild(h3);
      card.appendChild(head);

      if (s.role) {
        card.appendChild(make("div", "amc-role", s.role));
      }
      if (s.summary) {
        card.appendChild(make("div", "amc-summary", s.summary));
      }

      var details = make("div", "amc-details");
      if (s.detail) {
        Object.keys(s.detail).forEach(function (k) {
          var val = s.detail[k];
          if (val !== null && val !== undefined) {
            var row = make("div", "", k + ": " + (typeof val === "object" ? JSON.stringify(val) : String(val)));
            details.appendChild(row);
          }
        });
      }
      if (s.error) {
        var errRow = make("div", "e-detail", "Error: " + s.error);
        errRow.style.color = "var(--tm-down, #ff6f7d)";
        details.appendChild(errRow);
      }
      card.appendChild(details);
      grid.appendChild(card);
    });
  }

  function money(v) {
    if (v === null || v === undefined || isNaN(Number(v))) return "--";
    return "$" + Number(v).toFixed(2);
  }

  function renderCredits(creditsData) {
    var container = $("#credits-container");
    if (!container) return;
    container.innerHTML = "";
    if (!creditsData) return;

    var card = make("div", "credits-card");
    var head = make("div", "card-head");
    head.appendChild(make("h3", "", "OpenRouter Balance"));
    card.appendChild(head);

    if (creditsData.ok) {
      if (creditsData.scope === "account") {
        // The account balance is credits bought minus credits used. This is
        // the number the card is named after.
        card.appendChild(make("div", "credits-balance", money(creditsData.balance)));
        var used = money(creditsData.total_usage);
        var total = money(creditsData.total_credits);
        card.appendChild(make("div", "credits-detail", "Used " + used + " of " + total + " purchased credits"));
      } else if (creditsData.scope === "key") {
        // No account scope: the key's own remaining budget is all there is.
        card.appendChild(make("div", "credits-balance", money(creditsData.key_limit_remaining)));
        var lim = money(creditsData.key_limit);
        card.appendChild(make("div", "credits-detail", "Remaining on this key's daily budget of " + lim));
        card.appendChild(make("div", "credits-note", "Account-wide balance unavailable - showing this key's daily budget."));
      }

      // The key's daily budget is a rate limit, not a credit balance. It
      // still decides whether a request can be served, so it is shown
      // separately and never as the headline.
      if (creditsData.scope === "account" && creditsData.key_limit_remaining !== null
          && creditsData.key_limit_remaining !== undefined) {
        card.appendChild(make("div", "credits-detail",
          "Key daily budget: " + money(creditsData.key_limit_remaining)
          + " of " + money(creditsData.key_limit) + " remaining"));
      }
    } else {
      card.appendChild(make("div", "credits-balance", "--"));
      card.appendChild(make("div", "credits-detail", creditsData.error || "No credit data available"));
    }

    var actions = make("div", "credits-actions");
    var updated = make("span", "hint", "Updated: " + (creditsData.fetched_at ? fmtTime(creditsData.fetched_at) : "never"));
    var btn = make("button", "btn", "Refresh Credits ↻");
    btn.type = "button";
    btn.addEventListener("click", function () {
      if (btn.disabled) return;
      btn.disabled = true;
      setText(btn, "Refreshing…");
      // A failed fetch must leave the button usable. Without this the
      // card's only way to recover is a page reload.
      var finish = function (label) {
        btn.disabled = false;
        setText(btn, label);
      };
      fetch(API_BASE + "/mesh/openrouter/credits?refresh=1", { cache: "no-store", headers: authHeaders() })
        .then(function (r) {
          if (!r.ok) throw new Error("the gateway answered HTTP " + r.status);
          return r.json();
        })
        .then(function (data) {
          // Keep the fresh reading on screen. The periodic poll reads the
          // gateway's cached copy, which can still be the old one, so
          // remember what we just fetched and let the poll not undo it.
          state.creditsPinned = data;
          renderCredits(data);
        })
        .catch(function (err) {
          console.error("Credits refresh failed", err);
          finish("Retry refresh ↻");
        });
    });

    actions.appendChild(btn);
    actions.appendChild(updated);
    card.appendChild(actions);
    container.appendChild(card);
  }

  function formatRemainingTime(sec) {
    if (sec === null || sec === undefined || sec <= 0) return "resets shortly";
    var h = Math.floor(sec / 3600);
    var m = Math.floor((sec % 3600) / 60);
    if (h > 0) return "resets in " + h + "h " + m + "m";
    return "resets in " + m + "m";
  }

  function renderMiniMaxQuota(quotaData) {
    var container = $("#minimax-quota-container");
    if (!container) return;
    container.innerHTML = "";
    if (!quotaData) return;

    var card = make("div", "credits-card");
    var head = make("div", "card-head");
    var dot = make("span", "dot " + (quotaData.is_exhausted ? "down" : "up"));
    var h3 = make("h3", "", "MiniMax Token Plan");
    var badge = make("span", "badge " + (quotaData.is_exhausted ? "down" : "up"),
                     quotaData.is_exhausted ? "Quota Exhausted" : "Active (Annual Plan)");

    head.appendChild(dot);
    head.appendChild(h3);
    head.appendChild(badge);
    card.appendChild(head);

    if (quotaData.ok) {
      // 5-hour rolling interval meter
      var intWrap = make("div", "quota-meter-wrap");
      var intHead = make("div", "quota-meter-head");
      intHead.appendChild(make("span", "", "5-Hour Rolling Window"));
      var intPct = quotaData.interval_remaining_percent !== null ? quotaData.interval_remaining_percent : 100;
      intHead.appendChild(make("strong", "", fmtPct(intPct) + " remaining"));
      var intBar = make("div", "quota-bar");
      var intFill = make("div", "quota-fill" + (intPct <= 10 ? " exhausted" : intPct <= 25 ? " warn" : ""));
      intFill.style.width = clamp(intPct, 0, 100) + "%";
      intBar.appendChild(intFill);
      intWrap.appendChild(intHead);
      intWrap.appendChild(intBar);
      card.appendChild(intWrap);

      // Weekly quota meter
      var wkWrap = make("div", "quota-meter-wrap");
      var wkHead = make("div", "quota-meter-head");
      wkHead.appendChild(make("span", "", "Weekly Quota Window"));
      var wkPct = quotaData.weekly_remaining_percent !== null ? quotaData.weekly_remaining_percent : 0;
      wkHead.appendChild(make("strong", "", fmtPct(wkPct) + " remaining (" + formatRemainingTime(quotaData.weekly_remains_time_s) + ")"));
      var wkBar = make("div", "quota-bar");
      var wkFill = make("div", "quota-fill" + (wkPct <= 10 ? " exhausted" : wkPct <= 25 ? " warn" : ""));
      wkFill.style.width = clamp(wkPct, 0, 100) + "%";
      wkBar.appendChild(wkFill);
      wkWrap.appendChild(wkHead);
      wkWrap.appendChild(wkBar);
      card.appendChild(wkWrap);

      if (quotaData.is_exhausted) {
        card.appendChild(make("div", "credits-note", "Weekly quota limit reached. Auto-failover is active: all mesh chat requests transparently route to OpenRouter Gemini 3.8 Flash without stalling."));
      } else {
        card.appendChild(make("div", "credits-detail", "Primary cloud model active. Will automatically failover to OpenRouter Gemini if rate-limited."));
      }
    } else {
      card.appendChild(make("div", "credits-detail", quotaData.error || "Unable to read MiniMax quota"));
    }

    var actions = make("div", "credits-actions");
    var updated = make("span", "hint", "Updated: " + (quotaData.fetched_at ? fmtTime(quotaData.fetched_at) : "never"));
    var btn = make("button", "btn", "Refresh Quota ↻");
    btn.type = "button";
    btn.addEventListener("click", function () {
      btn.disabled = true;
      setText(btn, "Refreshing...");
      fetch(API_BASE + "/mesh/minimax/quota?refresh=1", { cache: "no-store", headers: authHeaders() })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          renderMiniMaxQuota(data);
        })
        .catch(function (err) {
          console.error("Quota refresh failed", err);
          btn.disabled = false;
          setText(btn, "Refresh Quota ↻");
        });
    });

    actions.appendChild(btn);
    actions.appendChild(updated);
    card.appendChild(actions);
    container.appendChild(card);
  }

  function updateFallbackButtons(activeTarget) {
    var btnNone = $("#fb-btn-none");
    var btnOr = $("#fb-btn-or");
    var btnMm = $("#fb-btn-mm");
    if (btnNone) {
      if (activeTarget === "none") btnNone.classList.add("active");
      else btnNone.classList.remove("active");
    }
    if (btnOr) {
      if (activeTarget === "openrouter") btnOr.classList.add("active");
      else btnOr.classList.remove("active");
    }
    if (btnMm) {
      if (activeTarget === "minimax") btnMm.classList.add("active");
      else btnMm.classList.remove("active");
    }
  }

  function switchFallback(targetChoice) {
    var status = $("#fb-status");
    if (status) setText(status, "Switching to " + targetChoice + "…");
    apiWrite("/mesh/fallback", { target: targetChoice }).then(function (res) {
      if (!res.ok) {
        if (status) setText(status, "Error: " + (res.error || "switch failed"));
        return;
      }
      var label = targetChoice === "none" ? "None (Strictly Local)" : targetChoice === "openrouter" ? "OpenRouter Gemini" : "MiniMax M3.1";
      if (status) setText(status, "Fallback active: " + label);
      updateFallbackButtons(targetChoice);
      fetchMesh();
    }).catch(function (err) {
      if (status) setText(status, "Error: " + describeError(err));
    });
  }

  var fbInitialized = false;
  function renderFallbackToggle(fbData) {
    var curr = (fbData && fbData.current) || "none";
    updateFallbackButtons(curr);
    var status = $("#fb-status");
    if (status && (!status.textContent || !status.textContent.trim())) {
      var label = curr === "none" ? "None (Strictly Local)" : curr === "openrouter" ? "OpenRouter Gemini" : curr === "minimax" ? "MiniMax M3.1" : (curr || "custom");
      setText(status, "Active: " + label);
    }
    if (!fbInitialized) {
      fbInitialized = true;
      var btnNone = $("#fb-btn-none");
      if (btnNone) {
        btnNone.addEventListener("click", function () { switchFallback("none"); });
      }
      var btnOr = $("#fb-btn-or");
      if (btnOr) {
        btnOr.addEventListener("click", function () { switchFallback("openrouter"); });
      }
      var btnMm = $("#fb-btn-mm");
      if (btnMm) {
        btnMm.addEventListener("click", function () { switchFallback("minimax"); });
      }
    }
  }


  /* ------------------------------------------------- restore on startup -- */

  // The restore switch is a SETTING, and a setting is only half the
  // feature: a switch nobody can read the meaning of is a switch nobody
  // can decide about. So the description is not written here - it comes
  // from the gateway, which is the same place the panel learns what the
  // switch is currently set to. One source of truth for both.

  function updateAutoRestoreButtons(enabled) {
    var on = $("#ar-btn-on");
    var off = $("#ar-btn-off");
    if (on) on.classList.toggle("active", !!enabled);
    if (off) off.classList.toggle("active", !enabled);
  }

  function renderAutoRestoreToggle(state) {
    if (!state) return;
    arState = state;
    updateAutoRestoreButtons(!!state.enabled);
    var status = $("#ar-status");
    if (status) {
      setText(status, state.enabled
        ? ("On - " + (state.effect || "the gateway will re-load the keep_resident models"))
        : ("Off - " + (state.effect || "the gateway leaves the appliances alone at startup")));
    }
    // The PROSE that explains the switch is behind the description
    // button, not in the panel: it is long, and it is the gateway's own
    // wording rather than a second copy written here. What stays in the
    // open is the STATE - which is the part that changes.
    var desc = $("#ar-desc");
    if (desc) {
      var targets = state.targets && state.targets.length ? state.targets.join(", ") : "no target";
      setText(desc, "Currently " + (state.enabled ? "on" : "off") +
        " (default: " + (state.default ? "on" : "off") +
        "). Targets with a keep-resident model: " + targets + ".");
    }
    if (!arInitialized) {
      arInitialized = true;
      var btnOn = $("#ar-btn-on");
      if (btnOn) btnOn.addEventListener("click", function () { switchAutoRestore(true); });
      var btnOff = $("#ar-btn-off");
      if (btnOff) btnOff.addEventListener("click", function () { switchAutoRestore(false); });
    }
  }

  var arInitialized = false;
  // The last state the gateway reported, kept so the description button
  // can open the gateway's OWN wording at the moment it is pressed,
  // rather than a second copy of it written here that could drift.
  var arState = null;
  function switchAutoRestore(enabled) {
    var status = $("#ar-status");
    if (status) setText(status, "Saving…");
    apiWrite("/mesh/config/auto_restore", { enabled: !!enabled }).then(function (res) {
      if (!res || !res.ok) {
        if (status) setText(status, "Error: " + ((res && res.error) || "the change was refused"));
        return;
      }
      // apiWrite nests the body under `data` - the top level carries only
      // ok/status/error.
      var payload = res.data || {};
      renderAutoRestoreToggle(payload.auto_restore);
      fetchMesh();
    }).catch(function (err) {
      if (status) setText(status, "Error: " + describeError(err));
    });
  }



  /* ----------------------------------------------------- keep resident -- */

  // The LIST half of the restore feature. The switch half is the row above
  // it, and they have to be read together: a list with the switch off
  // restores nothing. So they live on one screen and the description says
  // so in as many words.
  //
  // The gateway is the only writer. The panel never writes the config
  // file directly and never loads a model - it asks the gateway, which is
  // the thing that knows what a box can hold.

  function renderKeepResident(state) {
    krState = state;
    var list = $("#kr-list");
    var desc = $("#kr-desc");
    if (!list) return;
    if (!state) {
      list.innerHTML = "";
      if (desc) setText(desc, "");
      return;
    }
    // The effect, not the prose: the effect is the live answer to "what
    // happens to these models", and it is what says the switch is OFF and
    // the lists would restore nothing. The explanation of the feature is
    // behind the description button.
    if (desc) setText(desc, state.effect || "");
    var targets = state.targets || {};
    var ids = Object.keys(targets);
    var html = "";
    ids.forEach(function (tid) {
      var row = targets[tid] || {};
      var models = row.models || [];
      var mode = row.mode || "convenience";
      var available = (state.available || {})[tid] || [];
      html += '<div class="kr-box" data-target="' + tid + '">';
      html += '<div class="kr-box-top">';
      html += '  <span class="kr-box-name">' + tid + '</span>';
      html += '  <span class="kr-mode-wrap">';
      html += '    <label class="kr-mode-label" for="kr-mode-' + tid + '">Policy mode:</label>';
      html += '    <select class="kr-mode-select" id="kr-mode-' + tid + '" data-mode-for="' + tid + '">';
      html += '      <option value="convenience"' + (mode === "convenience" ? ' selected' : '') + '>Convenience (evictable on demand)</option>';
      html += '      <option value="strict"' + (mode === "strict" ? ' selected' : '') + '>Strict (never evict without user consent)</option>';
      html += '      <option value="none"' + (mode === "none" ? ' selected' : '') + '>None (unmanaged)</option>';
      html += '    </select>';
      html += '  </span>';
      html += '</div>';
      html += '<div class="kr-box-models">';
      if (!models.length) {
        html += '<span class="kr-note">nothing kept resident</span>';
      }
      models.forEach(function (mid) {
        html += '<span class="kr-chip">' + mid +
                '<button type="button" data-remove="' + mid + '" data-target="' + tid +
                '" title="Stop keeping this model resident" aria-label="Remove ' + mid + '">&times;</button></span>';
      });
      var choices = available.filter(function (a) { return models.indexOf(a.model_id) < 0; });
      if (choices.length && mode !== "none") {
        html += '<span class="kr-add"><select data-pick="' + tid + '">';
        choices.forEach(function (a) {
          html += '<option value="' + a.model_id + '">' + a.model_id +
                  ' (' + a.status + ', ' + a.npu_usage + '%)</option>';
        });
        html += '</select><button type="button" class="kr-btn" data-add="' + tid + '">Keep</button></span>';
      }
      html += '</div>';
      html += '</div>';
    });
    list.innerHTML = html;
    bindKeepResident(state);
  }

  // The CURRENT state, not the one captured when the handler was bound.
  // The handler is bound once, so a closure over the first state would
  // write a stale list - remove a chip that was just added and it would
  // send back the list from before the add.
  var krState = null;
  var krBound = false;
  function bindKeepResident(state) {
    krState = state;
    if (!krBound) {
      krBound = true;
      var list = $("#kr-list");
      if (!list) return;
      list.addEventListener("click", function (ev) {
        var t = ev.target;
        var add = t.getAttribute && t.getAttribute("data-add");
        var rem = t.getAttribute && t.getAttribute("data-remove");
        if (!add && !rem) return;
        var tid = add || t.getAttribute("data-target");
        var current = (krState && krState.targets) || {};
        var row = current[tid] || {};
        var models = row.models || [];
        var mode = row.mode || "convenience";
        if (add) {
          var sel = list.querySelector('select[data-pick="' + tid + '"]');
          if (!sel || !sel.value) return;
          models = models.concat([sel.value]);
        } else {
          models = models.filter(function (m) { return m !== rem; });
        }
        saveKeepResident(tid, models, mode);
      });
      list.addEventListener("change", function (ev) {
        var t = ev.target;
        var tid = t.getAttribute && t.getAttribute("data-mode-for");
        if (!tid) return;
        var current = (krState && krState.targets) || {};
        var row = current[tid] || {};
        var models = row.models || [];
        var newMode = t.value;
        saveKeepResident(tid, models, newMode);
      });
    }
  }

  function saveKeepResident(tid, models, mode) {
    var current = (krState && krState.targets) || {};
    var row = current[tid] || {};
    var chosenMode = (mode !== undefined && mode !== null) ? mode : (row.mode || "convenience");
    apiWrite("/mesh/config/keep_resident", { target: tid, models: models, mode: chosenMode })
      .then(function (res) {
        if (!res || !res.ok) {
          var d = $("#kr-desc");
          if (d) setText(d, "Error: " + ((res && res.error) || "the change was refused"));
          return;
        }
        var payload = res.data || {};
        var st = payload.state || {};
        showKeepWarnings(payload, tid);
        renderKeepResident(st);
        renderModelBrowser();
        fetchMesh();
      }).catch(function (err) {
        var d = $("#kr-desc");
        if (d) setText(d, "Error: " + describeError(err));
      });
  }

  // The write is warn-and-save: the list IS saved, and the warnings are
  // shown. They are not a footnote - a list that is saved but cannot
  // restore is a setting that only fails later, at 3am.
  function showKeepWarnings(payload, tid) {
    var box = $("#kr-warn");
    if (!box) return;
    var warns = payload.warnings || [];
    if (!warns.length) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    var html = '<span class="kr-warn-head">Saved, with ' +
               (warns.length === 1 ? "one thing to know:" : warns.length + " things to know:") +
               "</span><ul>";
    warns.forEach(function (w) { html += "<li>" + w + "</li>"; });
    html += "</ul>";
    box.innerHTML = html;
    box.hidden = false;
  }

  function loadKeepResident() {
    fetch(API_BASE + "/mesh/config/keep_resident", {
      cache: "no-store",
      headers: authHeaders()
    })
      .then(function (res) { return res.json(); })
      .then(function (data) { renderKeepResident(data); })
      .catch(function (err) {
        var d = $("#kr-desc");
        if (d) setText(d, "Error: " + describeError(err));
      });
  }



  /* --------------------------------------------------- description buttons -- */

  // The prose that explains a control is long, and the gateway is the
  // only place that knows it. So it lives behind a button, and it is the
  // GATEWAY's own wording - the same string the API serves and the
  // doctor prints - rather than a second copy written here that could
  // drift from what the gateway actually does.
  //
  // The button opens the panel's own help dialog, because that is the
  // house's way of showing prose: a real modal, it takes the focus,
  // Escape closes it, and the focus comes back to the button.
  function openRestoreDescription(opener) {
    var st = arState || {};
    showHelpDialog("Restore on startup",
      '<section class="help-sec"><h3>What it does</h3><p>' +
        helpEsc(st.description || "") + "</p></section>" +
      '<section class="help-sec"><h3>Right now</h3><ul>' +
        "<li>Currently " + (st.enabled ? "on" : "off") +
          " (default: " + (st.default ? "on" : "off") + ").</li>" +
        "<li>Targets with a keep-resident model: " +
          helpEsc((st.targets && st.targets.length) ? st.targets.join(", ") : "no target") + ".</li>" +
        "<li>" + helpEsc(st.effect || "") + "</li>" +
      "</ul></section>",
      opener);
  }

  function openResidentDescription(opener) {
    var st = krState || {};
    var targets = st.targets || {};
    var ids = Object.keys(targets);
    var rows = "";
    ids.forEach(function (tid) {
      var models = (targets[tid] || {}).models || [];
      rows += "<li>" + helpEsc(tid) + ": " +
        helpEsc(models.length ? models.join(", ") : "nothing kept resident") + "</li>";
    });
    showHelpDialog("Keep resident",
      '<section class="help-sec"><h3>What it does</h3><p>' +
        helpEsc(st.description || "") + "</p></section>" +
      '<section class="help-sec"><h3>Right now</h3><ul>' +
        (rows || "<li>This mesh has no Tiiny appliance.</li>") +
        "<li>" + helpEsc(st.effect || "") + "</li>" +
      "</ul></section>",
      opener);
  }

  function wireDescriptionButtons() {
    var ar = $("#ar-desc-btn");
    if (ar) ar.addEventListener("click", function () { openRestoreDescription(ar); });
    var kr = $("#kr-desc-btn");
    if (kr) kr.addEventListener("click", function () { openResidentDescription(kr); });
  }

  // The restore and the keep-resident lists are about APPLIANCES. A mesh
  // with no Tiiny has nothing to keep resident and nothing to restore,
  // so the controls are not offered at all: a switch that cannot do
  // anything is a switch nobody can decide about.
  function hasTiinyTarget(targets) {
    return (targets || []).some(function (t) {
      // The SAME test the gateway applies when it builds the
      // keep-resident state, so the panel and the gateway agree about
      // which targets can hold a resident model.
      return t && t.kind === "tiiny";
    });
  }

  function renderTiinyRouting(show) {
    var controls = $("#tr-controls");
    var empty = $("#tr-empty");
    if (controls) controls.hidden = !show;
    if (empty) empty.hidden = show;
  }

  /* ------------------------------------------------------------------ tabs -- */

  // The dashboard answers three questions - where work goes, what it
  // costs, what the hardware is doing - and answering all three at once
  // buried two of them under the fold. One tab per question.
  //
  // The tab is in the address bar, so a view can be linked to and
  // survives a reload, and it is remembered for the next visit.
  /* ----------------------------------------------------------- models -- */

  // The PROVIDER view: what a target actually offers, with the routing
  // allow-list taken out of the way. The routing view answers "what
  // will the mesh use"; this one answers "what could I use" - the
  // question you have when you are standing in front of a box wondering
  // what to load on it. For a cloud target the two are very different:
  // OpenRouter serves 439 models and the allow-list names one.
  var modelBrowser = { target: null, data: null, q: "", type: "", status: "" };

  function loadModels(targetId) {
    modelBrowser.target = targetId;
    modelBrowser.data = null;
    modelBrowser.type = "";
    modelBrowser.status = "";
    if (!krState) loadKeepResident();
    renderModelBrowser();
    fetch(API_BASE + "/mesh/models?target=" + encodeURIComponent(targetId), {
      cache: "no-store",
      headers: authHeaders()
    })
      .then(function (res) {
        if (!res.ok) throw new Error("the gateway answered HTTP " + res.status);
        return res.json();
      })
      .then(function (data) {
        modelBrowser.data = data;
        renderModelBrowser();
      })
      .catch(function (err) {
        modelBrowser.data = { error: err.message };
        renderModelBrowser();
      });
  }

  function wireModelBrowser() {
    var q = $("#mb-q");
    if (q && !q.getAttribute("data-wired")) {
      q.setAttribute("data-wired", "1");
      q.addEventListener("input", function () {
        modelBrowser.q = q.value || "";
        renderModelBrowser();
      });
    }
    var main = $(".mb-main");
    if (main && !main.getAttribute("data-kr-wired")) {
      main.setAttribute("data-kr-wired", "1");
      main.addEventListener("change", function (ev) {
        var t = ev.target;
        if (!t || !t.classList.contains("mb-kr-select")) return;
        var tid = t.getAttribute("data-mb-kr-target");
        var newMode = t.value;
        var current = (krState && krState.targets && krState.targets[tid]) || {};
        var curModels = current.models || [];
        saveKeepResident(tid, curModels, newMode);
      });
      main.addEventListener("click", function (ev) {
        var btn = ev.target;
        if (!btn || !btn.getAttribute) return;
        var toggleMid = btn.getAttribute("data-mb-toggle-kr");
        if (!toggleMid) return;
        var tid = modelBrowser.target;
        if (!tid) return;
        var current = (krState && krState.targets && krState.targets[tid]) || {};
        var curModels = (current.models || []).slice();
        var curMode = current.mode || "convenience";
        var idx = curModels.indexOf(toggleMid);
        if (idx >= 0) {
          curModels.splice(idx, 1);
        } else {
          curModels = [toggleMid];
        }
        saveKeepResident(tid, curModels, curMode);
      });
    }
  }

  function renderModelBrowser() {
    wireModelBrowser();
    var side = $("#mb-targets");
    var head = $("#mb-head");
    var list = $("#mb-list");
    var typesBox = $("#mb-types");
    if (!side || !head || !list) return;

    // the target list
    side.textContent = "";
    var targets = (state.data && state.data.targets) || [];
    targets.forEach(function (t) {
      if (!t || !t.id) return;
      var b = make("button", "mb-target" + (modelBrowser.target === t.id ? " on" : ""));
      b.type = "button";
      b.setAttribute("role", "listitem");
      b.appendChild(make("span", "mb-tname", t.id));
      var bits = [];
      if (t.provider_count !== undefined && t.provider_count !== null) {
        bits.push(fmtInt(t.provider_count) + " offered");
      }
      if (t.models_served !== undefined && t.models_served !== null) {
        bits.push(fmtInt(t.models_served) + " routable");
      }
      b.appendChild(make("span", "mb-tcount", bits.join(" · ")));
      b.addEventListener("click", function () { loadModels(t.id); });
      side.appendChild(b);
    });

    var data = modelBrowser.data;
    if (!data) {
      setText(head, modelBrowser.target
        ? "loading " + modelBrowser.target + "\u2026"
        : "Pick a target to see the models it offers.");
      list.textContent = "";
      typesBox.textContent = "";
      return;
    }
    if (data.error) {
      setText(head, modelBrowser.target + ": " + data.error);
      list.textContent = "";
      typesBox.textContent = "";
      return;
    }

    var models = Array.isArray(data.models) ? data.models : [];
    var routing = {};
    (data.routing || []).forEach(function (m) { routing[m] = true; });
    head.textContent = "";
    var headTitle = make("div", "mb-head-title", data.target + " \u2014 " + fmtInt(models.length) + " models" +
      (data.source === "provider" ? " \u00b7 the provider's own list" : ""));
    head.appendChild(headTitle);

    var krTarget = (krState && krState.targets && krState.targets[data.target]);
    if (krTarget) {
      var krMode = krTarget.mode || "convenience";
      var krModels = krTarget.models || [];
      var krBar = make("div", "mb-kr-policy-bar");
      var selHtml = '<select class="mb-kr-select" data-mb-kr-target="' + data.target + '">' +
        '  <option value="convenience"' + (krMode === "convenience" ? ' selected' : '') + '>Convenience (evictable on demand)</option>' +
        '  <option value="strict"' + (krMode === "strict" ? ' selected' : '') + '>Strict (never evict without user consent)</option>' +
        '  <option value="none"' + (krMode === "none" ? ' selected' : '') + '>None (unmanaged)</option>' +
        '</select>';
      var modelsText = krModels.length
        ? 'Resident: <strong>' + krModels.join(", ") + '</strong>'
        : '<em>no model designated</em>';
      krBar.innerHTML = '<span class="mb-kr-label">Keep-resident policy:</span> ' + selHtml +
        ' <span class="mb-kr-models-info">' + modelsText + '</span>';
      head.appendChild(krBar);
    }

    // the type and status filters
    typesBox.textContent = "";

    // Status filter flags for Tiiny appliances
    var hasTiinyStatus = models.some(function (m) {
      return m.status === "running" || m.status === "downloaded" || m.status === "not_downloaded";
    });
    if (hasTiinyStatus) {
      var stGroup = make("div", "mb-status-filters");
      var stPills = [
        { id: "", label: "all status" },
        { id: "running", label: "Running" },
        { id: "downloaded", label: "On Disk" },
        { id: "not_downloaded", label: "Not Downloaded" }
      ];
      stPills.forEach(function (p) {
        var b = make("button", "mb-type mb-st-btn" + (modelBrowser.status === p.id ? " on" : ""), p.label);
        b.type = "button";
        b.addEventListener("click", function () {
          modelBrowser.status = modelBrowser.status === p.id ? "" : p.id;
          renderModelBrowser();
        });
        stGroup.appendChild(b);
      });
      typesBox.appendChild(stGroup);
    }

    var seen = {};
    models.forEach(function (m) { seen[m.type || "unspecified"] = true; });
    var types = Object.keys(seen).sort();
    if (types.length > 1) {
      var all = make("button", "mb-type" + (modelBrowser.type ? "" : " on"), "all types");
      all.type = "button";
      all.addEventListener("click", function () { modelBrowser.type = ""; renderModelBrowser(); });
      typesBox.appendChild(all);
      types.forEach(function (ty) {
        var b = make("button", "mb-type" + (modelBrowser.type === ty ? " on" : ""), ty);
        b.type = "button";
        b.addEventListener("click", function () {
          modelBrowser.type = modelBrowser.type === ty ? "" : ty;
          renderModelBrowser();
        });
        typesBox.appendChild(b);
      });
    }

    // the rows
    list.textContent = "";
    var q = (modelBrowser.q || "").toLowerCase();
    var shown = 0;
    models.forEach(function (m) {
      var id = m.model_id || "";
      if (modelBrowser.type && (m.type || "unspecified") !== modelBrowser.type) return;
      var st = (m.status || "").toLowerCase();
      if (modelBrowser.status) {
        if (modelBrowser.status === "running" && st !== "running") return;
        if (modelBrowser.status === "downloaded" && st !== "downloaded") return;
        if (modelBrowser.status === "not_downloaded" && st !== "not_downloaded") return;
      }
      if (q && id.toLowerCase().indexOf(q) === -1) return;
      shown++;
      var row = make("div", "mb-row");
      var top = make("div", "mb-row-top");
      top.appendChild(make("span", "mb-id", id));
      // "in routing" means the operator allowed this model for this
      // target, which only means something when there IS an allow-list.
      // On a local box every model is in it, so the badge would be
      // noise - there the useful signal is whether the mesh can serve
      // chat with it.
      if (data.source === "provider" && routing[id]) {
        top.appendChild(make("span", "mb-badge in", "in routing"));
      } else if (m.routable) {
        top.appendChild(make("span", "mb-badge in", "chat"));
      }
      var cat = m.category || "";
      if (cat) {
        var catLabel = MANIFEST_CLASS_LABEL[cat] || cat;
        top.appendChild(make("span", "mb-badge cat", catLabel));
      }
      var ty = m.type || "";
      if (ty) top.appendChild(make("span", "mb-badge ty", ty));
      if (m.status) {
        var stLabel = m.status;
        var stClass = m.status;
        if (m.status === "running") {
          stLabel = "Running";
          stClass = "running";
        } else if (m.status === "downloaded") {
          stLabel = "On Disk";
          stClass = "ondisk";
        } else if (m.status === "not_downloaded") {
          stLabel = "Not Downloaded";
          stClass = "notdownloaded";
        }
        top.appendChild(make("span", "mb-badge st " + stClass, stLabel));
      }
      if (m.status === "running") {
        var stopBtn = make("button", "btn-stop mb-stop-btn", "Stop");
        stopBtn.type = "button";
        stopBtn.title = "Stop " + id + " on " + data.target;
        stopBtn.addEventListener("click", function (e) {
          e.stopPropagation();
          stopModelWithConsent(data.target, id);
        });
        top.appendChild(stopBtn);
      }
      if (krTarget) {
        var isKeep = (krTarget.models || []).indexOf(id) >= 0;
        var curMode = krTarget.mode || "convenience";
        if (isKeep) {
          top.appendChild(make("span", "mb-badge kr " + curMode, "★ Keep Resident (" + curMode + ")"));
          var remBtn = make("button", "mb-kr-btn active", "Remove resident");
          remBtn.type = "button";
          remBtn.setAttribute("data-mb-toggle-kr", id);
          remBtn.title = "Remove " + id + " from keep-resident";
          top.appendChild(remBtn);
        } else if (krTarget.mode !== "none") {
          var addBtn = make("button", "mb-kr-btn", "Set resident");
          addBtn.type = "button";
          addBtn.setAttribute("data-mb-toggle-kr", id);
          addBtn.title = "Set " + id + " as keep-resident on " + data.target;
          top.appendChild(addBtn);
        }
      }
      row.appendChild(top);
      var meta = [];
      if (m.params) meta.push(m.params);
      if (m.context_window) meta.push(fmtInt(m.context_window) + " ctx");
      if (m.npu_usage) meta.push(m.npu_usage + "% NPU");
      if (m.load_time) meta.push(m.load_time + "s load");
      if (m.price) meta.push(m.price);
      var caps = m.capabilities || [];
      if (caps.length) meta.push(caps.join(", "));
      if (meta.length) row.appendChild(make("div", "mb-meta", meta.join(" \u00b7 ")));
      if (m.description) {
        var d = make("div", "mb-desc", m.description);
        d.title = m.description;
        row.appendChild(d);
      }
      list.appendChild(row);
    });
    if (!shown) {
      list.appendChild(make("div", "empty", models.length
        ? "No model matches that filter."
        : "This target reports no models."));
    }
  }

  var TAB_KEY = "uncommon-agency.tab";
  var TABS = [
    { id: "overview", label: "Overview" },
    { id: "routing", label: "Routing" },
    { id: "models", label: "Models" },
    { id: "credits", label: "Credits" },
    { id: "tiiny", label: "Tiiny" },
    { id: "week", label: "Week" },
    { id: "vaults", label: "Vaults" },
    { id: "agents", label: "Agents" },
    { id: "settings", label: "Settings" }
  ];

  // A tab that needs data from the gateway registers a loader here. The
  // loader is called the first time the tab is opened, so the dashboard
  // does not ask the gateway for every tab's data on every refresh.
  var vaultTab = null;

  function tabIds() {
    return TABS.map(function (t) { return t.id; });
  }

  function currentTab() {
    var sel = document.querySelector('.tab[aria-selected="true"]');
    return sel ? sel.id.replace(/^tab-/, "") : "overview";
  }

  function selectTab(id, focus) {
    if (tabIds().indexOf(id) === -1) id = "overview";
    TABS.forEach(function (t) {
      var btn = $("#tab-" + t.id);
      var panel = $("#panel-" + t.id);
      if (!btn || !panel) return;
      var on = t.id === id;
      btn.setAttribute("aria-selected", on ? "true" : "false");
      btn.tabIndex = on ? 0 : -1;
      panel.hidden = !on;
    });
    try { localStorage.setItem(TAB_KEY, id); } catch (e) { /* private mode */ }
    // replaceState, not push: the back button should leave the page,
    // not walk back through the tabs.
    if (location.hash.replace(/^#/, "") !== id) {
      try { history.replaceState(null, "", "#" + id); } catch (e) { location.hash = id; }
    }
    if (focus) {
      var btn = $("#tab-" + id);
      if (btn) btn.focus();
    }
    if (id === "models") renderModelBrowser();
    if (id === "vaults" && vaultTab) vaultTab.show();
    if (id === "settings") loadSettings();
    return id;
  }

  function buildTabs() {
    var bar = $(".tabbar");
    if (!bar) return;

    TABS.forEach(function (t) {
      var btn = $("#tab-" + t.id);
      if (!btn) return;
      btn.addEventListener("click", function () { selectTab(t.id); });
      btn.addEventListener("keydown", function (ev) {
        var ids = tabIds();
        var here = ids.indexOf(currentTab());
        var next = null;
        if (ev.key === "ArrowRight" || ev.key === "ArrowDown") next = (here + 1) % ids.length;
        else if (ev.key === "ArrowLeft" || ev.key === "ArrowUp") next = (here - 1 + ids.length) % ids.length;
        else if (ev.key === "Home") next = 0;
        else if (ev.key === "End") next = ids.length - 1;
        if (next === null) return;
        ev.preventDefault();
        selectTab(ids[next], true);
      });
    });

    // A link wins over the remembered tab, and the remembered tab wins
    // over the default.
    var wanted = location.hash.replace(/^#/, "");
    if (tabIds().indexOf(wanted) === -1) {
      try { wanted = localStorage.getItem(TAB_KEY) || ""; } catch (e) { wanted = ""; }
    }
    selectTab(tabIds().indexOf(wanted) !== -1 ? wanted : "overview");

    window.addEventListener("hashchange", function () {
      var id = location.hash.replace(/^#/, "");
      if (tabIds().indexOf(id) !== -1 && id !== currentTab()) selectTab(id);
    });
  }


  // How long is left, in words a person would use. formatRemainingTime
  // says "resets in" because that is what a quota does; a reservation
  // expires.
  function formatDuration(sec) {
    if (sec === null || sec === undefined || sec <= 0) return "now";
    var h = Math.floor(sec / 3600);
    var m = Math.floor((sec % 3600) / 60);
    if (h > 0) return h + "h " + m + "m";
    if (m > 0) return m + "m";
    return Math.floor(sec) + "s";
  }

  /* ---------------------------------------------------------- reservations -- */

  // Who the operator is acting as. The mesh records this name against a
  // reservation, so it decides two things: whether the mesh will accept
  // a release, and whether the Release button is offered at all. It is
  // an identity, not a credential - the mesh key is the credential.
  var RESV_AGENT_KEY = "tm-resv-agent";

  function resvAgent() {
    try { return (localStorage.getItem(RESV_AGENT_KEY) || "").trim(); }
    catch (e) { return ""; }
  }

  function setResvAgent(name) {
    try { localStorage.setItem(RESV_AGENT_KEY, (name || "").trim()); }
    catch (e) { /* private mode - the name simply will not persist */ }
  }

  // The cards are built once and then updated in place. The dashboard
  // polls every 15 seconds, and rebuilding the DOM each time would wipe
  // whatever the operator was halfway through typing.
  var resvCards = new Map();

  var RESV_DURATIONS = [
    ["10", "10 minutes"],
    ["30", "30 minutes"],
    ["60", "1 hour"],
    ["240", "4 hours"],
    ["1440", "24 hours"]
  ];

  function buildResvCard(device) {
    var card = make("div", "resv-card");

    var head = make("div", "card-head");
    var dot = make("span", "dot up");
    head.appendChild(dot);
    head.appendChild(make("h3", null, device));
    card.appendChild(head);

    var state = make("div", "resv-state free", "free");
    card.appendChild(state);

    var table = make("div", "resv-rows");
    card.appendChild(table);

    // How long, and for what. The duration is the part that matters -
    // a hold with no end is not a hold, it is a lock.
    var form = make("div", "resv-form");
    var sel = make("select", "resv-sel");
    RESV_DURATIONS.forEach(function (pair) {
      var opt = make("option", null, pair[1]);
      opt.value = pair[0];
      sel.appendChild(opt);
    });
    sel.value = "30";
    sel.setAttribute("aria-label", "How long to hold the box");
    form.appendChild(sel);

    var input = make("input", "resv-input");
    input.type = "text";
    input.placeholder = "what is it for";
    input.setAttribute("aria-label", "What this reservation is for");
    form.appendChild(input);

    var btn = make("button", "btn btn-primary", "Reserve");
    btn.type = "button";
    form.appendChild(btn);
    card.appendChild(form);

    // The command line is still how this gets scripted, so it stays
    // visible underneath the button - and it says what the button is
    // about to do, not a fixed example.
    var note = make("div", "resv-note");
    var noteCode = make("code", null, "");
    note.appendChild(noteCode);
    card.appendChild(note);

    var relRow = make("div", "resv-form");
    var relBtn = make("button", "btn", "Release");
    relBtn.type = "button";
    relRow.appendChild(relBtn);
    card.appendChild(relRow);

    var status = make("div", "resv-status");
    card.appendChild(status);

    var c = {
      root: card, dot: dot, state: state, rows: table, form: form,
      note: note, noteCode: noteCode, relRow: relRow, relBtn: relBtn,
      btn: btn, sel: sel, input: input, status: status, device: device,
      statusExpect: ""
    };

    // The dropdown must always have a real selection: a blank one would
    // silently fall back to half an hour while showing nothing.
    sel.addEventListener("change", function () { syncResvChoice(c); });
    syncResvChoice(c);

    btn.addEventListener("click", function () { reserveFromCard(c); });
    relBtn.addEventListener("click", function () { releaseFromCard(c); });
    return c;
  }

  // The duration and the command line are the same choice, said two
  // ways. Keeping them in step means the hint under the button is
  // always the command that button would run.
  function syncResvChoice(card) {
    if (!card) return;
    var minutes = parseInt(card.sel.value, 10);
    if (!minutes || !RESV_DURATIONS.some(function (p) { return p[0] === String(minutes); })) {
      minutes = 30;
      card.sel.value = "30";
    }
    setText(card.noteCode, "tiiny-reserve --device " + card.device + " --minutes " + minutes);
    return minutes;
  }

  // A message can be about the world ("somebody else holds this box"),
  // and then it goes stale the moment the world changes. The kind of
  // thing it was about is remembered so the card can drop the message
  // when the cause is gone, instead of leaving a complaint on screen
  // about a hold that no longer exists.
  function setResvStatus(card, text, kind, expect) {
    if (!card) return;
    setText(card.status, text || "");
    card.status.className = "resv-status" + (kind ? " " + kind : "");
    card.statusExpect = expect || "";
  }

  // Clear a message whose cause is no longer there.
  function expireResvStatus(card, row) {
    if (!card || !card.statusExpect) return;
    var held = !!(row && row.reserved_by);
    if (card.statusExpect === "held" && !held) {
      setText(card.status, "");
      card.status.className = "resv-status";
      card.statusExpect = "";
    }
  }

  // Who holds which Tiiny. A reservation is a claim on a box and live
  // occupancy says whether it is actually working; the card shows both,
  // because "reserved" and "busy" are different questions. The card is
  // also where a reservation is made: the mesh is the authority on who
  // holds what, and the operator is already looking at it.
  function renderReservations(resvData) {
    var grid = $("#resv-grid");
    if (!grid) return;
    var rows = (resvData && resvData.targets) || [];
    var empty = $("#resv-empty");
    if (empty) empty.hidden = rows.length > 0;

    var me = resvAgent();
    var seen = new Set();

    rows.forEach(function (r) {
      var device = r.device;
      seen.add(device);
      var card = resvCards.get(device);
      if (!card) {
        card = buildResvCard(device);
        resvCards.set(device, card);
        grid.appendChild(card.root);
      }

      var state = r.state || "free";
      card.dot.className = "dot " + (state === "free" ? "up" : (state === "busy" ? "busy" : "reserved"));
      card.state.className = "resv-state " + state;
      setText(card.state, state === "free" ? "free" : (state === "busy" ? "busy" : "reserved"));

      // Who, for what, and until when. These change every poll, so they
      // are rebuilt each time - unlike the form below, which the
      // operator may be typing into.
      card.rows.innerHTML = "";
      function row(k, v) {
        var line = make("div", "resv-row");
        line.appendChild(make("div", "resv-k", k));
        line.appendChild(make("div", "resv-v", v));
        card.rows.appendChild(line);
      }
      // This card answers one question - who has this box - so it does
      // not repeat the load and request counts that the activity card
      // directly above it already shows.
      if (r.reserved_by) {
        row("reserved by", r.reserved_by);
        if (r.purpose) row("for", r.purpose);
        if (r.reserved_for) row("expires in", formatDuration(r.reserved_for));
      } else if (r.busy) {
        row("claim it", "not reserved - the box is in use");
      }
      card.rows.hidden = !card.rows.childNodes.length;

      var held = r.reserved_by || "";
      var mine = !!(me && held === me);
      expireResvStatus(card, r);

      // The form is offered whenever nobody holds the box. A busy box can
      // still be reserved - the mesh refuses only what somebody else has
      // already claimed, not what happens to be running.
      card.form.hidden = !!held;
      card.note.hidden = !!held;
      card.relRow.hidden = !mine;
      if (mine) card.relBtn.dataset.rid = r.reservation_id || "";
    });

    // A box that has gone away takes its card with it.
    resvCards.forEach(function (card, device) {
      if (!seen.has(device)) {
        card.root.remove();
        resvCards.delete(device);
      }
    });
  }

  // Take a box. The mesh decides: it refuses if somebody else already
  // holds it, and it refuses if the box is not a Tiiny at all.
  function reserveFromCard(card) {
    var agent = resvAgent();
    if (!agent) {
      setResvStatus(card, "Say who you are acting as, then reserve.", "err");
      var who = $("#resv-agent");
      if (who) who.focus();
      return;
    }
    var minutes = parseInt(card.sel.value, 10) || 30;
    var purpose = (card.input.value || "").trim();
    card.btn.disabled = true;
    setResvStatus(card, "Reserving\u2026", "");
    apiWrite("/mesh/reservations", {
      devices: [card.device],
      agent: agent,
      ttl: minutes * 60,
      purpose: purpose
    }).then(function (res) {
      card.btn.disabled = false;
      if (!res.ok) {
        // A 409 means somebody else holds the box. Saying so lets the
        // card drop the complaint once that hold is gone.
        setResvStatus(card, res.error || "the mesh refused the reservation", "err",
                      res.status === 409 ? "held" : "");
        return;
      }
      setResvStatus(card, "Reserved " + card.device + " for " + minutes + " minutes.", "ok");
      refreshReservations();
    });
  }

  // Give a box back. Only the holder may release it - the mesh says so,
  // and the button is only offered to the holder in the first place.
  function releaseFromCard(card) {
    var rid = card.relBtn.dataset.rid;
    if (!rid) {
      setResvStatus(card, "This hold has no reservation id, so it cannot be released here.", "err");
      return;
    }
    card.relBtn.disabled = true;
    setResvStatus(card, "Releasing\u2026", "");
    apiDelete("/mesh/reservations/" + encodeURIComponent(rid)).then(function (res) {
      card.relBtn.disabled = false;
      if (!res.ok) {
        setResvStatus(card, res.error || "the mesh refused the release", "err", "");
        return;
      }
      setResvStatus(card, "Released.", "ok");
      refreshReservations();
    });
  }

  // After a write the card should show the new truth at once, not on the
  // next poll. This asks the mesh for the current availability and
  // redraws only the reservations, which is a small and fast call.
  function refreshReservations() {
    var opts = { cache: "no-store", headers: authHeaders() };
    return fetch(API_BASE + "/mesh/availability", opts)
      .then(function (res) { return res.json(); })
      .then(function (data) {
        renderReservations(data);
        renderWeek(data);
      })
      .catch(function () { /* the next poll will catch up */ });
  }

  // The name the operator acts under. It is set once and kept, because
  // changing it should not silently change who owns an existing hold.
  function initResvAgentField() {
    var field = $("#resv-agent");
    if (!field) return;
    field.value = resvAgent();
    field.addEventListener("change", function () {
      setResvAgent(field.value);
      // Whether a Release button is offered depends on who owns the
      // hold, so the cards have to be redrawn when the name changes.
      if (state.data) renderReservations(state.data.reservations);
    });
  }


  /* ------------------------------------------------------------ history -- */
  // A month of what the mesh was asked to do.
  //
  // The week grid above shows the SCHEDULE: what is claimed now, and what
  // is coming. This shows what HAPPENED - the tokens, who spent them, and
  // which boxes were claimed and for how long. A schedule answers "who is
  // holding a box"; a history answers "who spent what, and when", and
  // only the second one can be right about a month that has gone by.
  function histNum(n) {
    return String(Math.round(Number(n) || 0)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function histStat(label, value, cls) {
    var box = make("div", "hist-stat" + (cls ? " " + cls : ""));
    box.appendChild(make("span", "hs-label", label));
    box.appendChild(make("span", "hs-value", value));
    return box;
  }

  function histLine(label, value, cls) {
    var row = make("div", "hist-line" + (cls ? " " + cls : ""));
    row.appendChild(make("span", "hl-name", label));
    row.appendChild(make("span", "hl-val", value));
    return row;
  }

  function renderHistory(data) {
    var totals = $("#history-totals");
    if (!totals) return;
    var days = $("#history-days");
    var agents = $("#history-agents");
    var sources = $("#history-sources");
    var windows = $("#history-windows");
    var empty = $("#history-empty");
    totals.textContent = "";
    days.textContent = "";
    agents.textContent = "";
    sources.textContent = "";
    windows.textContent = "";
    if (!data || !data.entries) {
      if (empty) empty.hidden = false;
      return;
    }
    if (empty) empty.hidden = true;

    var t = data.totals || {};
    var unattributed = 0;
    (data.by_agent || []).forEach(function (row) {
      if (!row.attributed) unattributed += row.total || 0;
    });
    totals.appendChild(histStat("requests", histNum(t.requests || 0)));
    totals.appendChild(histStat("tokens", histNum(t.total || 0)));
    totals.appendChild(histStat("counted", histNum(t.counted || 0)));
    if (unattributed) {
      totals.appendChild(histStat("unattributed", histNum(unattributed), "warn"));
    }

    // a day is a bar; the month is a row of them
    var byDay = data.by_day || [];
    var peak = 0;
    byDay.forEach(function (d) { if ((d.total || 0) > peak) peak = d.total || 0; });
    byDay.forEach(function (d) {
      var bar = make("div", "hist-day");
      var frac = peak ? (d.total || 0) / peak : 0;
      bar.style.height = Math.max(2, Math.round(frac * 60)) + "px";
      bar.title = d.date + ": " + histNum(d.total || 0) + " tokens";
      days.appendChild(bar);
    });
    if (!byDay.length) {
      days.appendChild(make("div", "hist-none", "No days recorded yet."));
    }

    (data.by_agent || []).forEach(function (row) {
      agents.appendChild(histLine(row.name, histNum(row.total || 0),
                                 row.attributed ? "" : "warn"));
    });
    if (!(data.by_agent || []).length) {
      agents.appendChild(make("div", "hist-none", "Nothing recorded yet."));
    }

    (data.by_source || []).forEach(function (row) {
      sources.appendChild(histLine(row.name, histNum(row.total || 0)));
    });
    if (!(data.by_source || []).length) {
      sources.appendChild(make("div", "hist-none", "Nothing recorded yet."));
    }

    var held = (data.reservations || []).slice().reverse();
    held.forEach(function (w) {
      var who = w.agent || "unattributed";
      var what = (w.devices || []).join(", ") || "a box";
      var mins = Math.max(0, Math.round((w.end - w.start) / 60));
      var when = new Date(w.start * 1000);
      var label = when.toLocaleDateString(undefined, { month: "short", day: "numeric" }) +
                  " " + when.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
      windows.appendChild(histLine(who + " \u00b7 " + what, label + " \u00b7 " + mins + "m",
                                   w.open ? "open" : ""));
    });
    if (!held.length) {
      windows.appendChild(make("div", "hist-none", "No box has been claimed yet."));
    }
  }

  function fetchHistory(payload) {
    // The ledger arrives with the panel's own read. The summary is
    // cached on the gateway for ten seconds, so this is one cheap
    // addition to a poll the panel was making anyway.
    if (payload && payload.ledger) renderHistory(payload.ledger);
  }

  /* --------------------------------------------------------------- week -- */
  // A reservation is a claim on a box for a WINDOW of time, so the honest
  // way to show one is as time on a calendar. Two kinds of block:
  //   active    - the window covers right now, the box is held
  //   scheduled - the window is in the future, which is the cron case
  // The browser's own timezone is used, because the operator reads the
  // calendar in their own wall clock, not in UTC.

  var WEEK_HOUR_PX = 32;
  var weekOffset = 0;          // 0 = this week, -1 = last week
  var weekScrolled = false;

  function weekStart(offset) {
    var now = new Date();
    var d = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    // Monday-first: the week starts on the day most people call the
    // first working day.
    d.setDate(d.getDate() - ((d.getDay() + 6) % 7) + offset * 7);
    return d;
  }

  function dayKey(d) {
    return d.getFullYear() + "-" + (d.getMonth() + 1) + "-" + d.getDate();
  }

  function fmtClock(d) {
    var h = d.getHours();
    var m = d.getMinutes();
    return (h < 10 ? "0" : "") + h + ":" + (m < 10 ? "0" : "") + m;
  }

  function fmtDay(d) {
    var months = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
    return d.getDate() + " " + months[d.getMonth()];
  }

  function resvDevices(r) {
    var list = [];
    if (r.devices) list = list.concat(r.devices);
    if (r.device) list = list.concat(Array.isArray(r.device) ? r.device : [r.device]);
    var seen = {};
    return list.filter(function (x) {
      if (!x || seen[x]) return false;
      seen[x] = true;
      return true;
    });
  }

  // A device id like "tiiny-a" becomes a stable class suffix so each
  // box keeps its own colour on the calendar.
  function deviceSlot(device) {
    var tail = String(device || "").split("-").pop();
    return "slot-" + String(tail || "x").replace(/[^a-z0-9]/gi, "");
  }

  function renderWeek(resvData) {
    var grid = $("#week-grid");
    if (!grid) return;
    var resvs = (resvData && resvData.reservations) || [];
    var start = weekStart(weekOffset);
    var days = [];
    for (var i = 0; i < 7; i++) {
      var d = new Date(start.getTime());
      d.setDate(d.getDate() + i);
      days.push(d);
    }

    var title = $("#week-title");
    if (title) {
      var last = new Date(days[6].getTime());
      title.textContent = fmtDay(days[0]) + " - " + fmtDay(last) + " " + last.getFullYear();
    }

    grid.innerHTML = "";

    // Header row: the corner cell plus one cell per day.
    grid.appendChild(make("div", "wk-corner"));
    days.forEach(function (d) {
      var isToday = dayKey(d) === dayKey(new Date());
      var cell = make("div", "wk-dayhead" + (isToday ? " today" : ""));
      cell.appendChild(make("span", "wk-dow", ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"][(d.getDay() + 6) % 7]));
      cell.appendChild(make("span", "wk-dnum", String(d.getDate())));
      grid.appendChild(cell);
    });

    // Body: a time gutter and one positioned column per day.
    var now = new Date();
    var gutter = make("div", "wk-gutter");
    for (var h = 0; h < 24; h++) {
      gutter.appendChild(make("div", "wk-hour", h === 0 ? "00:00" : (h < 10 ? "0" : "") + h + ":00"));
    }
    // The current time, printed in the gutter beside the now line.
    var nowTag = make("div", "wk-nowtag", fmtClock(now));
    nowTag.style.top = (now.getHours() * WEEK_HOUR_PX + now.getMinutes() * WEEK_HOUR_PX / 60 - 6) + "px";
    gutter.appendChild(nowTag);
    grid.appendChild(gutter);

    var placed = 0;
    days.forEach(function (day) {
      var col = make("div", "wk-col" + (dayKey(day) === dayKey(now) ? " today" : ""));
      col.setAttribute("data-day", dayKey(day));

      resvs.forEach(function (r) {
        var devices = resvDevices(r);
        if (!devices.length) return;
        var startAt = new Date((r.starts_at !== undefined && r.starts_at !== null ? r.starts_at : r.created) * 1000);
        var endAt = new Date(r.expires * 1000);
        if (isNaN(startAt.getTime()) || isNaN(endAt.getTime())) return;
        // Which day column does this belong to? A window that runs
        // past midnight belongs to the day it starts on, and is drawn
        // clipped to that column.
        if (dayKey(startAt) !== dayKey(day)) return;
        var from = startAt.getHours() + startAt.getMinutes() / 60;
        var to = endAt.getHours() + endAt.getMinutes() / 60;
        if (endAt.getTime() <= day.getTime()) return;
        if (to <= from) to = from + 0.5;
        var state = r.state || (r.expires * 1000 <= now.getTime() ? "expired" : "active");

        var block = make("div", "wk-block " + deviceSlot(devices[0]) + " " + state +
          (devices.length > 1 ? " multi" : ""));
        block.style.top = (from * WEEK_HOUR_PX) + "px";
        var blockH = Math.max(30, (to - from) * WEEK_HOUR_PX - 2);
        block.style.height = blockH + "px";
        block.title = devices.join(", ") + " - " + (r.owner || "unowned") +
          (r.purpose ? " - " + r.purpose : "") +
          "\n" + fmtClock(startAt) + " to " + fmtClock(endAt) +
          (state === "scheduled" ? " (scheduled)" : "");
        // One row, one line, truncated with an ellipsis. A day column is
        // about fifty pixels wide; wrapping the owner name across three
        // lines is what clipped it into unreadable fragments.
        var head = make("div", "wk-bhead");
        var row = make("div", "wk-brow");
        // The block is already coloured for its device and the legend
        // names the colour, so a chip on every block is a label nobody
        // reads - except when a booking covers more than one box, where
        // the colour can only tell you about the first.
        if (devices.length > 1) {
          var devShort = devices.map(function (d) { return d.replace(/^tiiny-/, ""); }).join("+");
          row.appendChild(make("span", "wk-bdev", devShort));
        }
        row.appendChild(make("span", "wk-bowner", r.owner || "unowned"));
        head.appendChild(row);
        // The time range only appears when the block is tall enough to
        // hold a second line without clipping the first.
        if (blockH >= 42) {
          head.appendChild(make("span", "wk-btime", fmtClock(startAt) + " - " + fmtClock(endAt)));
        }
        block.appendChild(head);
        col.appendChild(block);
        placed++;
      });

      // The "now" line, so the operator can see where in the week they
      // are. It is tagged with the time in the gutter and labelled, so
      // it cannot be mistaken for the top edge of a reservation.
      if (dayKey(day) === dayKey(now)) {
        var line = make("div", "wk-now");
        var mins = now.getHours() + now.getMinutes() / 60;
        line.style.top = (mins * WEEK_HOUR_PX) + "px";
        col.appendChild(line);
        var lbl = make("div", "wk-nowlabel", "now");
        lbl.style.top = (mins * WEEK_HOUR_PX - 14) + "px";
        col.appendChild(lbl);
      }
      grid.appendChild(col);
    });

    var empty = $("#week-empty");
    if (empty) empty.hidden = placed > 0;

    // Legend: which colour is which box, built from the boxes that
    // actually have something on the calendar.
    var legend = $("#week-legend");
    if (legend) {
      legend.innerHTML = "";
      var seen = {};
      resvs.forEach(function (r) {
        resvDevices(r).forEach(function (d) {
          if (!seen[d]) {
            seen[d] = true;
            var item = make("span", "wk-lg");
            item.appendChild(make("span", "wk-lgdot " + deviceSlot(d)));
            item.appendChild(make("span", "", d));
            legend.appendChild(item);
          }
        });
      });
      if (!resvs.length) legend.appendChild(make("span", "wk-lg", "no reservations"));
    }

    // Scroll to the working day once, not on every poll.
    if (!weekScrolled) {
      weekScrolled = true;
      var scroller = $("#week-scroll");
      if (scroller) {
        var nowHour = new Date().getHours() * WEEK_HOUR_PX;
        scroller.scrollTop = Math.max(0, nowHour - 120);
      }
    }
  }

  function buildWeekNav() {
    var prev = $("#week-prev");
    var next = $("#week-next");
    var today = $("#week-today");
    if (prev) prev.addEventListener("click", function () { weekOffset -= 1; renderWeek(lastReservations); });
    if (next) next.addEventListener("click", function () { weekOffset += 1; renderWeek(lastReservations); });
    if (today) today.addEventListener("click", function () { weekOffset = 0; renderWeek(lastReservations); });
  }

  // The last snapshot's reservations, so the week arrows can re-render
  // without waiting for the next poll.
  var lastReservations = { reservations: [] };

  /* ------------------------------------------------------- status strip -- */

  // Three facts that matter on every tab, including the one where you
  // are about to spend money.
  function renderStatusStrip(data) {
    var totals = (data && data.totals) || {};

    var up = $("#ss-up");
    if (up) {
      var b = up.querySelector("b");
      if (b) b.textContent = (totals.up !== undefined ? totals.up : "—") +
        (totals.targets !== undefined ? " / " + totals.targets : "");
      var dot = up.querySelector(".dot");
      if (dot) {
        var allUp = totals.targets !== undefined && totals.up === totals.targets;
        dot.className = "dot " + (allUp ? "up" : (totals.up ? "busy" : "down"));
      }
    }

    var credits = $("#ss-credits");
    if (credits) {
      var c = data && data.openrouter_credits;
      var b2 = credits.querySelector("b");
      if (b2) {
        if (c && c.ok && c.scope === "account" && c.balance !== null && c.balance !== undefined) {
          b2.textContent = "$" + Number(c.balance).toFixed(2);
        } else if (c && c.ok && c.balance !== null && c.balance !== undefined) {
          b2.textContent = "$" + Number(c.balance).toFixed(2) + " (key)";
        } else {
          b2.textContent = "—";
        }
      }
    }

    var tiiny = $("#ss-tiiny");
    if (tiiny) {
      var resv = (data && data.reservations) || {};
      var rows = resv.targets || [];
      var free = rows.filter(function (r) { return r.state === "free"; }).length;
      var b3 = tiiny.querySelector("b");
      if (b3) b3.textContent = rows.length ? free + " / " + rows.length : "—";
    }
  }

  function renderAll(data) {
    if (data && data.version) {
      setText($("#app-version"), "v" + data.version);
    }
    var theme = data.theme || {};
    applyAccent(theme);
    applyBackground(theme);

    var policy = data.policy || {};
    var capabilities = data.capabilities || {};
    var targets = data.targets || [];

    kindByTarget = {};
    targets.forEach(function (t) {
      if (t && t.id) kindByTarget[t.id] = kindFamily(t.kind);
    });
    indexTargets(targets);
    indexModels(capabilities);

    renderTotals(data.totals, targets, policy);
    renderPolicy(policy, capabilities);
    renderFallbackToggle(data.cloud_fallback);
    renderAutoRestoreToggle(data && data.auto_restore);
    // These controls are about appliances, so a mesh with no Tiiny does
    // not get them - and it does not pay for the read either, because
    // that read asks every appliance for its catalogue on every poll.
    // The gateway decides the same thing when it builds the state.
    var hasTiiny = hasTiinyTarget(targets);
    if (hasTiiny) loadKeepResident();
    renderTiinyRouting(hasTiiny);
    renderTargets(targets, computeRoles(policy));
    renderAMC(data.amc);
    renderMiniMaxQuota(data.minimax_quota);
    lastReservations = data.reservations || { reservations: [] };
   renderReservations(data.reservations);
   renderWeek(data.reservations);
   // The month's accounting arrives with the same read as the rest of
   // the panel. The gateway caches the summary for ten seconds, so
   // this costs nothing the poll was not already paying.
   fetchHistory(data);
   // What the mesh knows about each corpus, in the same read.
   VAULT_MEASURE = data.vault || {};
   activityCards.forEach(function (card) { renderVaultLine(card); });
    // A manual refresh wins over the polled reading until the poll is
    // newer than it. Otherwise the refresh appears to do nothing.
    var polled = data.openrouter_credits;
    if (state.creditsPinned && polled &&
        Date.parse(polled.fetched_at || 0) < Date.parse(state.creditsPinned.fetched_at || 0)) {
      polled = state.creditsPinned;
    } else if (state.creditsPinned && (!polled || Date.parse(polled.fetched_at || 0) >= Date.parse(state.creditsPinned.fetched_at || 0))) {
      state.creditsPinned = null;
    }
    renderCredits(polled);

    renderStatusStrip(data);
    setText($("#snap-time"), fmtTime(data.generated));
    setText($("#snap-age"), state.lastOk ? "snapshot " + fmtTime(data.generated) : "");

    var empty = $("#policy-empty");
    if (empty) empty.hidden = Object.keys(policy).length > 0;
    var tEmpty = $("#target-empty");
    if (tEmpty) tEmpty.hidden = targets.length > 0;
    if (currentTab() === "settings") {
      renderSettings();
    }
  }

  function setConnection(mode, err) {
    var pill = $("#conn");
    if (!pill) return;
    pill.setAttribute("data-state", mode);
    setText($("#conn-text"), mode === "live" ? "live" : mode === "down" ? "unreachable" : "connecting");
    pill.setAttribute(
      "title",
      mode === "live" ? "connected to " + API_BASE : mode === "down" ? describeError(err) : "contacting the gateway"
    );
  }

  function renderError(err) {
    var banner = $("#banner");
    var reason = describeError(err);
    if (banner) {
      banner.hidden = false;
      setText($("#banner-title"), state.data ? "Lost the gateway" : "Cannot reach the Uncommon Agency gateway");
      setText(
        $("#banner-detail"),
        (state.data ? "Showing the last known state. " : "") +
          reason +
          " (" + API_BASE + ")"
      );
    }
    if (!state.data) {
      var grid = $("#target-grid");
      if (grid && !grid.querySelector(".empty.err")) {
        var box = make("div", "empty err");
        box.setAttribute("role", "alert");
        box.appendChild(make("p", "e-title", "Cannot reach the Uncommon Agency gateway"));
        box.appendChild(make("p", "e-detail", reason + " - tried " + API_BASE + "/mesh/ui"));
        var btn = make("button", "btn", "Retry");
        btn.type = "button";
        btn.addEventListener("click", function () {
          fetchMesh();
        });
        box.appendChild(btn);
        grid.appendChild(box);
      }
    }
  }

  function clearError() {
    var banner = $("#banner");
    if (banner) banner.hidden = true;
    var box = $("#target-grid .empty.err");
    if (box) box.remove();
  }

  /* ------------------------------------------------------------- clock -- */

  function tickClock() {
    var now = new Date();
    var timeEl = $("#clock-time");
    if (timeEl) {
      setText(
        timeEl,
        now.toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hour12: false
        })
      );
    }
    var dateEl = $("#clock-date");
    if (dateEl) {
      setText(
        dateEl,
        now.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" })
      );
    }
    var dt = $("#clock");
    if (dt) dt.setAttribute("datetime", now.toISOString());

    var age = $("#updated-age");
    if (age) {
      if (!state.lastOk) {
        setText(age, "never");
      } else {
        var s = Math.round((Date.now() - state.lastOk) / 1000);
        setText(age, s <= 1 ? "just now" : s + "s ago");
      }
    }
  }

  /* -------------------------------------------------------------- boot -- */


  /* ------------------------------------------------------- section help -- */

  // Every section in every tab carries an info button. The copy here is the
  // panel explaining itself: what the section is for, how it works, what a
  // user can change in it, and what changing that costs. It has to stay
  // true - when the behaviour changes, change this too, or the help becomes
  // the most confident wrong thing on the page.
  var SECTION_HELP = {
    "h-tiiny-routing": {
      title: "Tiiny routing",
      purpose: "Decide which models each Tiiny keeps resident, and what the gateway brings back when the estate comes back up. This section is about the appliances, so a mesh with no Tiiny at all has nothing here to set.",
      how: "Two halves of one feature, read together. The switch says whether the gateway restores at startup; the lists under it say which models each appliance keeps. A list with the switch off restores nothing, so the state line under the list says which case you are in. The explanation of each half is behind its own button, and that explanation is the gateway's own wording rather than a copy written here.",
      choices: [
        "Turn Restore on startup on or off.",
        "Add a model to an appliance's keep-resident list, chosen from the models that appliance actually offers.",
        "Take a model off a list with the cross on its chip.",
        "Leave a list empty, which means that appliance keeps nothing resident."
      ],
      impact: [
        "A model kept resident holds that appliance's NPU memory for as long as it is loaded, so a long list is a standing claim on the pool.",
        "The restore runs when the gateway starts. It does not yet restore a box that reboots while the gateway stays up.",
        "Both settings are written to the estate config file, so they survive a restart of the gateway and of the appliance."
      ]
    },
    "h-vault-subjects": {
      title: "Subjects",
      purpose: "Name what each vault is for. The name is yours to choose - there is no list of known subjects and nothing is refused.",
      how: "One card per corpus the mesh holds, named after the corpus itself, with the box that serves it, the content type, and how many sources are indexed there. A card tells you the difference between a corpus that is staged on the box and one that is only indexed: a refresh plan for a corpus with nothing on disk will add zero files, and that is worth seeing before you plan one.",
      choices: [
        "Create a subject with a name, and optionally the corpora it holds and the box that serves it.",
        "For a corpus, give it a NAME - any name, yours to choose - and a TYPE from the list. The name says what you call your material; the type says what shape it is, and the type is what decides how the passages are cut.",
        "Leave it empty - the mesh synthesises a subject per corpus from the box lists, so nothing breaks if you never create one."
      ],
      impact: [
        "A new subject changes where a corpus is served from, so the next retrieval for that corpus goes to the box you named.",
        "The type decides the chunk shape at load and at refresh, so changing it re-shapes the material rather than moving it.",
        "It does not move any documents. Nothing is copied or deleted by naming a subject."
      ]
    },
    "h-vault-discover": {
      title: "Vault contents",
      purpose: "See what the appliance already holds, before you load anything into it.",
      how: "A scan reads the appliance's own inventory and classifies what it finds. Random memory - the chat agent's own recollections - is marked uncategorised and observed, and left alone. Data that looks like a corpus is offered as a candidate. Recording what was found writes a registry row for each source, always observed and always unmanaged: the catalogue describes, it does not take custody. Adopting is the separate, explicit action that names a corpus and claims a source, and it is the only one here that changes who is responsible for the data.",
      choices: [
        "Scan first. It writes nothing and tells you what is there.",
        "Record what was found, to get a catalogue to work from.",
        "Adopt the candidates you recognise. Each one asks for a corpus name before it is claimed.",
        "Check the budget first - the line above the buttons is the appliance's own limit, not an estimate."
      ],
      impact: [
        "Scanning and recording are safe. Recording only adds rows to the registry and never touches the appliance.",
        "Adopting makes a source managed. Managed sources are the ones that can be evicted and deleted, and they are evictable by corpus.",
        "Nothing in this section can remove a source. That is the eviction section's job, and it asks twice."
      ]
    },
    "h-vault-inventory": {
      title: "Source inventory",
      purpose: "See every source in a corpus, and who is allowed to remove it.",
      how: "One row per source, paged fifty at a time. Each row says whether the mesh WROTE the file or only FOUND it, and what state it is in. The mesh wrote it means the mesh may evict it. The mesh only found it means the mesh did not write it, so it is never evicted without a separate acknowledgement - and a file the registry has never seen is never deletable at all.",
      choices: [
        "Pick a corpus from the list to see its sources.",
        "Move through the corpus with the pager when it holds more than fifty sources."
      ],
      impact: [
        "None. This section only reads.",
        "It reads the live registry, so it shows what is registered - not every file that exists on the box."
      ]
    },
    "h-vault-actions": {
      title: "Manage the corpus",
      purpose: "Load a corpus, refresh it, or evict it - the four things you do with a corpus once it exists.",
      how: "Plan refresh computes what a refresh WOULD do and changes nothing. Apply refresh does it, and needs the box to be free. Evict removes a corpus's vectors and its documents from the vault, and it asks twice: the first click fetches a preview and says what would go, the second click does it. Load starts a background job, because a 600-file corpus takes about 46 minutes and a browser request cannot hold that open.",
      choices: [
        "Plan refresh is free and safe. Start there.",
        "Evict leaves your own local originals alone. It removes the vault's copy - the appliance's staged copy and the document the service holds - and keeps the record, marked removed, so a later plan does not bring it back."
      ],
      impact: [
        "Apply refresh and evict both touch a box that may be somebody's workspace. Both are refused with a 409 while another agent holds it, and the refusal names the holder.",
        "Evict is the only action here that deletes anything. It is the only one that asks twice."
      ]
    },
    "h-vault-attribution": {
      title: "Attribution preview",
      purpose: "Check what a question would be answered from, and whether that answer can be cited.",
      how: "A question goes to the vault and comes back with the sources it would draw on, each with a relevance score and its publisher and date. A source the mesh never registered comes back marked unattributed - which is the honest answer, because a passage nobody can trace is a passage nobody can check.",
      choices: [
        "Ask about the corpus in the inventory above, or about anything the mesh holds.",
        "Leave the corpus unset to search everything."
      ],
      impact: [
        "None. This section only reads.",
        "A retrieval on a busy box can take a minute or more, and the box's own answer time is what decides it."
      ]
    },
    "h-totals": {
      title: "Mesh at a glance",
      purpose: "One glance that answers whether the mesh is working, before you read anything else.",
      how: "The gateway polls every target's health and model endpoint, and a separate sampler polls each appliance's live NPU state every 5 seconds - appliances only, so a mesh with none has nothing to sample. These counts are merged from those two polls and the whole panel refreshes every 15 seconds.",
      choices: [
        "None here - this section is read-only.",
        "Use the tabs to the right for anything you can change."
      ],
      impact: [
        "None. It only reports.",
        "If the target count is below the total, the Targets tab names the one that is down and why."
      ]
    },
    "h-amc": {
      title: "AMC Health",
      purpose: "Optional: watch the host-side services that back agent memory, without taking an appliance's NPU.",
      how: "Three probes, and all three are optional. Engraphis reads the memory database directly. Obsidian checks the vault path. The replicated-filesystem probe checks that the files are present and materialised locally - a sync client that is asleep still has the files, so this measures what a reader would actually see rather than whether a daemon is running. A machine that runs none of them reports them as not configured, and the mesh routes either way.",
      choices: [
        "Point the mesh at your vault and replicated paths in the config file - if you have them.",
        "Open the AMC README from the docs link."
      ],
      impact: [
        "None on routing. This is observability only.",
        "It never consumes NPU and never changes where a request goes."
      ]
    },
    "h-policy": {
      title: "Routing policy",
      purpose: "Say which target serves each capability, and which one takes over when it cannot.",
      how: "One card per capability. The primary is tried first. The secondary is used when the primary is unreachable, is held by another reservation, or the provider rate-limits it. An entry may name a bare target - the mesh then resolves a capable model itself - or target/model to pin one. The dropdowns only offer models that can actually serve that capability.",
      choices: [
        "Set a primary and a secondary for each capability.",
        "Optionally pin a specific model instead of leaving the mesh to choose.",
        "Leave a slot on Not set to declare that a capability has no fallback."
      ],
      impact: [
        "This is the routing behaviour itself. A change takes effect on the next request.",
        "It is written back to the config file, so it survives a restart of the gateway and of the appliance.",
        "A pinned model keeps being used even when a newer model becomes available."
      ]
    },
    "h-targets": {
      title: "Targets",
      purpose: "Every inference target in one place - health, memory, and what each one is allowed to serve.",
      how: "One card per target. The dot is health. The memory meter is how much of an appliance's NPU pool the resident models have allocated, and only an appliance has one. The load line is the live sampler - whether an appliance is computing right now - and only an appliance has one either. Two counts are shown because they answer different questions: routable is how many models the mesh will actually send chat to, offered is how many the target itself has. For a cloud target, offered is the provider's own catalogue, which is usually far larger than the allow-list you configured.",
      choices: [
        "Browse the models a target offers.",
        "Open the README for the API and config reference."
      ],
      impact: [
        "None here. Priority and the allow-list live in the config file.",
        "This card only reports; changing a target's settings happens in the config, not here."
      ]
    },
    "h-models": {
      title: "Models",
      purpose: "Answer what could I actually run here - the provider's own catalogue, not the routing allow-list.",
      how: "Pick a target to see everything it offers. For an appliance that is the store catalogue, with the NPU footprint and the load time each model would cost you. For a cloud target it is the provider's own list, with context window and price. The type filter groups models by what they do - chat, embedding, rerank, vision, OCR, image, music, video, speech.",
      choices: [
        "Filter the list by model name or by type.",
        "Note the model id you want for the Routing tab."
      ],
      impact: [
        "None. This is the provider's catalogue, not a claim that the mesh will use it.",
        "The allow-list still decides what the mesh will send work to."
      ]
    },
    "h-cloud": {
      title: "Cloud Subscriptions and Quotas",
      purpose: "See how much paid inference is left, before a run hits the wall. A mesh with no cloud provider has nothing to read here.",
      how: "Two independent readings, one card per provider. The MiniMax card reads your plan quota from MiniMax. The OpenRouter card reads your account balance, and separately the daily budget on the API key you configured - those are different numbers, and a single key can be capped well below the account balance. A provider you did not configure has no card, and no card is not an error.",
      choices: [
        "Refresh the readings.",
        "Change the key or the plan in the config file."
      ],
      impact: [
        "None on routing.",
        "The account balance is what you have; the key's daily budget is what that one key may spend before the provider rate-limits it.",
        "The panel shows a cached reading rather than blocking the whole dashboard on the provider's latency."
      ]
    },
    "h-activity": {
      title: "Tiiny Status",
      purpose: "Whether a box is actually working right now, as opposed to merely being reachable.",
      how: "The sampler polls each appliance's live NPU state every 5 seconds. Memory tells you how much is resident; this tells you how much is computing and how many requests are in flight.",
      choices: [
        "None - read-only."
      ],
      impact: [
        "None directly, but it explains why the router skipped a box.",
        "A busy box is skipped even when it is healthy, because its NPU is already occupied."
      ]
    },
    "h-resv": {
      title: "Reservations",
      purpose: "Who holds which Tiiny, and for how much longer.",
      how: "A reservation is a time window on a named box, held by an owner for a stated purpose. While it holds, the mesh refuses to route other work there. A booking can cover more than one box, and then all of them are held - the mesh will not quietly keep only one.",
      choices: [
        "Reserve and release from this panel, or from the API or the tiiny-reserve command.",
        "Set who you are acting as, so a hold has an owner and only that owner can release it.",
        "Schedule future windows so they show up in the Week tab."
      ],
      impact: [
        "This is the section that changes behaviour. A held box is skipped by the router.",
        "A request aimed at a held box fails over to the secondary instead of fighting for the NPU.",
        "Reservations expire on their own; a stale hold does not need clearing by hand.",
        "A hold made here is held by the name in \"acting as\", so that name is what the router is told to respect."
      ]
    },
    "h-week": {
      title: "Week",
      purpose: "See the week as a schedule, so a cron pipeline and a person do not collide.",
      how: "Each booking is drawn in the day it starts, at the hour it starts, coloured by the box it holds. The red line is now. A booking that spans more than one box is marked with each of their colours.",
      choices: [
        "Move between weeks.",
        "Create bookings through the API."
      ],
      impact: [
        "Shows the same reservations the router enforces, so what you see here is what will actually happen.",
        "A future booking does not block work until its window opens - but it will, when it does."
      ]
    },
    "h-history": {
      title: "History",
      purpose: "See what the mesh was asked to do this month: the tokens, who spent them, and which boxes were claimed and for how long. The week above is the schedule; this is what happened.",
      how: "The bars are the last thirty days, taller where more tokens were spent. The three lists break the same month down: tokens by agent, tokens by source, and the boxes that were claimed, most recent first. Traffic that arrived without an agent name is shown as unattributed rather than folded into somebody's total.",
      choices: [
        "Move between weeks for the schedule.",
        "Read the ledger itself at /mesh/ledger?days=30."
      ],
      impact: [
        "Every request the mesh serves is counted, so these are the numbers that actually happened rather than the ones that were meant to.",
        "A request whose upstream sent no token count is counted as a request and not as zero tokens - the difference is the 'counted' figure."
      ]
    },
    "h-appearance": {
      title: "Appearance",
      purpose: "Make the panel look like yours, and give it the key it needs to accept your changes.",
      how: "Two controls. The background image is uploaded to the gateway, which stores it and serves it back on every visit; it sits behind the page under a veil so the text stays readable. The gateway key is what the panel sends when it wants to change something. The theme is in the header - the panel follows your operating system's light or dark setting unless you pick one here.",
      choices: [
        "Upload a background image, or remove the one that is there.",
        "Paste the gateway key so the panel can make changes."
      ],
      impact: [
        "The background image is stored on the gateway and survives a restart.",
        "The gateway key is kept in this browser's local storage, never in the mesh config, and is not written anywhere else.",
        "Without a key you can read the whole panel, but the routing policy and the background cannot be changed."
      ]
    },
    "h-agents": {
      title: "Agents",
      purpose: "See every agent registered against the mesh, what each may do, what each has used, and withdraw access when needed.",
      how: "One card per agent, with its short name, owner, last-seen date, scope chips, and a usage summary. Revoking an agent stops its key from working on the next request.",
      choices: [
        "Click an agent's revoke button to withdraw its access. You will be asked to confirm before the request is sent.",
        "Use the refresh button to reload the list without reloading the page.",
        "Revoked agents remain visible in the list so you can see who was withdrawn and when, but their access is already stopped."
      ],
      impact: [
        "Revoking an agent is immediate — the agent's key stops working on its next request. The action cannot be undone from the dashboard; you will need to generate a new key."
      ]
    },
    "h-settings": {
      title: "Settings",
      purpose: "Configure startup auto-restore, cloud fallback consent, and inference targets across the mesh estate, alongside appearance and browser gateway key.",
      how: "Use the info button on each card for what it is for, why it matters, and what data you need. Toggle startup auto-restore, choose None (Local Only) or a cloud fallback provider, and add, edit, enable, disable, or remove inference targets.",
      choices: [
        "Turn startup auto-restore on or off for keep-resident models.",
        "Choose None (Local Only), OpenRouter, or MiniMax for cloud fallback on HTTP 429.",
        "Add a new target, edit an existing target's endpoint, kind, priority, and key env var, toggle it on or off, or remove it.",
        "Upload or remove a background image and save or clear this browser's gateway key."
      ],
      impact: [
        "Changes are written atomically to the gateway configuration file with a backup created first.",
        "Disabling or removing a target stops new traffic to it immediately.",
        "Selecting a cloud fallback provider allows unpinned chat prompts to leave local hardware on upstream HTTP 429; None keeps prompts strictly local.",
        "Startup auto-restore controls whether resident models are reloaded when the gateway starts."
      ]
    }
  };

  /* ----------------------------------------------- settings cards help -- */
  /* the author directive (2026-12-14 08:45 PST):
     "On the settings tab, we need an information button for every card that
      describes what the card is used, why it's important and what data the user
      needs to fill out the card."
     Every Settings card info button opens plain-language help with 3 parts:
     1. What this is for
     2. Why it matters (consequences: privacy, residency, keys)
     3. What you need (actual inputs, data sources, secrets) */

  var SETTINGS_CARD_HELP = {
    "auto_restore": {
      title: "Startup Auto-Restore",
      what: "Controls whether the gateway reloads your configured keep-resident models on local Tiiny appliances when the gateway starts.",
      why: "When enabled, resident models warm up automatically when the gateway starts so agents do not wait on a cold load; it only loads models that fit within each appliance's available memory headroom. When disabled, models stay unloaded until a request asks for them.",
      need: "Nothing to fill out — just choose Turn On or Turn Off. Requires a panel or gateway key to save the change."
    },
    "cloud_fallback": {
      title: "Cloud Fallback",
      what: "Sets an optional secondary cloud provider (OpenRouter or MiniMax) for unpinned chat requests when local appliances return HTTP 429 (rate-limited or busy).",
      why: "Prompts stay strictly local when set to None (Local Only). Selecting a cloud provider lets unpinned chat requests leave local hardware and incur cloud spend on upstream 429; exact pins (target/model), intent placements, and local-only/private requests never fall back to cloud.",
      need: "Just a choice: None (Local Only), OpenRouter, or MiniMax. If you choose a cloud provider, its target must be configured with its API key environment variable in the gateway. Requires a panel or gateway key to save."
    },
    "targets": {
      title: "Inference Targets",
      what: "Adds, edits, enables, disables, or removes inference endpoints — local appliances (such as Tiiny), local servers (Ollama, LM Studio, OffGrid), or cloud providers.",
      why: "Every enabled target becomes routable across the mesh, letting agents discover models, reserve hardware slots, and send completions. Disabling a target stops new traffic to it while keeping its configuration.",
      need: "Target ID (unique name, e.g. 'tiiny-1'), Kind ('tiiny', 'openai', or 'anthropic'), Base URL (e.g. 'http://127.0.0.1:8000/v1'), optional Admin URL (for Tiiny lifecycle and residency control), Key Env Var (the environment variable name holding the bearer token, if needed — not the secret itself), and Priority (lower numbers preferred). Requires a panel or gateway key to save."
    },
    "system_upgrade": {
      title: "System & Upgrade",
      what: "Shows the running Uncommon Agency version, lets you manually check PyPI for newer releases, backs up local metadata, and starts an explicit upgrade or prints the exact pinned command.",
      why: "Upgrades are strictly user-initiated — never automatic and never polled in the background — with zero telemetry beyond the PyPI lookup itself. Upgrades are refused while reservations, controller locks, or requests are active, metadata is backed up first, and rollback steps naming the previous version are shown before you commit.",
      need: "Nothing to fill out — click 'Check for updates' to query PyPI, review the target version, release notes, and rollback instructions, then explicitly confirm to upgrade. Requires a panel or gateway key."
    },
    "theme": {
      title: "Theme",
      what: "Chooses whether the dashboard uses your system appearance, Light mode, or Dark mode.",
      why: "Adjusts panel contrast and palette to your preference without affecting any gateway routing or data. Your choice is saved in this browser's local storage and applied before first paint so the page does not flash on reload.",
      need: "Nothing to fill out — just pick System, Light, or Dark. No gateway key is required."
    },
    "bg_image": {
      title: "Background Image",
      what: "Uploads or removes a custom background image displayed behind the dashboard.",
      why: "Personalizes the panel visually. The image is stored on the gateway, persists across restarts, and sits beneath a veil so text stays readable in both light and dark themes.",
      need: "An image file from your computer (PNG, JPEG, WebP, or GIF, up to 12 MB). Optional. Requires a gateway or panel key to upload or remove."
    },
    "gateway_key": {
      title: "Gateway Key",
      what: "Saves or clears the bearer key this browser sends when making changes to the gateway (settings, targets, fallback, policy, or background).",
      why: "Reading the dashboard needs no key on loopback, but write actions are refused without an authorized credential. The key is stored only in this browser's local storage — never written into the mesh config — and clearing the field and clicking Save key removes it.",
      need: "Your panel credential or gateway key from setup (for example, minted with 'uncommon-agency agent' or read from the gateway's key file on the host)."
    }
  };

  function openCardHelp(helpId, opener) {
    var help = SETTINGS_CARD_HELP[helpId];
    if (!help) return;
    var bodyHtml =
      '<section class="help-sec"><h3>What this is for</h3><p>' + helpEsc(help.what) + "</p></section>" +
      '<section class="help-sec"><h3>Why it matters</h3><p>' + helpEsc(help.why) + "</p></section>" +
      '<section class="help-sec"><h3>What you need</h3><p>' + helpEsc(help.need) + "</p></section>";
    showHelpDialog(help.title, bodyHtml, opener);
  }

  function makeCardInfoButton(helpId) {
    var help = SETTINGS_CARD_HELP[helpId];
    if (!help) return null;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "help-btn card-help-btn";
    btn.setAttribute("aria-label", "About " + help.title);
    btn.title = "About " + help.title;
    btn.setAttribute("data-help-card", helpId);
    btn.innerHTML = '<span aria-hidden="true">i</span>';
    btn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      openCardHelp(helpId, btn);
    });
    return btn;
  }

  /* ------------------------------------------------------- the vault guide */
  /* The information button on the Vaults tab. It answers one question:
     "what can go in a vault, and what should I do before I put it there?"

     It is a longer piece of prose than the section help, because the
     answer is not about a control on the page - it is about the shape
     of the resource. The vault is shared with TiinyOS's own semantic
     memory, it has a finite budget, and whatever goes in it will be
     read by agents that may not be the agent that loaded it. */

  var VAULT_GUIDE = {
    title: "What goes in a vault",
    intro: "The vault is the appliance's memory. TiinyOS writes its own " +
      "semantic memory there, and Uncommon Agency writes a corpus there. They " +
      "share one finite store, so a corpus is a decision about what " +
      "else the appliance can keep.",
    sections: [
      {
        h: "The vault is a shared resource",
        p: ["TiinyOS keeps semantic memory in the vault, and now a RAG " +
            "system keeps its corpus there as well. Both are vectors and " +
            "documents in the same place.",
            "That has one practical consequence: the memory TiinyOS writes " +
            "when you talk to it, and the documents you deliberately load, " +
            "compete for the same space. Loading a large corpus is not free " +
            "even when nothing else is running."],
        ul: ["Memory written by the chat agent is not yours to remove. It is " +
             "marked observed and unmanaged, and the mesh leaves it alone.",
             "A corpus you load is yours. It is marked managed, and it can be " +
             "refreshed, evicted, or replaced when its purpose changes."]
      },
      {
        h: "What this is for",
        p: ["The use case that started this: a local RAG system that lets a " +
            "small coding model reach past its own weights. The model " +
            "supplies the judgement; the vault supplies the reference " +
            "material it does not have memorised.",
            "Two things earn their place in that role. Reference " +
            "documentation for the languages and tools in use, so the model " +
            "writes correct calls instead of plausible ones. And current " +
            "security guidance, so the code it writes does not ship with the " +
            "flaws that are already documented.",
            "A corpus that does neither is a corpus that costs space and " +
            "returns noise."]
      },
      {
        h: "Public sources worth considering",
        p: ["There are public datasets that fit the use case above. These " +
            "three are the ones that proved out on a Tiiny, and they are " +
            "examples rather than a menu - the vault takes any corpus " +
            "you load."],
        ul: ["The OWASP Cheat Sheet Series, on GitHub. One Markdown file " +
             "per security topic, 143 of them, under a Creative Commons " +
             "licence that permits reuse.",
             "DevDocs. One JSON file per documentation set - Python, Bash, " +
             "Git, Docker - each holding the set's pages as HTML, which is " +
             "converted to text before it is chunked.",
             "Open Source Vulnerabilities. A bulk export of the OSV " +
             "database for PyPI, compacted to a text record per " +
             "vulnerability."]
      },
      {
        h: "Check the size before you import",
        p: ["A vault has a limited storage capacity, and it is shared with " +
            "everything else the appliance does. Before importing, ask your " +
            "agent to look at the corpus you intend to use and filter it for " +
            "relevance and size - it can tell you what a corpus would cost " +
            "before you pay for it.",
            "The capacity readout above the scan is the appliance's own " +
            "budget: how much it will keep, how far a peak may go, and how " +
            "much free space it insists on before it writes again. Those are " +
            "the configured limits, not a measurement of the disk - the mesh " +
            "reads them from the appliance rather than needing root."],
        ul: ["Ask the agent to filter, not just to count. A thousand sheets " +
             "on one topic is often worse than a hundred across the topics " +
             "you actually work in.",
             "Load in the right order. The first corpus should be the one " +
             "you will use every day."]
      },
      {
        h: "Your agents need the companion skill",
        p: ["A corpus in the vault is unreachable to an agent that does not " +
            "know how to ask for it. The companion skill teaches an agent " +
            "how to query the vault, how to read the attribution that comes " +
            "back, and how to cite it.",
            "If you are managing agents, instruct them to tell their " +
            "sub-agents to use the skill as well. A sub-agent that writes " +
            "code without the vault is the exact problem the corpus was " +
            "loaded to solve.",
            "One appliance does one thing at a time. If the appliance is " +
            "generating, retrieval will not answer. Retrieve the material " +
            "first, hand it to the agent as a file, and let the agent " +
            "work from that."]
      }
    ],
    examples: [
      {
        name: "OWASP Cheat Sheet Series",
        source: "github.com/OWASP/CheatSheetSeries - 143 Markdown files, " +
          "one per security topic, CC-BY-SA-4.0",
        use: "Current application-security practice, in a form a small " +
          "model can be pointed at while it writes.",
        files: ["DOM_Clobbering_Prevention_Cheat_Sheet.md",
                "Access_Control_Cheat_Sheet.md",
                "AI_Agent_Security_Cheat_Sheet.md",
                "Attack_Surface_Analysis_Cheat_Sheet.md",
                "Abuse_Case_Cheat_Sheet.md"]
      },
      {
        name: "DevDocs",
        source: "documents.devdocs.io - one db.json per set: Python 3.13, " +
          "Bash, Git, Docker. HTML converted to text before chunking.",
        use: "Language, shell, and tooling reference, so the model writes " +
          "the correct call instead of a plausible one.",
        files: ["python/db.json", "bash/db.json", "git/db.json",
                "docker/db.json"]
      },
      {
        name: "Open Source Vulnerabilities",
        source: "The OSV database's PyPI bulk export, compacted to a text " +
          "record per vulnerability.",
        use: "Awareness of current threats against the dependencies a " +
          "project already has.",
        files: ["all.zip - one record per package and advisory"]
      }
    ]
  };

  function ensureGuideDialog() {
    var dlg = document.getElementById("guide-dialog");
    if (dlg) return dlg;
    dlg = document.createElement("dialog");
    dlg.id = "guide-dialog";
    dlg.className = "help-dialog guide-dialog";
    dlg.setAttribute("aria-labelledby", "guide-dialog-title");
    dlg.innerHTML =
      '<div class="help-panel">' +
        '<div class="help-head">' +
          '<h2 id="guide-dialog-title"></h2>' +
          '<button type="button" class="help-close" aria-label="Close this information">&times;</button>' +
        "</div>" +
        '<div class="help-body"></div>' +
      "</div>";
    document.body.appendChild(dlg);
    dlg.addEventListener("click", function (ev) {
      if (ev.target === dlg) closeGuide();
    });
    dlg.querySelector(".help-close").addEventListener("click", function () { closeGuide(); });
    dlg.addEventListener("close", function () { restoreGuideFocus(); });
    return dlg;
  }

  var guideOpener = null;

  function restoreGuideFocus() {
    var opener = guideOpener;
    if (!opener) return;
    guideOpener = null;
    var go = function () {
      if (opener.focus && opener.offsetParent !== null) { opener.focus(); return; }
      var tab = document.querySelector('[role="tab"][aria-selected="true"]');
      if (tab && tab.focus) tab.focus();
    };
    var done = false;
    var once = function () { if (done) return; done = true; go(); };
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(function () { requestAnimationFrame(once); });
    }
    setTimeout(once, 80);
  }

  function closeGuide() {
    var dlg = document.getElementById("guide-dialog");
    if (!dlg) return;
    if (typeof dlg.close === "function" && dlg.open) dlg.close();
    else dlg.removeAttribute("open");
    restoreGuideFocus();
  }

  function openVaultGuide(opener) {
    var dlg = ensureGuideDialog();
    dlg.querySelector("#guide-dialog-title").textContent = VAULT_GUIDE.title;
    var body = dlg.querySelector(".help-body");
    body.textContent = "";
    var intro = make("p", "guide-intro", VAULT_GUIDE.intro);
    body.appendChild(intro);
    VAULT_GUIDE.sections.forEach(function (sec) {
      var s = make("section", "help-sec");
      s.appendChild(make("h3", null, sec.h));
      (sec.p || []).forEach(function (para) {
        s.appendChild(make("p", null, para));
      });
      if (sec.ul && sec.ul.length) {
        var ul = make("ul");
        sec.ul.forEach(function (li) { ul.appendChild(make("li", null, li)); });
        s.appendChild(ul);
      }
      body.appendChild(s);
    });
    // The worked examples. Each source gets its name, where it came
    // from, what it is for, and the files it actually contains - the
    // point being that a corpus is a set of specific documents, not a
    // label.
    var ex = make("section", "help-sec guide-examples");
    ex.appendChild(make("h3", null, "Worked examples"));
    VAULT_GUIDE.examples.forEach(function (item) {
      var card = make("div", "guide-example");
      card.appendChild(make("h4", null, item.name));
      card.appendChild(make("p", "guide-src", item.source));
      card.appendChild(make("p", null, item.use));
      var ul = make("ul", "guide-files");
      item.files.forEach(function (f) { ul.appendChild(make("li", null, f)); });
      card.appendChild(ul);
      ex.appendChild(card);
    });
    body.appendChild(ex);
    guideOpener = opener || null;
    if (dlg.open) return;
    if (typeof dlg.showModal === "function") dlg.showModal();
    else {
      dlg.setAttribute("open", "");
      dlg.classList.add("help-fallback");
    }
    var close = dlg.querySelector(".help-close");
    if (close) close.focus();
  }

  function helpEsc(s) {
    return String(s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function ensureHelpDialog() {
    var dlg = document.getElementById("help-dialog");
    if (dlg) return dlg;
    dlg = document.createElement("dialog");
    dlg.id = "help-dialog";
    dlg.className = "help-dialog";
    dlg.setAttribute("aria-labelledby", "help-dialog-title");
    dlg.innerHTML =
      '<div class="help-panel">' +
        '<div class="help-head">' +
          '<h2 id="help-dialog-title"></h2>' +
          '<button type="button" class="help-close" aria-label="Close this information">&times;</button>' +
        "</div>" +
        '<div class="help-body"></div>' +
      "</div>";
    document.body.appendChild(dlg);
    dlg.addEventListener("click", function (ev) {
      // The dialog element itself is the backdrop: a click that lands on it
      // rather than on the panel is a click outside.
      if (ev.target === dlg) closeHelp();
    });
    dlg.querySelector(".help-close").addEventListener("click", function () { closeHelp(); });
    // Every close path - the close button, Escape, a backdrop click, a
    // programmatic close - has to hand focus back to the button that opened
    // the dialog, or keyboard users land at the top of the page.
    dlg.addEventListener("close", function () {
      restoreFocus();
    });
    return dlg;
  }

  var helpOpener = null;

  // Show a body in the panel's own help dialog. Every prose surface
  // goes through here, so the modal, the focus and the focus-restore all
  // behave the same way whatever opened it.
  function showHelpDialog(title, bodyHtml, opener) {
    var dlg = ensureHelpDialog();
    dlg.querySelector("#help-dialog-title").textContent = title;
    dlg.querySelector(".help-body").innerHTML = bodyHtml;
    helpOpener = opener || null;
    // showModal() throws if the dialog is already open. The content above has
    // already been swapped in, so just leave it up.
    if (dlg.open) return;
    if (typeof dlg.showModal === "function") {
      dlg.showModal();
    } else {
      dlg.setAttribute("open", "");
      dlg.classList.add("help-fallback");
    }
    var close = dlg.querySelector(".help-close");
    if (close) close.focus();
  }

  function openHelp(id, opener) {
    var help = SECTION_HELP[id];
    if (!help) return;
    showHelpDialog(help.title,
      '<section class="help-sec"><h3>Purpose</h3><p>' + helpEsc(help.purpose) + "</p></section>" +
      '<section class="help-sec"><h3>How it works</h3><p>' + helpEsc(help.how) + "</p></section>" +
      '<section class="help-sec"><h3>Choices you can make</h3><ul>' +
        help.choices.map(function (c) { return "<li>" + helpEsc(c) + "</li>"; }).join("") +
      "</ul></section>" +
      '<section class="help-sec"><h3>What your choices do</h3><ul>' +
        help.impact.map(function (c) { return "<li>" + helpEsc(c) + "</li>"; }).join("") +
      "</ul></section>",
      opener);
  }

  // A button inside a hidden tab panel cannot take focus, so the opener is
  // often not focusable by the time the dialog closes - the user may have
  // switched tabs while it was open. Fall back to the active tab button,
  // which is always visible.
  function restoreFocus() {
    var opener = helpOpener;
    // Idempotent: the close event and closeHelp can both reach here, and
    // only the first one should move the focus.
    if (!opener) return;
    helpOpener = null;
    var go = function () {
      if (opener.focus && opener.offsetParent !== null) {
        opener.focus();
        return;
      }
      var tab = document.querySelector('[role="tab"][aria-selected="true"]');
      if (tab && tab.focus) tab.focus();
    };
    // A modal dialog still holds focus while it is closing, so a focus()
    // call made now is thrown away and the user lands on the body. Wait
    // until the dialog has actually left the top layer.
    //
    // requestAnimationFrame is the right clock in a visible tab, but a tab
    // that is not painting never runs it - so race it against a timer and
    // take whichever fires first.
    var done = false;
    var once = function () {
      if (done) return;
      done = true;
      go();
    };
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(function () { requestAnimationFrame(once); });
    }
    setTimeout(once, 80);
  }

  function closeHelp() {
    var dlg = document.getElementById("help-dialog");
    if (!dlg) return;
    if (typeof dlg.close === "function" && dlg.open) dlg.close();
    else dlg.removeAttribute("open");
    // Restore here rather than relying on the dialog's close event: not
    // every browser fires it for a programmatic close, and a keyboard user
    // who loses their place is worse off than a stray event.
    restoreFocus();
  }

  function injectHelpButtons() {
    var sections = document.querySelectorAll("section.section[aria-labelledby]");
    Array.prototype.forEach.call(sections, function (sec) {
      var id = sec.getAttribute("aria-labelledby");
      var help = SECTION_HELP[id];
      if (!help) return;
      if (sec.querySelector(".help-btn")) return;
      var head = sec.querySelector(".section-head");
      var title = sec.querySelector("h2");
      if (!head || !title) return;
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "help-btn";
      btn.setAttribute("aria-label", "About " + help.title);
      btn.title = "About " + help.title;
      btn.innerHTML = '<span aria-hidden="true">i</span>';
      btn.addEventListener("click", function () { openHelp(id, btn); });
      // Directly after the heading: the button belongs to the section title,
      // not to whatever happens to sit at the right-hand end of the row.
      head.insertBefore(btn, title.nextSibling);
    });
  }

  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Escape") return;
    var guide = document.getElementById("guide-dialog");
    if (guide && guide.hasAttribute("open")) { closeGuide(); return; }
    var dlg = document.getElementById("help-dialog");
    if (dlg && dlg.hasAttribute("open")) closeHelp();
  });



  /* ------------------------------------------------------------- vaults -- */
  /* The Vaults tab. A subject is what a vault RAG system is for, and the
     name is the operator's to choose - there is no list of known subjects
     and no allow-list. From a subject the tab reaches the corpus, the
     sources behind it, and the four things an operator does with a corpus:
     load it, plan a refresh, apply one, or evict it.

     Every destructive action here goes through a two-step confirm. There
     is no precedent for that in this dashboard, so the pattern is built
     once, below, and reused: the first click arms the button and shows
     what will happen, the second click does it. */

  var vaultState = {
    subjects: [],
    corpora: [],          // the corpus list, for the picker
    corpus: "",           // the corpus being looked at
    corpusType: "",       // the content type of that corpus
    box: "",              // the Tiiny in play - the one the chooser picked
    rows: [],             // the vault status rows, one per Tiiny
    targets: null,        // the chooser's list; null until the first read
    needsKey: false,      // the read was refused: the key was not presented
    sources: [],
    offset: 0,
    limit: 50,
    total: 0,
    armed: null,          // the action armed for confirmation
    plan: null,           // the last eviction preview
    job: null             // the last load job
  };

  function vaultGet(path) {
    // The gateway's routes are behind its bearer. A vault read without
    // the key is a 401 that looks like an empty vault, so the key goes
    // on every vault request.
    var opts = { cache: "no-store", headers: authHeaders() };
    return fetch(API_BASE + path, opts).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
        if (!res.ok) {
          return { ok: false, status: res.status,
                   error: (data && data.error) ||
                          ("the gateway answered HTTP " + res.status) };
        }
        return { ok: true, status: res.status, data: data };
      });
    });
  }

  function vaultMsg(node, text, kind) {
    if (!node) return;
    if (!text) { node.hidden = true; node.textContent = ""; return; }
    node.hidden = false;
    node.textContent = text;
    node.className = "vault-msg" + (kind ? " " + kind : "");
  }

  // Two-step confirm. The first click arms; the second click fires. The
  // button says what the second click will do, so the operator is never
  // guessing.
  function vaultArm(node, label, action) {
    if (vaultState.armed === action) {
      vaultState.armed = null;
      node.textContent = label;
      node.classList.remove("armed");
      action.run();
      return;
    }
    vaultState.armed = action;
    node.textContent = action.armedLabel || ("yes, " + label);
    node.classList.add("armed");
    if (vaultState.armedReset) clearTimeout(vaultState.armedReset);
    vaultState.armedReset = setTimeout(function () {
      vaultState.armed = null;
      node.textContent = label;
      node.classList.remove("armed");
    }, 12000);
  }

  function vaultLoadStatus() {
    return vaultGet("/mesh/vault/status").then(function (res) {
      if (!res.ok) {
        // A 401 here means the panel has no key. Say what is missing and
        // how to supply it, rather than leaving an empty tab with a bare
        // "unauthorised" that reads like a fault in the vault.
        if (res.status === 401) {
          vaultMsg($("#vault-action-msg"),
            "The vault view needs the mesh key. Open this panel with " +
            "?key=... - the key is in ~/.hermes/mesh/gateway_key.", "bad");
        } else {
          vaultMsg($("#vault-action-msg"), res.error, "bad");
        }
        vaultState.targets = [];
        vaultState.needsKey = (res.status === 401);
        vaultRenderTargets();
        return;
      }
      var data = res.data || {};
      var rows = data.boxes || [];
      vaultState.rows = rows;
      vaultState.targets = rows.map(function (row) {
        return { box: row.box, corpora: row.corpora || [], reachable: !!row.reachable };
      });
      vaultState.subjects = [];
      vaultState.corpora = [];
      var corpusSeen = {};
      rows.forEach(function (row) {
        // The type of a corpus is on its refresh plan, which is where
        // the mesh keeps everything it knows about one corpus. The
        // plan is per corpus; the row's "corpora" list is only names.
        var plans = row.corpus_plans || [];
        (row.corpora || []).forEach(function (c) {
          // Keyed by box AND corpus: two appliances can hold a corpus of
          // the same name, and one of them must not vanish.
          var seenKey = row.box + "\u0000" + c;
          if (!corpusSeen[seenKey]) {
            corpusSeen[seenKey] = true;
            var plan = plans.filter(function (p) {
              return p.corpus === c;
            })[0] || {};
            vaultState.corpora.push({
              corpus: c,
              box: row.box,
              type: plan.data_type || "",
              key: plan.corpus_key || ""
            });
          }
        });
      });
      // Keep the target the operator chose if it is still there, and
      // otherwise take the first: a mesh with one Tiiny shows that one,
      // and a mesh with five shows the first and lets the operator move
      // to another.
      if (!vaultState.box || !rows.some(function (r) { return r.box === vaultState.box; })) {
        vaultState.box = rows.length ? rows[0].box : "";
        vaultState.corpus = "";
      }
      vaultRenderTargets();
      vaultRenderSubjects(rows);
      vaultRenderCorpusPicker();
      var mine = vaultState.corpora.filter(function (c) {
        return c.box === vaultState.box;
      });
      if (!mine.length) {
        vaultState.corpus = "";
        vaultLoadSources();
        vaultRenderActions();
      } else if (vaultState.corpus && mine.some(function (c) {
        return c.corpus === vaultState.corpus;
      })) {
        vaultSelectCorpus(vaultState.corpus, vaultState.box);
      } else {
        vaultSelectCorpus(mine[0].corpus, vaultState.box);
      }
    });
  }

  // The target chooser. The Vaults tab works with ONE Tiiny at a time,
  // and this says which. A mesh with one Tiiny shows one chip; a mesh
  // with five shows five and the row wraps. One tab either way - a tab
  // per vault would crowd out fast.
  function vaultRenderTargets() {
    var wrap = $("#vault-targets");
    if (!wrap) return;
    wrap.textContent = "";
    var targets = vaultState.targets;
    if (targets === null) {
      wrap.appendChild(make("div", "empty", "Reading the vault..."));
      return;
    }
    if (!targets.length) {
      // Two very different empties, and saying the wrong one sends the
      // reader to fix the wrong thing.
      wrap.appendChild(make("div", "empty", vaultState.needsKey
        ? "The vault cannot be read without the mesh key."
        : "No Tiiny with a vault is configured."));
      return;
    }
    var row = make("div", "vault-target-row");
    targets.forEach(function (t) {
      var on = t.box === vaultState.box;
      var b = make("button", "vault-target" + (on ? " on" : ""), null);
      b.type = "button";
      b.setAttribute("aria-pressed", on ? "true" : "false");
      b.appendChild(make("span", "vault-target-name", t.box));
      var n = (t.corpora || []).length;
      b.appendChild(make("span", "vault-target-meta",
        n + (n === 1 ? " corpus" : " corpora") +
        (t.reachable ? "" : " - did not answer")));
      b.title = t.reachable
        ? t.box + " - " + ((t.corpora || []).join(", ") || "no corpora")
        : t.box + " did not answer, so its vault cannot be read right now.";
      b.addEventListener("click", function () { vaultSelectTarget(t.box); });
      row.appendChild(b);
    });
    wrap.appendChild(row);
    vaultRenderScope();
  }

  // The scope line: what this tab is pointed at right now.
  function vaultRenderScope() {
    var line = $("#vault-scope");
    if (!line) return;
    var targets = vaultState.targets || [];
    var t = targets.filter(function (x) { return x.box === vaultState.box; })[0];
    if (!t) { line.hidden = true; return; }
    var names = t.corpora || [];
    line.hidden = false;
    line.textContent = names.length
      ? "Working with " + t.box + " - " + names.join(", ") + "."
      : "Working with " + t.box + " - no corpora on it yet.";
  }

  // Choosing a target re-points everything below the chooser.
  function vaultSelectTarget(box) {
    if (!box) return;
    vaultState.box = box;
    vaultState.corpus = "";
    vaultState.corpusType = "";
    vaultState.offset = 0;
    vaultState.plan = null;
    vaultState.armed = null;
    vaultRenderTargets();
    vaultRenderSubjects(vaultState.rows || []);
    vaultRenderCorpusPicker();
    var mine = vaultState.corpora.filter(function (c) { return c.box === box; });
    if (mine.length) {
      vaultSelectCorpus(mine[0].corpus, box);
    } else {
      var sel = $("#vault-inventory-corpus");
      if (sel) sel.textContent = "";
      vaultLoadSources();
      vaultRenderActions();
    }
  }

  function vaultRenderSubjects(rows) {
    var grid = $("#vault-subject-grid");
    var empty = $("#vault-subject-empty");
    if (!grid) return;
    grid.textContent = "";
    // Only the chosen target's vaults are shown. The chooser above says
    // which machine is in play; putting every machine's corpora on one
    // screen is the thing the chooser exists to stop.
    var scoped = rows.filter(function (r) {
      return !vaultState.box || r.box === vaultState.box;
    });
    if (!scoped.length) {
      if (empty) {
        empty.hidden = false;
        empty.textContent = vaultState.box
          ? vaultState.box + " has no vault configured yet."
          : "No vault is configured.";
      }
      return;
    }
    if (empty) empty.hidden = true;

    // One card per subject. The subjects come from the corpora the boxes
    // hold, so a corpus the mesh has never heard of still shows up here -
    // named after itself.
    // Keyed by corpus AND box. Keying by the corpus name alone silently
    // loses a machine: two appliances that happen to hold a corpus of
    // the same name collapsed into one card, and the surviving card
    // kept only the first box's attribution - so a vault that was on two
    // machines looked like a vault on one, with no way to tell which.
    var byCorpus = {};
    scoped.forEach(function (row) {
      (row.corpora || []).forEach(function (c) {
        var key = row.box + "\u0000" + c;
        if (!byCorpus[key]) byCorpus[key] = { subject: c, box: row.box, corpora: [] };
        byCorpus[key].corpora.push(c);
      });
    });
    Object.keys(byCorpus).forEach(function (key) {
      var info = byCorpus[key];
      var name = info.subject;
      var row = scoped.filter(function (r) { return r.box === info.box; })[0] || {};
      var plans = row.corpus_plans || [];
      var plan = plans.filter(function (p) { return p.corpus === name; })[0] || {};

      var card = make("div", "vault-card");
      var head = make("div", "vault-card-head");
      head.appendChild(make("span", "vault-card-name", name));
      var reach = make("span", "badge " + (row.reachable ? "ok" : "bad"),
                       row.reachable ? "reachable" : "unreachable");
      head.appendChild(reach);
      card.appendChild(head);

      var stats = make("div", "vault-stats");
      [
        ["box", info.box],
        ["type", vaultTypeLabel(plan.data_type)],
        ["indexed", fmtInt(plan.indexed)],
        ["staged", plan.staged ? fmtInt(plan.files_on_disk) : "not staged"],
        ["owned", fmtInt(plan.owned)]
      ].forEach(function (pair) {
        var s = make("div", "vault-stat");
        s.appendChild(make("span", "vault-stat-k", pair[0]));
        s.appendChild(make("span", "vault-stat-v", pair[1] === undefined ? "—" : pair[1]));
        stats.appendChild(s);
      });
      card.appendChild(stats);

      // A corpus that was uploaded rather than staged reads as "not
      // staged" next to a real index count. Say why, rather than showing
      // a zero that means nothing.
      if (plan.indexed && !plan.staged) {
        card.appendChild(make("div", "vault-note",
          "Indexed from an upload, not staged on the box. A refresh plan will show zero files to add."));
      }
      grid.appendChild(card);
    });
  }

  function vaultRenderCorpusPicker() {
    var sel = $("#vault-inventory-corpus");
    if (!sel) return;
    var current = sel.value;
    sel.textContent = "";
    // Only the chosen target's corpora: this picker chooses WHAT to work
    // on inside the machine the chooser picked, not which machine.
    var mine = vaultState.corpora.filter(function (c) {
      return !vaultState.box || c.box === vaultState.box;
    });
    mine.forEach(function (c) {
      var opt = document.createElement("option");
      opt.value = c.corpus;
      // The name and the type. The machine is already named by the
      // chooser above, so repeating it here would only be noise.
      opt.textContent = c.corpus +
        (c.type ? " — " + vaultTypeLabel(c.type) : "");
      opt.title = c.box;
      sel.appendChild(opt);
    });
    if (current && mine.some(function (c) { return c.corpus === current; })) {
      sel.value = current;
    }
  }

  function vaultSelectCorpus(corpus, box) {
    vaultState.corpus = corpus || "";
    vaultState.box = box || "";
    vaultState.offset = 0;
    vaultState.plan = null;
    vaultState.armed = null;
    // The type of the selected corpus. It is remembered so the load
    // dialog can offer it as the starting point, and so the header
    // can say what kind of material this is.
    var known = vaultState.corpora.filter(function (x) {
      return x.corpus === vaultState.corpus;
    })[0];
    vaultState.corpusType = known ? (known.type || "") : "";
    var sel = $("#vault-inventory-corpus");
    if (sel && corpus) sel.value = corpus;
    vaultLoadSources();
    vaultRenderActions();
  }

  function vaultLoadSources() {
    var head = $("#vault-inv-head");
    var box = $("#vault-inventory");
    var empty = $("#vault-inventory-empty");
    if (!vaultState.corpus) {
      if (box) box.textContent = "";
      if (empty) empty.hidden = false;
      return;
    }
    var q = "/mesh/vault/sources?corpus=" + encodeURIComponent(vaultState.corpus) +
            "&box=" + encodeURIComponent(vaultState.box || "") +
            "&offset=" + vaultState.offset + "&limit=" + vaultState.limit;
    vaultGet(q).then(function (res) {
      if (!res.ok) {
        if (head) head.textContent = "";
        if (box) box.textContent = "";
        if (empty) { empty.hidden = false; empty.textContent = res.error; }
        return;
      }
      var data = res.data || {};
      vaultState.sources = data.sources || [];
      vaultState.total = data.total || 0;
      if (data.box) vaultState.box = data.box;

      if (head) {
        head.textContent = "";
        var chips = make("div", "chiprow");
        [
          ["corpus", vaultState.corpus],
          ["box", vaultState.box],
          ["sources", fmtInt(data.total)],
          ["managed", fmtInt(data.managed)],
          ["unmanaged", fmtInt(data.unmanaged)]
        ].forEach(function (pair) {
          var c = make("span", "chip");
          c.appendChild(make("span", "vault-stat-k", pair[0]));
          c.appendChild(make("span", "vault-stat-v", pair[1]));
          chips.appendChild(c);
        });
        head.appendChild(chips);
      }

      if (box) {
        box.textContent = "";
        vaultState.sources.forEach(function (rec) {
          var row = make("div", "vault-inv-row");
          var name = make("span", "vault-inv-name", rec.filename || rec.source_id || "—");
          row.appendChild(name);
          // Custody first: managed means somebody is responsible for
          // this source, and only managed sources can be evicted or
          // deleted. Provenance - who WROTE it - is a separate fact and
          // stays in the tooltip, because a source the mesh wrote can
          // still be observed, and a source the mesh found can still
          // be managed.
          var managed = rec.managed === "managed";
          var b = make("span", "badge " + (managed ? "ok" : "warn"),
                       managed ? "managed" : "unmanaged");
          b.title = managed
            ? ("Managed" + (rec.claimed_by ? " by " + rec.claimed_by : "") +
               ". It can be evicted and deleted. " +
               (rec.by === "bridge" ? "The mesh wrote it." : "The mesh only found it."))
            : ("Unmanaged" + (rec.claimed_by ? " by " + rec.claimed_by : "") +
               ". Nobody is responsible for it, so it is not evicted or deleted. " +
               (rec.by === "bridge" ? "The mesh wrote it." : "The mesh only found it."));
          row.appendChild(b);
          var st = make("span", "badge " + (rec.state === "removed" ? "warn" : "plain"),
                        rec.state || "unknown");
          row.appendChild(st);
          row.appendChild(make("span", "vault-inv-pub", rec.publisher || "—"));
          row.appendChild(make("span", "vault-inv-date", rec.published_at || "—"));
          row.appendChild(make("span", "vault-inv-bytes", fmtInt(rec.bytes)));
          box.appendChild(row);
        });
      }
      if (empty) {
        empty.hidden = vaultState.sources.length > 0;
        if (empty.hidden === false) empty.textContent = "This corpus has no source records.";
      }
      vaultRenderPager();
    });
  }

  /* --------------------------------------------------- vault contents --- */
  /* What the appliance already holds. Three actions, in order:

       scan      reads the appliance's inventory and says what it found
                 - it writes nothing;
       record    writes a registry row for what the scan found, every
                 row observed and unmanaged;
       adopt     the one action that changes custody. It names the
                 corpus the source belongs to and claims it.

     The scan and the record are separate because the operator has to
     see the catalogue before it exists. Adopting is separate again
     because a candidate is not a claim. */

  // Every vault write goes through the dashboard's shared write helper,
  // which carries the key and honours the request timeout.
  function vaultPost(path, body) {
    return apiWrite(path, body || {});
  }

  function vaultScanBox() {
    // The chosen target. This used to read the corpus picker and send a
    // CORPUS name as the box, which put every scan on the wrong machine
    // - or on none.
    return vaultState.box || "";
  }

  function vaultRenderCapacity(report) {
    var node = $("#vault-capacity");
    if (!node) return;
    node.textContent = "";
    if (!report) return;
    var parts = [];
    var gb = function (n) {
      if (!n) return "0 GB";
      return (n / (1024 * 1024 * 1024)).toFixed(1) + " GB";
    };
    if (report.max_retention_bytes) {
      parts.push("keeps up to " + gb(report.max_retention_bytes));
    }
    if (report.peak_cap_bytes) {
      parts.push("peak " + gb(report.peak_cap_bytes));
    }
    if (report.min_free_bytes) {
      parts.push("wants " + gb(report.min_free_bytes) + " free");
    }
    if (!parts.length) {
      node.textContent = "the appliance did not report a budget";
      return;
    }
    node.textContent = (report.box ? report.box : "this Tiiny") +
      "'s budget: " + parts.join(" - ");
  }

  function vaultRenderCandidates(plan) {
    var box = $("#vault-candidates");
    var empty = $("#vault-candidates-empty");
    var head = $("#vault-scan-head");
    if (!box) return;
    box.textContent = "";
    if (head) {
      head.textContent = "";
      var chips = make("div", "chiprow");
      [
        ["box", plan.box || "—"],
        ["found", fmtInt(plan.discovered)],
        ["already recorded", fmtInt((plan.known || []).length)],
        ["look like corpus", fmtInt((plan.candidates || []).length)]
      ].forEach(function (pair) {
        var c = make("span", "chip");
        c.appendChild(make("span", "vault-stat-k", pair[0]));
        c.appendChild(make("span", "vault-stat-v", pair[1]));
        chips.appendChild(c);
      });
      head.appendChild(chips);
    }
    var candidates = plan.candidates || [];
    if (!candidates.length) {
      if (empty) {
        empty.hidden = false;
        empty.textContent = plan.discovered
          ? "Nothing here looks like a corpus. What was found is recorded as observed memory."
          : "The appliance reported no sources.";
      }
      return;
    }
    if (empty) empty.hidden = true;
    candidates.forEach(function (c) {
      var row = make("div", "vault-cand");
      var name = make("span", "vault-cand-name", c.filename || c.source_id);
      row.appendChild(name);
      var cat = make("span", "badge plain", c.category || "corpus");
      cat.title = "What this looks like, judged from its shape and name.";
      row.appendChild(cat);
      // Recorded is not the same as adopted. A recorded source is in the
      // registry as Observed and unmanaged; it can still be adopted.
      var state = make("span", "badge " + (c.recorded ? "ok" : "warn"),
                       c.recorded ? "recorded" : "not recorded");
      state.title = c.recorded
        ? "This source is in the registry as observed. It stays unmanaged until you adopt it."
        : "This source has not been recorded yet.";
      row.appendChild(state);
      row.appendChild(make("span", "vault-inv-bytes", fmtInt(c.bytes)));
      row.appendChild(make("span", "vault-inv-score", fmtInt(c.chunk_count) + " chunks"));
      var adopt = make("button", "btn vault-adopt", c.recorded ? "adopt" : "record, then adopt");
      adopt.title = c.recorded
        ? "Name this corpus, claim it, and make it managed."
        : "Record this source first, then name it and claim it.";
      adopt.type = "button";
      adopt.addEventListener("click", function () {
        var corpus = window.prompt(
          "Name the corpus this source belongs to.\n" +
          "It becomes managed, which is what makes it evictable and deletable.",
          vaultState.corpus || "");
        if (!corpus) return;
        adopt.disabled = true;
        var body = { source_id: c.source_id, corpus: corpus, who: "operator" };
        // An unrecorded source has no registry row to adopt. Record it
        // first, then adopt it. Recording alone never claims anything.
        var prep = c.recorded
          ? Promise.resolve({ ok: true, data: {} })
          : vaultPost("/mesh/vault/catalog", {
              box: vaultScanBox(), only: [c.source_id]
            });
        prep.then(function (res) {
          if (!res.ok) {
            adopt.disabled = false;
            vaultMsg($("#vault-discover-msg"), res.error, "err");
            return null;
          }
          return vaultPost("/mesh/vault/adopt", body);
        }).then(function (res) {
          adopt.disabled = false;
          if (!res) return;
          if (!res.ok) {
            vaultMsg($("#vault-discover-msg"), res.error, "err");
            return;
          }
          vaultMsg($("#vault-discover-msg"),
            c.filename + " is now managed, in the corpus " + corpus + ".", "ok");
          vaultLoadSources();
          vaultScan();
        });
      });
      row.appendChild(adopt);
      box.appendChild(row);
    });
  }

  function vaultScan() {
    var msg = $("#vault-discover-msg");
    vaultMsg(msg, "Reading the appliance's inventory...", null);
    var box = vaultScanBox();
    var q = "/mesh/vault/discover" + (box ? "?box=" + encodeURIComponent(box) : "");
    vaultGet(q).then(function (res) {
      if (!res.ok) {
        vaultMsg(msg, res.error, "err");
        return;
      }
      vaultState.scan = res.data || {};
      vaultRenderCandidates(vaultState.scan);
      var known = (vaultState.scan.known || []).length;
      vaultMsg(msg, "Found " + fmtInt(vaultState.scan.discovered) +
        " source(s)" + (known
          ? ", " + fmtInt(known) + " already recorded."
          : ". Nothing has been recorded yet."), null);
    });
  }

  function vaultCatalog() {
    var msg = $("#vault-discover-msg");
    var box = vaultScanBox();
    vaultMsg(msg, "Recording what was found as observed, unmanaged sources...", null);
    vaultPost("/mesh/vault/catalog", { box: box }).then(function (res) {
      if (!res.ok) {
        vaultMsg(msg, res.error, "err");
        return;
      }
      vaultMsg(msg, "Recorded " + fmtInt(res.data.catalogued) +
        " source(s) as observed. They stay unmanaged until you adopt them.",
        "ok");
      vaultLoadSources();
      // Re-scan rather than clearing the plan. The candidates are still
      // there; recording only marks them as recorded.
      vaultScan();
    });
  }

  function vaultCapacity() {
    var box = vaultScanBox();
    var q = "/mesh/vault/capacity" + (box ? "?box=" + encodeURIComponent(box) : "");
    vaultGet(q).then(function (res) {
      if (!res.ok) return;
      vaultRenderCapacity(res.data || {});
    });
  }

  function vaultRenderPager() {
    var label = $("#vault-inv-page");
    var prev = $("#vault-inv-prev");
    var next = $("#vault-inv-next");
    var shown = vaultState.sources.length;
    var from = vaultState.total ? vaultState.offset + 1 : 0;
    var to = vaultState.offset + shown;
    if (label) label.textContent = shown
      ? (from + "–" + to + " of " + fmtInt(vaultState.total))
      : "—";
    if (prev) prev.disabled = vaultState.offset <= 0;
    if (next) next.disabled = vaultState.offset + vaultState.limit >= vaultState.total;
  }

  function vaultRenderActions() {
    var wrap = $("#vault-actions");
    if (!wrap) return;
    wrap.textContent = "";
    var corpus = vaultState.corpus;
    if (!corpus) {
      wrap.appendChild(make("div", "empty", "Choose a corpus first."));
      return;
    }

    // --- on-hold banner ---
    // The RAG management page may stay visible in the public beta, but
    // the unload feature is on hold while we work with Tiiny to resolve
    // data storage management issues. No unload actions are enabled
    // while this banner is shown.
    var banner = make("div", "vault-on-hold");
    banner.textContent = "This feature is on hold while we work with Tiiny to resolve data storage management issues.";
    wrap.appendChild(banner);

    // --- plan refresh ---
    var planBtn = make("button", "btn", "plan refresh");
    planBtn.title = "Work out what a refresh would do. This changes nothing.";
    planBtn.disabled = true;
    planBtn.addEventListener("click", function () {
      vaultMsg($("#vault-action-msg"), "Planning…", null);
      apiWrite("/mesh/vault/refresh", { corpus: corpus, apply: false })
        .then(function (res) {
          if (!res.ok) { vaultMsg($("#vault-action-msg"), res.error, "bad"); return; }
          var d = res.data || {};
          var plan = d.plan || {};
          var c = plan.counts || {};
          vaultMsg($("#vault-action-msg"),
            "Plan for " + corpus + ": " + fmtInt(c.add) + " to add, " +
            fmtInt(c.replace) + " to replace, " + fmtInt(c.unchanged) +
            " unchanged, " + fmtInt(c.missing) + " indexed but not on disk. " +
            "Nothing was changed.", null);
        });
    });
    wrap.appendChild(planBtn);

    // --- apply refresh ---
    var applyBtn = make("button", "btn", "apply refresh");
    applyBtn.title = "Re-index the corpus. Needs the box to be free.";
    applyBtn.disabled = true;
    applyBtn.addEventListener("click", function () {
      vaultArm(applyBtn, "apply refresh", {
        armedLabel: "yes, apply the refresh",
        run: function () {
          vaultMsg($("#vault-action-msg"), "Applying…", null);
          apiWrite("/mesh/vault/refresh", { corpus: corpus, apply: true })
            .then(function (res) {
              if (!res.ok) { vaultMsg($("#vault-action-msg"), res.error, "bad"); return; }
              var d = res.data || {};
              vaultMsg($("#vault-action-msg"),
                "Refresh applied: " + fmtInt(d.files_added) + " added, " +
                fmtInt(d.files_replaced) + " replaced, " +
                fmtInt(d.files_unchanged) + " unchanged.", null);
              vaultLoadStatus();
              vaultLoadSources();
            });
        }
      });
    });
    wrap.appendChild(applyBtn);

    // --- evict corpus ---
    var evictBtn = make("button", "btn", "evict corpus");
    evictBtn.title = "Remove this corpus from the vault: its vectors and its documents. Your originals are not touched.";
    evictBtn.disabled = true;
    // The eviction is a two-step: the first click fetches the preview and
    // says what would go; the second click does it. There is no path that
    // evicts without a preview, because the preview is what carries the
    // token the apply is checked against.
    function evictPreview() {
      vaultGet("/mesh/vault/evict/preview?corpus=" + encodeURIComponent(corpus))
        .then(function (res) {
          if (!res.ok) { vaultMsg($("#vault-action-msg"), res.error, "bad"); return; }
          var plan = res.data || {};
          vaultState.plan = plan;
          var owned = plan.owned || {};
          var observed = plan.observed || {};
          var unknown = plan.unknown || {};
          var msg = "Evicting " + corpus + " removes " + fmtInt(owned.count) +
            " owned source(s) and their vectors. " +
            fmtInt(observed.count) + " observed source(s) are NOT touched - the mesh did not write them. " +
            fmtInt(unknown.count) + " untracked source(s) are never deletable. " +
            "Your local originals are not touched.";
          vaultMsg($("#vault-action-msg"), msg, null);
          vaultArm(evictBtn, "evict corpus", {
            armedLabel: "yes, evict " + corpus,
            run: function () { vaultEvict(corpus); }
          });
        });
    }
    function vaultEvict(corpusName) {
      var plan = vaultState.plan;
      if (!plan || !plan.token) return;
      vaultMsg($("#vault-action-msg"), "Evicting…", null);
      apiWrite("/mesh/vault/evict", {
        corpus: corpusName, box: plan.box, token: plan.token, confirm: true
      }).then(function (res) {
        if (!res.ok) { vaultMsg($("#vault-action-msg"), res.error, "bad"); return; }
        var d = res.data || {};
        vaultMsg($("#vault-action-msg"),
          "Evicted " + fmtInt(d.evicted_count) + " source(s) from " +
          corpusName + ". The records are kept, marked removed, so a later " +
          "plan does not bring them back.", null);
        vaultState.plan = null;
        vaultLoadStatus();
        vaultLoadSources();
      });
    }
    evictBtn.addEventListener("click", evictPreview);
    wrap.appendChild(evictBtn);

    // --- load a corpus ---
    //
    // The operator names the corpus and says what is in it. The name is
    // free: it is their label for their own material, and the mesh has
    // no list of names it will accept. The TYPE is a separate choice,
    // because the type is what decides how the passages are shaped -
    // and only the operator knows what they are loading.
    var loadBtn = make("button", "btn btn-primary", "load corpus");
    loadBtn.title = "Load a corpus into the vault. This runs in the background.";
    loadBtn.disabled = true;
    loadBtn.addEventListener("click", function () {
      var bundle = window.prompt(
        "Load which bundle into " + corpus + "?\n\n" +
        "A bundle is a manifest JSON plus the files it names. The load runs " +
        "in the background - a 600-file corpus takes about 45 minutes.",
        "");
      if (!bundle) return;
      // The name. It is not the subject and it is not the box: it is
      // the corpus's own name, and the operator may call it anything.
      var name = window.prompt(
        "What is this corpus called?\n\n" +
        "Any name. It is yours, and it is how the corpus appears " +
        "everywhere else.",
        corpus || "");
      if (name === null) return;
      name = name.trim();
      if (!name) {
        vaultMsg($("#vault-action-msg"), "A corpus needs a name.", "bad");
        return;
      }
      // The type. This is the choice that decides the chunk shape,
      // and it is a pick list rather than a free field because the
      // mesh can only offer the shapes it knows how to produce.
      var type = window.prompt(
        "What kind of material is it?\n\n" +
        vaultTypeHelp(),
        vaultState.corpusType || "general-text");
      if (type === null) return;
      type = type.trim() || "general-text";
      if (!vaultIsKnownType(type)) {
        vaultMsg($("#vault-action-msg"),
          "That is not a content type the mesh knows. " + vaultTypeHelp(),
          "bad");
        return;
      }
      vaultMsg($("#vault-action-msg"), "Starting the load…", null);
      apiWrite("/mesh/vault/load", {
        subject: corpus, corpus: name, bundle: bundle, box: vaultState.box,
        data_type: type
      }).then(function (res) {
        if (!res.ok) { vaultMsg($("#vault-action-msg"), res.error, "bad"); return; }
        var job = res.data || {};
        vaultState.job = job;
        vaultMsg($("#vault-action-msg"),
          "Load started as job " + (job.job_id || "?") + ". It runs in the " +
          "background; the page will keep reporting its progress.", null);
        vaultPollJob(job.job_id);
      });
    });
    wrap.appendChild(loadBtn);

    // --- create subject ---
    var subjBtn = make("button", "btn", "create subject");
    subjBtn.title = "Name a new subject. Any name.";
    subjBtn.addEventListener("click", function () { vaultCreateSubject(); });
    wrap.appendChild(subjBtn);
  }

  function vaultPollJob(jobId) {
    if (!jobId) return;
    vaultGet("/mesh/vault/job/" + encodeURIComponent(jobId)).then(function (res) {
      if (!res.ok) return;
      var job = res.data || {};
      vaultState.job = job;
      vaultMsg($("#vault-action-msg"),
        "Load " + job.job_id + ": " + job.state + " — " +
        fmtInt(job.succeeded) + " landed, " + fmtInt(job.conflicts) +
        " already there, " + fmtInt(job.failed) + " failed, of " +
        fmtInt(job.attempted) + ".", job.state === "failed" ? "bad" : null);
      if (job.state === "running") {
        setTimeout(function () { vaultPollJob(jobId); }, 5000);
      } else {
        vaultLoadStatus();
        vaultLoadSources();
      }
    });
  }

  // --- content types ---
  //
  // A corpus has two separate things the operator gives it: a NAME,
  // which is free, and a TYPE, which is a pick from this list.
  //
  // The type is what decides how the material is cut into passages.
  // The mesh cannot guess it - only the operator knows whether their
  // files are source code, reference pages, or a conversation - so it
  // is asked, every time.
  var VAULT_TYPES = [
    { id: "general-text", label: "General text",
      hint: "prose, notes, articles - chunked by section" },
    { id: "code", label: "Code",
      hint: "source files - chunked per function or class" },
    { id: "reference-docs", label: "Reference / API docs",
      hint: "one entry per chunk, with the path" },
    { id: "records", label: "Structured records",
      hint: "one record per chunk, with its id" },
    { id: "cited-documents", label: "Documents with citations",
      hint: "clause-scoped, with the section number" },
    { id: "conversations", label: "Conversations",
      hint: "one turn per chunk, with the speaker" },
    { id: "custom", label: "Other - my own rules",
      hint: "the general shape, your naming and patterns" }
  ];

  function vaultIsKnownType(value) {
    var v = String(value || "").trim();
    return VAULT_TYPES.some(function (t) { return t.id === v; });
  }

  function vaultTypeLabel(value) {
    var v = String(value || "").trim();
    for (var i = 0; i < VAULT_TYPES.length; i++) {
      if (VAULT_TYPES[i].id === v) return VAULT_TYPES[i].label;
    }
    return v || "general text";
  }

  function vaultTypeHelp() {
    return VAULT_TYPES.map(function (t) {
      return t.id + " - " + t.label + " (" + t.hint + ")";
    }).join("\n");
  }

  function vaultCreateSubject() {
    var nameNode = $("#vault-subject-name");
    var corpusNode = $("#vault-subject-corpus");
    var typeNode = $("#vault-subject-type");
    var boxNode = $("#vault-subject-box");
    var name = nameNode ? nameNode.value.trim() : "";
    var corpus = corpusNode ? corpusNode.value.trim() : "";
    var type = typeNode ? typeNode.value.trim() : "";
    var box = boxNode ? boxNode.value.trim() : "";
    if (!name) {
      vaultMsg($("#vault-subject-msg"), "A subject needs a name.", "bad");
      return;
    }
    if (type && !vaultIsKnownType(type)) {
      vaultMsg($("#vault-subject-msg"),
        "That is not a content type the mesh knows. " + vaultTypeHelp(), "bad");
      return;
    }
    // "corpora" is a list, because a subject may hold several corpora,
    // and each one may have its own type. The singular "corpus" is
    // still accepted by the gateway for older callers.
    var body = { subject: name, box: box };
    if (corpus) {
      body.corpora = [{ name: corpus, type: type || "general-text" }];
    }
    apiWrite("/mesh/vault/subject", body).then(function (res) {
      if (!res.ok) { vaultMsg($("#vault-subject-msg"), res.error, "bad"); return; }
      vaultMsg($("#vault-subject-msg"), "Subject “" + name + "” created.", null);
      if (nameNode) nameNode.value = "";
      if (corpusNode) corpusNode.value = "";
      if (boxNode) boxNode.value = "";
      vaultLoadStatus();
    });
  }

  function vaultAsk() {
    var q = $("#vault-ask-q");
    var question = q ? q.value.trim() : "";
    if (!question) return;
    var url = "/mesh/vault/attribute?question=" + encodeURIComponent(question);
    if (vaultState.corpus) url += "&corpus=" + encodeURIComponent(vaultState.corpus);
    var empty = $("#vault-attrib-empty");
    vaultGet(url).then(function (res) {
      var wrap = $("#vault-attrib");
      if (!wrap) return;
      wrap.textContent = "";
      if (!res.ok) {
        if (empty) { empty.hidden = false; empty.textContent = res.error; }
        return;
      }
      var data = res.data || {};
      var rows = data.attribution || [];
      if (!rows.length) {
        if (empty) { empty.hidden = false; empty.textContent = "Nothing matched that question."; }
        return;
      }
      if (empty) empty.hidden = true;
      rows.forEach(function (r) {
        var row = make("div", "vault-inv-row");
        row.appendChild(make("span", "vault-inv-name", r.source || "—"));
        row.appendChild(make("span", "badge " + (r.tracked ? "ok" : "warn"),
                             r.tracked ? "tracked" : "unattributed"));
        row.appendChild(make("span", "vault-inv-pub", r.publisher || "—"));
        row.appendChild(make("span", "vault-inv-date", r.published_at || "—"));
        row.appendChild(make("span", "vault-inv-score",
                             r.semantic_score === null || r.semantic_score === undefined
                               ? "—" : Number(r.semantic_score).toFixed(3)));
        wrap.appendChild(row);
      });
    });
  }

  function wireVaults() {
    // Fill the content-type picker. It is built from the same list the
    // load dialog uses, so there is one answer to "what kinds are
    // there" and not two that can drift apart.
    var typeSel = $("#vault-subject-type");
    if (typeSel && !typeSel.options.length) {
      VAULT_TYPES.forEach(function (t) {
        var opt = document.createElement("option");
        opt.value = t.id;
        opt.textContent = t.label;
        opt.title = t.hint;
        typeSel.appendChild(opt);
      });
      typeSel.value = "general-text";
    }
    var sel = $("#vault-inventory-corpus");
    if (sel) {
      sel.addEventListener("change", function () {
        var c = vaultState.corpora.filter(function (x) { return x.corpus === sel.value; })[0];
        vaultSelectCorpus(sel.value, c ? c.box : "");
      });
    }
    var create = $("#vault-subject-create");
    if (create) create.addEventListener("click", function () { vaultCreateSubject(); });
    var go = $("#vault-ask-go");
    if (go) go.addEventListener("click", function () { vaultAsk(); });
    var guide = $("#vault-guide-btn");
    if (guide) guide.addEventListener("click", function () { openVaultGuide(guide); });
    var scan = $("#vault-scan-btn");
    if (scan) scan.addEventListener("click", function () { vaultScan(); });
    var catalog = $("#vault-catalog-btn");
    if (catalog) catalog.addEventListener("click", function () { vaultCatalog(); });
    var prev = $("#vault-inv-prev");
    if (prev) {
      prev.addEventListener("click", function () {
        vaultState.offset = Math.max(0, vaultState.offset - vaultState.limit);
        vaultLoadSources();
      });
    }
    var next = $("#vault-inv-next");
    if (next) {
      next.addEventListener("click", function () {
        if (vaultState.offset + vaultState.limit < vaultState.total) {
          vaultState.offset += vaultState.limit;
          vaultLoadSources();
        }
      });
    }
    var loaded = false;
    return {
      // The tab is loaded the first time it is opened, so the gateway is
      // not asked for the vault on every page refresh.
      show: function () {
        if (loaded) return;
        loaded = true;
        vaultLoadStatus();
        vaultCapacity();
      }
    };
  }

  /* ------------------------------------------------------------- settings -- */

  var settingsState = null;
  var upgradeStatusState = null;
  var upgradeCheckState = null;
  var upgradeApplyState = null;
  var editingTargetId = null;
  var isAddingTarget = false;

  function loadSettings() {
    var headers = authHeaders();
    // Local-only status read: never contacts PyPI.
    fetch(API_BASE + "/mesh/upgrade/status", { headers: headers })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (snap) {
        if (snap && snap.ok) {
          upgradeStatusState = snap;
          if (snap.current_version) setText($("#app-version"), "v" + snap.current_version);
          renderSettings();
        }
      })
      .catch(function () {});
    return fetch(API_BASE + "/mesh/config", { headers: headers })
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      })
      .then(function (data) {
        settingsState = data || {};
        renderSettings();
      })
      .catch(function () {
        if (state.data && !settingsState) {
          settingsState = {
            targets: state.data.config_targets || {},
            policy: state.data.policy || {},
            auto_restore: state.data.auto_restore !== undefined ? state.data.auto_restore : true
          };
        }
        renderSettings();
      });
  }

  function renderSettings() {
    var root = $("#settings-body");
    if (!root) return;
    root.textContent = "";

    var cfg = settingsState || {};
    var targets = cfg.targets || (state.data && state.data.config_targets) || {};
    var policy = cfg.policy || (state.data && state.data.policy) || {};
    var autoRestore = cfg.auto_restore !== undefined
      ? cfg.auto_restore
      : (state.data && state.data.auto_restore !== undefined ? state.data.auto_restore : true);

    // --- Card 1: Startup Auto-Restore ---
    var arCard = make("div", "card settings-card");
    var arHead = make("div", "settings-card-head");
    var arTitleGroup = make("div", "settings-title-group");
    arTitleGroup.appendChild(make("h3", "", "Startup Auto-Restore"));
    var arHelp = makeCardInfoButton("auto_restore");
    if (arHelp) arTitleGroup.appendChild(arHelp);
    arHead.appendChild(arTitleGroup);
    arCard.appendChild(arHead);

    var arBody = make("div", "settings-card-body");
    var arRow = make("div", "settings-row");
    arRow.appendChild(make("span", "settings-label", "Restore resident models on gateway startup:"));
    var arBadge = make("span", "badge " + (autoRestore ? "act-idle" : "act-busy"), autoRestore ? "Enabled" : "Disabled");
    arRow.appendChild(arBadge);

    var arBtn = make("button", "btn", autoRestore ? "Turn Off" : "Turn On");
    arBtn.type = "button";
    var arMsg = make("span", "settings-msg");
    arBtn.addEventListener("click", function () {
      arBtn.disabled = true;
      setText(arMsg, "Saving…");
      apiWrite("/mesh/config/auto_restore", { enabled: !autoRestore }).then(function (res) {
        arBtn.disabled = false;
        if (res.ok) {
          setText(arMsg, "Saved");
          loadSettings();
          pollNow();
        } else {
          setText(arMsg, res.error || "Failed");
        }
      });
    });
    arRow.appendChild(arBtn);
    arRow.appendChild(arMsg);
    arBody.appendChild(arRow);
    arCard.appendChild(arBody);
    root.appendChild(arCard);

    // --- Card 2: Cloud Fallback ---
    var fbCard = make("div", "card settings-card");
    var fbHead = make("div", "settings-card-head");
    var fbTitleGroup = make("div", "settings-title-group");
    fbTitleGroup.appendChild(make("h3", "", "Cloud Fallback"));
    var fbHelp = makeCardInfoButton("cloud_fallback");
    if (fbHelp) fbTitleGroup.appendChild(fbHelp);
    fbHead.appendChild(fbTitleGroup);
    fbCard.appendChild(fbHead);

    var fbBody = make("div", "settings-card-body");
    var fbDesc = make("p", "hint", "Prompts will remain strictly local unless a cloud secondary is selected. When a cloud secondary is active, requests only leave local resources on upstream HTTP 429 (rate limited). Pinned requests and intent placements never fall back to cloud.");
    fbBody.appendChild(fbDesc);

    var fbRow = make("div", "settings-row");
    fbRow.appendChild(make("span", "settings-label", "Secondary Fallback Provider:"));

    var chatSec = ((policy.chat && policy.chat.secondary) || "").trim();
    var currentTarget = "none";
    if (chatSec && chatSec.toLowerCase() !== "none") {
      if (chatSec.indexOf("openrouter") !== -1) currentTarget = "openrouter";
      else if (chatSec.indexOf("minimax") !== -1) currentTarget = "minimax";
      else currentTarget = "other";
    }

    var fbBadge = make("span", "badge " + (currentTarget === "none" ? "act-idle" : "act-busy"),
      currentTarget === "none" ? "None (Strictly Local)" :
      currentTarget === "openrouter" ? "OpenRouter (Gemini)" :
      currentTarget === "minimax" ? "MiniMax (M3.1)" : chatSec);
    fbRow.appendChild(fbBadge);

    var fbGroup = make("div", "fb-group");
    var targetsList = [
      { id: "none", label: "None (Local Only)" },
      { id: "openrouter", label: "OpenRouter" },
      { id: "minimax", label: "MiniMax" }
    ];

    var fbStatus = make("span", "settings-msg");

    targetsList.forEach(function (item) {
      var btn = make("button", "btn fb-btn" + (currentTarget === item.id ? " active" : ""), item.label);
      btn.type = "button";
      btn.addEventListener("click", function () {
        btn.disabled = true;
        setText(fbStatus, "Setting fallback to " + item.label + "…");
        apiWrite("/mesh/fallback", { target: item.id }).then(function (res) {
          btn.disabled = false;
          if (res.ok) {
            setText(fbStatus, "Saved");
            loadSettings();
            pollNow();
          } else {
            setText(fbStatus, res.error || "Failed");
          }
        }).catch(function (err) {
          btn.disabled = false;
          setText(fbStatus, "Error: " + describeError(err));
        });
      });
      fbGroup.appendChild(btn);
    });

    fbRow.appendChild(fbGroup);
    fbRow.appendChild(fbStatus);
    fbBody.appendChild(fbRow);
    fbCard.appendChild(fbBody);
    root.appendChild(fbCard);

    // --- Card 3: Inference Targets ---
    var tgtCard = make("div", "card settings-card");
    var tgtHead = make("div", "settings-card-head");
    var tgtTitleGroup = make("div", "settings-title-group");
    var targetIds = Object.keys(targets);
    tgtTitleGroup.appendChild(make("h3", "", "Inference Targets (" + targetIds.length + ")"));
    var tgtHelp = makeCardInfoButton("targets");
    if (tgtHelp) tgtTitleGroup.appendChild(tgtHelp);
    tgtHead.appendChild(tgtTitleGroup);

    var addBtn = make("button", "btn", "+ Add Target");
    addBtn.type = "button";
    addBtn.addEventListener("click", function () {
      isAddingTarget = true;
      editingTargetId = null;
      renderSettings();
      var formEl = $("#settings-target-form");
      if (formEl) formEl.scrollIntoView({ behavior: "smooth" });
    });
    tgtHead.appendChild(addBtn);
    tgtCard.appendChild(tgtHead);

    var tgtBody = make("div", "settings-card-body");

    // If adding or editing, display form
    if (isAddingTarget || editingTargetId) {
      var formBox = make("div", "settings-form-box");
      formBox.id = "settings-target-form";
      var formTitle = make("h4", "", isAddingTarget ? "Add New Target" : "Edit Target: " + editingTargetId);
      formBox.appendChild(formTitle);

      var curSpec = (!isAddingTarget && editingTargetId && targets[editingTargetId]) || {};

      var fIdBox = make("div", "settings-form-row");
      fIdBox.appendChild(make("label", "settings-form-label", "Target ID:"));
      var fIdInput = make("input", "input-control");
      fIdInput.type = "text";
      fIdInput.value = isAddingTarget ? "" : editingTargetId;
      if (!isAddingTarget) fIdInput.disabled = true;
      fIdBox.appendChild(fIdInput);
      formBox.appendChild(fIdBox);

      var fKindBox = make("div", "settings-form-row");
      fKindBox.appendChild(make("label", "settings-form-label", "Kind:"));
      var fKindSel = make("select", "input-control");
      ["openai", "tiiny", "anthropic"].forEach(function (k) {
        var opt = make("option", "", k);
        opt.value = k;
        if ((curSpec.kind || "openai") === k) opt.selected = true;
        fKindSel.appendChild(opt);
      });
      fKindBox.appendChild(fKindSel);
      formBox.appendChild(fKindBox);

      var fUrlBox = make("div", "settings-form-row");
      fUrlBox.appendChild(make("label", "settings-form-label", "Base URL:"));
      var fUrlInput = make("input", "input-control");
      fUrlInput.type = "text";
      fUrlInput.value = curSpec.base_url || "";
      fUrlInput.placeholder = "http://127.0.0.1:8000/v1";
      fUrlBox.appendChild(fUrlInput);
      formBox.appendChild(fUrlBox);

      var fAdminBox = make("div", "settings-form-row");
      fAdminBox.appendChild(make("label", "settings-form-label", "Admin URL (Tiiny):"));
      var fAdminInput = make("input", "input-control");
      fAdminInput.type = "text";
      fAdminInput.value = curSpec.admin_url || "";
      fAdminInput.placeholder = "http://... (for appliances)";
      fAdminBox.appendChild(fAdminInput);
      formBox.appendChild(fAdminBox);

      var fKeyBox = make("div", "settings-form-row");
      fKeyBox.appendChild(make("label", "settings-form-label", "Key Env Var:"));
      var fKeyInput = make("input", "input-control");
      fKeyInput.type = "text";
      fKeyInput.value = curSpec.key_env || "";
      fKeyInput.placeholder = "ENV_VAR_NAME";
      fKeyBox.appendChild(fKeyInput);
      formBox.appendChild(fKeyBox);

      var fPrioBox = make("div", "settings-form-row");
      fPrioBox.appendChild(make("label", "settings-form-label", "Priority:"));
      var fPrioInput = make("input", "input-control");
      fPrioInput.type = "number";
      fPrioInput.value = curSpec.priority !== undefined ? curSpec.priority : 20;
      fPrioBox.appendChild(fPrioInput);
      formBox.appendChild(fPrioBox);

      var formBtns = make("div", "settings-form-actions");
      var fSaveBtn = make("button", "btn", "Save Target");
      fSaveBtn.type = "button";
      var fCancelBtn = make("button", "btn", "Cancel");
      fCancelBtn.type = "button";
      var fStatus = make("span", "settings-msg");

      fCancelBtn.addEventListener("click", function () {
        isAddingTarget = false;
        editingTargetId = null;
        renderSettings();
      });

      fSaveBtn.addEventListener("click", function () {
        var tid = fIdInput.value.trim();
        var base = fUrlInput.value.trim();
        if (!tid) {
          setText(fStatus, "Target ID is required");
          return;
        }
        if (!base) {
          setText(fStatus, "Base URL is required");
          return;
        }
        var spec = {
          kind: fKindSel.value,
          base_url: base,
          priority: parseInt(fPrioInput.value, 10) || 20
        };
        var adm = fAdminInput.value.trim();
        if (adm) spec.admin_url = adm;
        var kenv = fKeyInput.value.trim();
        if (kenv) spec.key_env = kenv;
        if (curSpec.capabilities) spec.capabilities = curSpec.capabilities;
        if (curSpec.keep_resident) spec.keep_resident = curSpec.keep_resident;
        if (curSpec.note) spec.note = curSpec.note;

        fSaveBtn.disabled = true;
        setText(fStatus, "Saving…");
        apiWrite("/mesh/config/target/upsert", { target: tid, spec: spec }).then(function (res) {
          fSaveBtn.disabled = false;
          if (res.ok) {
            isAddingTarget = false;
            editingTargetId = null;
            loadSettings();
            pollNow();
          } else {
            setText(fStatus, res.error || "Failed to save target");
          }
        });
      });

      formBtns.appendChild(fSaveBtn);
      formBtns.appendChild(fCancelBtn);
      formBtns.appendChild(fStatus);
      formBox.appendChild(formBtns);
      tgtBody.appendChild(formBox);
    }

    // Target list
    var tgtList = make("div", "settings-targets-list");
    if (!targetIds.length) {
      tgtList.appendChild(make("div", "empty", "No targets configured in estate."));
    } else {
      targetIds.forEach(function (tid) {
        var spec = targets[tid] || {};
        var isEnabled = spec.enabled !== false;

        var row = make("div", "settings-target-row");
        var top = make("div", "settings-target-top");
        top.appendChild(make("strong", "settings-target-id", tid));
        top.appendChild(make("span", "mb-badge ty", spec.kind || "openai"));
        top.appendChild(make("span", "mb-badge meta", "P: " + (spec.priority !== undefined ? spec.priority : "—")));
        top.appendChild(make("span", "badge " + (isEnabled ? "act-idle" : "act-busy"), isEnabled ? "Enabled" : "Disabled"));

        var actions = make("div", "settings-target-actions");
        var enBtn = make("button", "btn", isEnabled ? "Disable" : "Enable");
        enBtn.type = "button";
        enBtn.addEventListener("click", function () {
          enBtn.disabled = true;
          apiWrite("/mesh/config/target/enable", { target: tid, enabled: !isEnabled }).then(function (res) {
            enBtn.disabled = false;
            if (res.ok) {
              loadSettings();
              pollNow();
            } else {
              window.alert("Failed: " + (res.error || res.status));
            }
          });
        });
        actions.appendChild(enBtn);

        var edBtn = make("button", "btn", "Edit");
        edBtn.type = "button";
        edBtn.addEventListener("click", function () {
          editingTargetId = tid;
          isAddingTarget = false;
          renderSettings();
          var formEl = $("#settings-target-form");
          if (formEl) formEl.scrollIntoView({ behavior: "smooth" });
        });
        actions.appendChild(edBtn);

        var rmBtn = make("button", "btn btn-stop", "Remove");
        rmBtn.type = "button";
        rmBtn.addEventListener("click", function () {
          if (window.confirm("Remove target \"" + tid + "\" from configuration?")) {
            rmBtn.disabled = true;
            apiWrite("/mesh/config/target/remove", { target: tid }).then(function (res) {
              rmBtn.disabled = false;
              if (res.ok) {
                if (editingTargetId === tid) editingTargetId = null;
                loadSettings();
                pollNow();
              } else {
                window.alert("Failed to remove: " + (res.error || res.status));
              }
            });
          }
        });
        actions.appendChild(rmBtn);
        top.appendChild(actions);
        row.appendChild(top);

        var meta = [];
        if (spec.base_url) meta.push("URL: " + spec.base_url);
        if (spec.admin_url) meta.push("Admin: " + spec.admin_url);
        if (spec.key_env) meta.push("Key: " + spec.key_env);
        if (meta.length) {
          row.appendChild(make("div", "settings-target-meta", meta.join(" · ")));
        }
        tgtList.appendChild(row);
      });
    }

    tgtBody.appendChild(tgtList);
    tgtCard.appendChild(tgtBody);
    root.appendChild(tgtCard);

    // --- Card 4: System & Upgrade ---
    var upgCard = make("div", "card settings-card");
    upgCard.id = "settings-upgrade-card";
    var upgHead = make("div", "settings-card-head");
    var upgTitleGroup = make("div", "settings-title-group");
    upgTitleGroup.appendChild(make("h3", "", "System & Upgrade"));
    var upgHelp = makeCardInfoButton("system_upgrade");
    if (upgHelp) upgTitleGroup.appendChild(upgHelp);
    upgHead.appendChild(upgTitleGroup);
    upgCard.appendChild(upgHead);

    var upgBody = make("div", "settings-card-body");
    var upgSnap = upgradeStatusState || {};
    var runningVer = upgSnap.current_version || (state.data && state.data.version) || "—";
    var gwMode = upgSnap.gateway_mode || "unknown";
    var instMethod = upgSnap.install_method || "unknown";
    var busyInfo = upgSnap.busy || { allowed: true, active: [] };

    var upgRow = make("div", "settings-row");
    upgRow.appendChild(make("span", "settings-label", "Running version:"));
    var verBadge = make("span", "badge act-idle mono", "v" + runningVer);
    verBadge.id = "settings-running-version";
    upgRow.appendChild(verBadge);

    var modeLabel = gwMode === "package"
      ? ("package (" + instMethod + ")")
      : gwMode === "deployed"
        ? "deployed copy (exact command)"
        : "manual / standalone";
    upgRow.appendChild(make("span", "badge", modeLabel));

    var busyBadge = make("span", "badge " + (busyInfo.allowed ? "act-idle" : "act-busy"),
      busyInfo.allowed ? "Idle (ready)" : ("Busy (" + (busyInfo.active || []).length + " active)"));
    upgRow.appendChild(busyBadge);

    var checkBtn = make("button", "btn", "Check for updates");
    checkBtn.type = "button";
    checkBtn.id = "upgrade-check-btn";
    var upgMsg = make("span", "settings-msg");
    upgMsg.id = "upgrade-status-msg";
    checkBtn.addEventListener("click", function () {
      checkBtn.disabled = true;
      setText(upgMsg, "Checking PyPI…");
      upgradeApplyState = null;
      apiWrite("/mesh/upgrade/check", {}).then(function (res) {
        checkBtn.disabled = false;
        if (res.ok && res.data) {
          upgradeCheckState = res.data;
          setText(upgMsg, "");
          renderSettings();
        } else {
          setText(upgMsg, res.error || ("HTTP " + res.status));
        }
      }).catch(function (err) {
        checkBtn.disabled = false;
        setText(upgMsg, "Check failed: " + describeError(err));
      });
    });
    upgRow.appendChild(checkBtn);
    upgRow.appendChild(upgMsg);
    upgBody.appendChild(upgRow);

    upgBody.appendChild(make("p", "hint",
      "User-initiated only. Checking queries PyPI for the latest version with no telemetry, no auto-upgrade, and no background polling."));

    if (!busyInfo.allowed && busyInfo.active && busyInfo.active.length) {
      var busyBox = make("div", "upgrade-panel err");
      busyBox.appendChild(make("strong", "", busyInfo.refuse_msg || "Upgrade refused while active work is in progress."));
      var bList = make("ul", "");
      busyInfo.active.forEach(function (item) {
        bList.appendChild(make("li", "", item));
      });
      busyBox.appendChild(bList);
      upgBody.appendChild(busyBox);
    }

    if (upgradeCheckState) {
      var chk = upgradeCheckState;
      var chkBox = make("div", "upgrade-panel" + (chk.available ? "" : " ok"));
      chkBox.id = "upgrade-check-result";
      chkBox.appendChild(make("strong", "", chk.message || "Update check complete."));

      var rn = chk.release_notes || {};
      var rnRow = make("div", "settings-row");
      rnRow.appendChild(make("span", "settings-label", "Release notes:"));
      if (rn.verified && rn.url) {
        var lnk = make("a", "upgrade-link", "View release notes for " + (chk.latest || ""));
        lnk.href = rn.url;
        lnk.target = "_blank";
        lnk.rel = "noopener noreferrer";
        rnRow.appendChild(lnk);
      } else {
        rnRow.appendChild(make("span", "hint", rn.note || "No verified release notes found for this version."));
      }
      chkBox.appendChild(rnRow);

      if (chk.available && chk.latest) {
        if (chk.rollback_preview) {
          chkBox.appendChild(make("span", "settings-label", "Rollback plan (recorded before upgrading):"));
          chkBox.appendChild(make("pre", "upgrade-code", chk.rollback_preview));
        }
        var actRow = make("div", "settings-row");
        var applyBtn = make("button", "btn",
          chk.can_self_upgrade
            ? ("Upgrade to " + chk.latest)
            : ("Back up metadata & show upgrade command for " + chk.latest));
        applyBtn.type = "button";
        applyBtn.id = "upgrade-apply-btn";
        var applyMsg = make("span", "settings-msg");
        applyBtn.addEventListener("click", function () {
          var promptText = chk.can_self_upgrade
            ? ("Back up local metadata, upgrade Uncommon Agency from " + chk.current + " to " + chk.latest + ", and restart the gateway?")
            : ("Back up local metadata and prepare the exact pinned upgrade command for " + chk.latest + "?");
          if (!window.confirm(promptText)) return;
          applyBtn.disabled = true;
          setText(applyMsg, "Running backup & upgrade…");
          apiWrite("/mesh/upgrade/apply", { target: chk.latest, confirm: true }).then(function (res) {
            applyBtn.disabled = false;
            upgradeApplyState = (res.data && typeof res.data === "object")
              ? res.data
              : { ok: false, error: res.error || ("HTTP " + res.status) };
            renderSettings();
          }).catch(function (err) {
            applyBtn.disabled = false;
            upgradeApplyState = { ok: false, error: "Upgrade request failed: " + describeError(err) };
            renderSettings();
          });
        });
        actRow.appendChild(applyBtn);
        actRow.appendChild(applyMsg);
        chkBox.appendChild(actRow);
      }
      upgBody.appendChild(chkBox);
    }

    if (upgradeApplyState) {
      var ap = upgradeApplyState;
      var apBox = make("div", "upgrade-panel " + (ap.ok ? "ok" : "err"));
      apBox.id = "upgrade-apply-result";
      apBox.appendChild(make("strong", "", ap.ok ? (ap.message || "Upgrade step complete.") : (ap.error || "Upgrade failed.")));
      if (ap.active && ap.active.length) {
        var ul = make("ul", "");
        ap.active.forEach(function (item) { ul.appendChild(make("li", "", item)); });
        apBox.appendChild(ul);
      }
      if (ap.backup && ap.backup.backup_path) {
        apBox.appendChild(make("div", "hint",
          "Metadata backup (" + (ap.backup.files_count || 0) + " items): " + ap.backup.backup_path));
      }
      if (ap.command) {
        apBox.appendChild(make("span", "settings-label", "Exact pinned upgrade command:"));
        apBox.appendChild(make("pre", "upgrade-code", ap.command));
      }
      if (ap.restart_step) {
        apBox.appendChild(make("span", "settings-label", "Next step (restart gateway so new code serves):"));
        apBox.appendChild(make("pre", "upgrade-code", ap.restart_step));
      }
      if (ap.running_version) {
        apBox.appendChild(make("div", "hint", "Verified running gateway version: v" + ap.running_version));
      }
      if (ap.rollback) {
        apBox.appendChild(make("span", "settings-label", "Rollback instructions:"));
        apBox.appendChild(make("pre", "upgrade-code", ap.rollback));
      }
      upgBody.appendChild(apBox);
    }

    upgCard.appendChild(upgBody);
    root.appendChild(upgCard);
  }

  function boot() {
    var html = document.documentElement;

    // Embedded or standalone? The Hermes preview frame injects --foreground.
    var embedded = isEmbedded();
    html.classList.toggle("embedded", embedded);
    html.classList.toggle("standalone", !embedded);

    // A key handed over in the URL is taken once and scrubbed from the
    // address bar, so a first visit can start editing right away.
    var urlKey = takeKeyFromUrl();

    var detected = detectMode();
    applyMode(detected.mode, detected.source);

    setText($("#api-endpoint"), API_BASE + "/mesh/ui");

    buildThemeControl();
    // The vault loader is registered before the tabs are built, because
    // building the tabs restores the remembered one, and opening the
    // Vaults tab is what starts its load.
    vaultTab = wireVaults();
    buildTabs();
  buildWeekNav();
    initResvAgentField();

    // The appearance, background image, and gateway key section lives in the Settings tab.
    var settingsPanel = $("#panel-settings");
    if (settingsPanel) {
      settingsPanel.appendChild(buildAppearance());
    } else {
      var overviewPanel = $("#panel-overview");
      if (overviewPanel) {
        overviewPanel.appendChild(buildAppearance());
      } else {
        var main = $("main");
        if (main) main.appendChild(buildAppearance());
      }
    }
    // Sync all theme controls (header + Appearance Theme card) to stored choice.
    updateThemeControl();

    // The Appearance section is built here, so the help buttons go in
    // after it exists - otherwise it is the one section without one.
    injectHelpButtons();
    // The two description buttons in the Tiiny tab are in the static
    // markup, so they are wired once here.
    wireDescriptionButtons();

    var retry = $("#retry");
    if (retry) {
      retry.addEventListener("click", function () {
        fetchMesh();
      });
    }

    var refresh = $("#refresh");
    if (refresh) {
      refresh.addEventListener("click", function () {
        fetchMesh();
      });
    }

    var sRefresh = $("#settings-refresh");
    if (sRefresh) {
      sRefresh.addEventListener("click", function () {
        loadSettings();
      });
    }

    tickClock();
    setInterval(tickClock, 1000);
    setConnection("wait");
    fetchMesh();
    // The activity panel polls on its own clock - it is a different
    // question at a different rate.
    fetchActivity();
    fetchStorage();

    if (urlKey) {
      setApStatus("Key taken from the address bar and kept in this browser.", "ok");
    }

    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) {
        clearTimeout(pollTimer);
        fetchMesh();
      }
    });

    // The frame may inject its variables a moment after we booted; re-check.
    setTimeout(function () {
      var nowEmbedded = isEmbedded();
      if (nowEmbedded !== embedded) {
        html.classList.toggle("embedded", nowEmbedded);
        html.classList.toggle("standalone", !nowEmbedded);
        var d = detectMode();
        applyMode(d.mode, d.source);
      }
    }, 400);

    window.addEventListener("load", function () {
      var nowEmbedded = isEmbedded();
      if (nowEmbedded !== embedded) {
        html.classList.toggle("embedded", nowEmbedded);
        html.classList.toggle("standalone", !nowEmbedded);
        var d = detectMode();
        applyMode(d.mode, d.source);
      }
    });

    // The OS preference is the default only; an explicit choice wins.
    // "system" is an explicit choice too, but it means "follow the OS" -
    // so a change in the OS still moves the page.
    try {
      var mq = window.matchMedia("(prefers-color-scheme: dark)");
      var onChange = function () {
        var stored = readStoredTheme();
        if (!stored || stored === "system") {
          var d = detectMode();
          applyMode(d.mode, d.source);
        }
      };
      if (mq.addEventListener) mq.addEventListener("change", onChange);
      else if (mq.addListener) mq.addListener(onChange);
    } catch (e) {
      /* no matchMedia - fine */
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  // Agents management tab — a list of every agent registered against the
  // mesh, what each may do, what each has used, and a way to withdraw
  // access.  Every request carries authHeaders() so it never leaks
  // silently on network-bound gateways.
  //
  // GET  /mesh/agents — returns an array of agent records.  Each record
  //   has: id, display_name, owner, created, last_seen, scopes
  //   (any of "route", "read", "reserve", "admin"), revoked (boolean),
  //   and usage (requests, tokens, and a breakdown by model).
  //
  // POST /mesh/agents/<id>/revoke — withdraws access.  The agent's key
  //   stops working on its next request.

  /* --------------------------------------------------------------- agents -- */

  // The tab's data holder; null until the first load.
  var agentsData = null;

  // Called once on first tab-open.  Fetches the agent list.
  function fetchAgents() {
    return fetch(API_BASE + "/mesh/agents", authHeaders())
      .then(function (res) {
        if (res.status === 404) {
          // The route is not on this gateway yet.  That is a fact about
          // the gateway, not a failure of the panel, and it must not take
          // the dashboard down with it: the tab says what is missing and
          // the rest of the panel carries on.
          return { __routeMissing: true };
        }
        if (!res.ok) {
          return res.text().then(function (t) {
            throw new Error(res.status + ": " + t);
          });
        }
        return res.json();
      })
      .then(function (data) {
        var grid = document.getElementById("agents-grid");
        var empty = document.getElementById("agents-empty");
        if (data && data.__routeMissing) {
          agentsData = [];
          if (grid) grid.innerHTML = "";
          if (empty) {
            empty.hidden = false;
            empty.textContent =
              "This gateway has no /mesh/agents route - the agent registry is not deployed here.";
          }
          return;
        }
        agentsData = data;
        renderAgents();
      })
      .catch(function (err) {
        // The same rule for any other failure: the Agents tab reports it,
        // the dashboard does not go down with it.
        var empty = document.getElementById("agents-empty");
        if (empty) {
          empty.hidden = false;
          empty.textContent = "The agent registry could not be read: " + describeError(err);
        }
      });
  }

  // Revoke a single agent.  Uses confirm() for a quick safety net,
  // then POST /mesh/agents/<id>/revoke with auth.
  function revokeAgent(id) {
    // Safety net: the operation is irreversible on the agent's next call.
    if (!confirm("Revoke this agent?  Its key will stop working on the next request.")) {
      return;
    }

    var card = document.getElementById("agent-card-" + id);
    if (!card) return;

    // Show a spinner on the status line.
    var status = card.querySelector(".agent-status");
    if (status) {
      status.className = "agent-status spinning";
      status.textContent = "revoking…";
    }

    return fetch(
      API_BASE + "/mesh/agents/" + encodeURIComponent(id) + "/revoke",
      {
        method: "POST",
        headers: authHeaders(),
      }
    )
      .then(function (res) {
        if (!res.ok) {
          return res.text().then(function (t) {
            throw new Error(res.status + ": " + t);
          });
        }
        // Reload the whole list so the UI stays consistent with the
        // gateway's view of the world (the revoke endpoint may not
        // return the updated record).
        return fetchAgents();
      })
      .catch(function (err) {
        if (status) {
          status.className = "agent-status err";
          status.textContent = "revoke failed: " + describeError(err);
          status.textContent = "revoke failed";
          status.title = describeError(err);
        }
      });
  }

  // Render the agents tab from agentsData.  Handles empty and error
  // states gracefully.
  function renderAgents() {
    var grid = document.getElementById("agents-grid");
    var empty = document.getElementById("agents-empty");

    if (!grid) return; // tab panel hasn't been added to the DOM yet.

    if (!agentsData || !Array.isArray(agentsData) || agentsData.length === 0) {
      grid.innerHTML = "";
      if (empty) empty.hidden = false;
      return;
    }

    // Only show the first non-revoked agent's model breakdown if the
    // user clicks on it; keep the rest collapsed to avoid a wall of
    // per-model detail.  Actually, let's show usage but collapse
    // model breakdown behind a click (the Week tab expands it on the
    // whole row; we do the same here).
    var html = "";
    agentsData.forEach(function (agent) {
      html += renderAgentCard(agent);
    });
    grid.innerHTML = html;
    if (empty) empty.hidden = true;

    // Wire up the per-agent expand/collapse for model breakdowns.
    grid.querySelectorAll(".agent-model-toggle").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var detail = btn.parentElement.querySelector(".agent-model-detail");
        if (!detail) return;
        var hidden = detail.getAttribute("hidden") !== null;
        if (hidden) {
          detail.removeAttribute("hidden");
          btn.textContent = "hide details";
        } else {
          detail.setAttribute("hidden", "");
          btn.textContent = "show model breakdown";
        }
      });
    });

    // Wire up the revoke buttons.
    grid.querySelectorAll(".agent-revoke-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var id = btn.getAttribute("data-id");
        if (id) revokeAgent(id);
      });
    });
  }

  // Build the HTML for a single agent card.
  function renderAgentCard(agent) {
    var id = agent.id || "";
    var name = agent.display_name || agent.label || id.substring(0, 12);
    var owner = agent.owner || "";
    var lastSeen = agent.last_seen || "";
    var scopes = agent.scopes || [];
    var revoked = agent.revoked === true;
    var usage = agent.usage || {};
    var requests = usage.requests || 0;
    var tokens = usage.tokens || 0;
    var breakdown = usage.breakdown || {};

    // Format last_seen for readability.
    var lastSeenText = "";
    if (lastSeen) {
      // The gateway sends a date string; display it as-is if it looks
      // like ISO, otherwise show the raw value.
      try {
        var d = new Date(lastSeen);
        if (!isNaN(d.getTime())) {
          lastSeenText = d.toLocaleDateString() + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
        } else {
          lastSeenText = lastSeen;
        }
      } catch (e) {
        lastSeenText = lastSeen;
      }
    }

    // Scopes as chips.
    var scopeHtml = "";
    if (scopes.length > 0) {
      scopeHtml = '<div class="agent-scopes">';
      scopes.forEach(function (s) {
        scopeHtml += '<span class="agent-scope">' + s + "</span>";
      });
      scopeHtml += "</div>";
    }

    // Usage stats.
    var usageHtml = "";
    if (requests > 0 || tokens > 0 || Object.keys(breakdown).length > 0) {
      usageHtml = '<div class="agent-usage">';
      usageHtml += '<div class="agent-usage-header">Usage</div>';
      usageHtml += '<div class="agent-usage-stats">';
      if (requests > 0) {
        usageHtml += '<span class="agent-stat-k">requests</span><span class="agent-stat-v">' + requests + "</span> ";
      }
      if (tokens > 0) {
        usageHtml += '<span class="agent-stat-k">tokens</span><span class="agent-stat-v">' + tokens + "</span>";
      }
      usageHtml += "</div>";

      // Model breakdown (collapsible).
      var hasBreakdown = Object.keys(breakdown).length > 0;
      if (hasBreakdown) {
        usageHtml += '<div class="agent-model-toggle"><button type="button" class="btn" style="font-size:var(--tm-step--2);padding:2px 8px;">show model breakdown</button></div>';
        usageHtml += '<div class="agent-model-detail" hidden><div class="agent-model-list">';
        Object.keys(breakdown).sort().forEach(function (model) {
          var info = breakdown[model];
          var modelText = model;
          if (typeof info === "object") {
            var modelReqs = info.requests || 0;
            var modelTokens = info.tokens || 0;
            modelText = model + " (" + modelReqs + " req, " + modelTokens + " tok)";
          }
          usageHtml += '<span class="agent-model-chip">' + modelText + "</span>";
        });
        usageHtml += "</div></div>";
      }
      usageHtml += "</div>";
    }

    // Revoke button (only for non-revoked agents).
    var actionsHtml = "";
    if (!revoked) {
      actionsHtml = '<div class="agent-actions">';
      actionsHtml += '<button type="button" class="btn btn-primary agent-revoke-btn" data-id="' + id + '">revoke</button>';
      actionsHtml += '<span class="agent-status">&nbsp;</span>';
      actionsHtml += "</div>";
    }

    // Build the card HTML.
    var cardClass = "agent-card" + (revoked ? " revoked" : "");
    var stateClass = revoked ? "agent-state revoked" : "agent-state active";
    var stateLabel = revoked ? "revoked" : "active";

    return (
      '<div class="' + cardClass + '" id="agent-card-' + id + '">' +
      '<div class="agent-head">' +
      '<span class="agent-id" title="' + id + '">' + escapeHtml(name) + "</span>" +
      '<span class="' + stateClass + '">' + stateLabel + "</span>" +
      "</div>" +
      '<div class="agent-meta">' +
      '<span class="owner">' + escapeHtml(owner) + "</span>" +
      (lastSeenText ? ' <span class="sep">\u00b7</span> <span>' + escapeHtml(lastSeenText) + "</span>" : "") +
      "</div>" +
      scopeHtml +
      usageHtml +
      actionsHtml +
      "</div>"
    );
  }

  // Expose a tiny surface for debugging / tests.
  window.AgentCommonsDashboard = {
    apiBase: API_BASE,
    reload: function () {
      fetchMesh();
    },
    state: state,
    // Agents helpers exposed for testing.
    agentsData: function () { return agentsData; },
    fetchAgents: fetchAgents,
    revokeAgent: revokeAgent,
    renderAgents: renderAgents,
  };
})();
