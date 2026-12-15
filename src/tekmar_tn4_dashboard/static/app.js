import { rawEditor, toolEditors, transactionEditors } from "./controls.js";
import { countLabel, syncTrafficPanels, trafficPanel } from "./traffic.js";
import { fieldDiagram, parameters as facts, supportedCapabilities, thermostatSummary } from "./parameters.js";
import { deviceCard, instrument, tracePath, packet } from "./instruments.js";
import { TraceTabs } from "./traces.js";
import {
  additionalDeviceKeys,
  groupControlPaths,
  inventoryPaths,
} from "./endpoints.js";
import { ClientInspector } from "./client-trace.js";
import { wireDiagram } from "./wire.js";
import { BlockList, DeviceBlocks } from "./device-blocks.js";
import { DevicePages } from "./device-pages.js";
import { PeerSettings } from "./peer-settings.js";
import { ThermostatSettings } from "./thermostat-settings.js";
import { settingTemperature, temperatureText } from "./temperature.js";
import { periodName } from "./gateway-readings.js";
import { Viewfinder } from "./viewfinder.js";
import { Wiring } from "./wiring.js";
const $ = (q, root = document) => root.querySelector(q);
const $$ = (q, root = document) => [...root.querySelectorAll(q)];
const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
};
const icon = (name) => {
  const img = el("img", null, "icon-image");
  img.src = "/static/icons/" + name + ".svg";
  img.alt = "";
  return img;
};
$$("[data-icon]").forEach((n) => n.replaceWith(icon(n.dataset.icon)));
const number = (n) => new Intl.NumberFormat().format(n);
const MiB = 1024 * 1024;
const stamp = (n) =>
  new Date(n * 1000).toLocaleTimeString(undefined, { hour12: false });
const hex = (n) => "0x" + Number(n).toString(16).toUpperCase().padStart(2, "0");

const choose = (select, items) =>
  select.replaceChildren(
    ...items.map(([value, label]) => new Option(label, value)),
  );
const btn = (title, fn) => {
  const n = el("button", title);
  n.type = "button";
  n.onclick = fn;
  return n;
};
const tidy = (s) => String(s ?? "").replaceAll("_", " ");
const state = {
  device_details: {},
  events: [],
  ports: [],
  peers: [],
  devices: [],
  counters: [],
  status: {},
  seq: 0,
};
let catalog = { commands: [], methods: [], reasons: [], vendor: false },
  portFilter = null,
  view = "mixed",
  page = "monitor";
let paused = false,
  shown = state,
  key = "",
  pending = null,
  connected = false,
  snapshotReady = false,
  retry = 500,
  busy = false;
const rows = (body, data, empty, width, cells, click) => {
  const out = document.createDocumentFragment();
  if (!data.length) {
    const tr = el("tr"),
      td = el("td", empty, "empty");
    td.colSpan = width;
    tr.append(td);
    out.append(tr);
  }
  for (const item of data) {
    const tr = el("tr");
    for (const c of cells(item)) {
      const td = el("td");
      if (c instanceof Node) td.append(c);
      else td.textContent = c ?? "–";
      tr.append(td);
    }
    if (click) {
      tr.tabIndex = 0;
      tr.onclick = () => click(item);
      tr.onkeydown = (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          click(item);
        }
      };
    }
    out.append(tr);
  }
  body.replaceChildren(out);
};
const viewfinder = new Viewfinder();
const wiring = new Wiring($("#wiring-view"), (source) => {
  const peer = state.peers.find(p => p.key === source.key);
  const paths = inventoryPaths(state.devices, state.peers);
  const device = state.devices.find(d =>
    d.key === source.key || paths.get(d.key)?.key === source.key);
  if (device) deviceDetails(device.address);
  else if (peer) peerDetails(peer);
  else openDetail("Network source " + source.key, [
    el("p", "Heard by the gateway. No detailed reports in this session.", "meta"),
    traceShortcut(source.key, "tn4"),
  ]);
});
function defaultPage() {
  return catalog.live !== false ? "monitor" : catalog.archive ? "viewfinder" : "diagnostics";
}
function setPage(which) {
  if (which === "viewfinder") {
    if (!Viewfinder.linked()) history.replaceState(null, "", "#viewfinder/history");
    viewfinder.open();
  } else if (page === "viewfinder") {
    viewfinder.close();
    if (Viewfinder.linked()) history.replaceState(null, "", location.pathname + location.search);
  }
  if (which === "wiring" && location.hash !== "#wiring")
    history.replaceState(null, "", "#wiring");
  else if (which !== "wiring" && location.hash === "#wiring")
    history.replaceState(null, "", location.pathname + location.search);
  page = which;
  $("#traffic-totals").replaceChildren(
    ...(which === "diagnostics" && catalog.live !== false
      ? [trafficPanel(null, (key) => traceTabs.devices.name(key))]
      : []),
  );
  for (const b of $$("[data-page]")) {
    const section = b.getAttribute("aria-controls") || b.dataset.page;
    $("#" + section).hidden = b.dataset.page !== which;
    if (b.dataset.page === which) {
      b.setAttribute("aria-current", "page");
      $("#title").textContent = b.dataset.title || b.textContent.trim();
    } else b.removeAttribute("aria-current");
  }
  syncTrafficPanels();
  render();
}
function setView(v) {
  view = v;
  $("#panes").dataset.view = v;
  document.body.dataset.layout = v;
  const search = $("#search");
  search.placeholder = v === "mixed" ? "Filter devices and traffic" : v === "devices" ? "Filter devices" : "Filter traffic";
  search.setAttribute("aria-label", search.placeholder);
  $("#export").hidden = v === "devices";
  $$("[data-view]")
    .filter((b) => b.tagName === "BUTTON")
    .forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset.view === v)),
    );
  render();
}
function selectOperation(op) {
  $$("[data-operation]").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.operation === op)),
  );
  ["climate", "trpc", "raw", "catalog"].forEach(
    (id) => ($("#" + id).hidden = id !== op),
  );
}
$$("[data-page]").forEach((b) => (b.onclick = () => setPage(b.dataset.page)));
window.addEventListener("hashchange", () => {
  if (Viewfinder.linked()) setPage("viewfinder");
  else if (location.hash === "#wiring" && catalog.live !== false) setPage("wiring");
  else if (page === "viewfinder" || page === "wiring") setPage(defaultPage());
});
$$("button[data-view]").forEach(
  (b) => (b.onclick = () => setView(b.dataset.view)),
);
$$("[data-operation]").forEach(
  (b) => (b.onclick = () => selectOperation(b.dataset.operation)),
);
const match = (item, f, scoped = true) => {
  return (
    (!scoped || portFilter === null || item.port === portFilter ||
      item.ports?.includes(portFilter)) &&
    (!f || JSON.stringify(item).toLowerCase().includes(f))
  );
};
function displayedEvents() {
  const search = $("#search").value.trim().toLowerCase();
  return shown.events.filter(
    (e) => traceTabs.matches(e) && match(e, search, traceTabs.active === "tn4"),
  );
}
const traceTabs = new TraceTabs($(".trace-pane"), eventDetails, render);
function resetMonitorFilters() {
  portFilter = null;
  $("#search").value = "";
  traceTabs.devices.set("", false);
  traceTabs.quality.value = "";
}
$("#clear-filters").onclick = () => {
  resetMonitorFilters();
  render();
  $("#search").focus();
};
function traceShortcut(key, protocol) {
  const button = btn("", () => {
    $("#detail").close();
    resetMonitorFilters();
    traceTabs.inventory(shown.devices, shown.peers);
    traceTabs.devices.set(key, false);
    traceTabs.select(protocol);
    if (page !== "monitor") setPage("monitor");
    setView("trace");
    $("#endpoint-filter").focus();
  });
  button.className = "icon device-filter";
  button.title = button.ariaLabel = "Show in trace";
  button.append(icon("activity"));
  return button;
}
$("#trace-bus").onchange = (e) => {
  portFilter = e.target.value === "" ? null : Number(e.target.value);
  render();
};
function renderMonitorFilters() {
  const bus = $("#trace-bus"), tn4 = traceTabs.active === "tn4";
  bus.hidden = view !== "trace" || !tn4 || !shown.ports.length;
  if (!bus.hidden) {
    const ports = shown.ports.map(p => [p.port, busLabel(p.port, shown.status.model)]);
    const signature = JSON.stringify(ports);
    if (bus.dataset.ports !== signature) {
      choose(bus, [["", "All buses"], ...ports]);
      bus.dataset.ports = signature;
    }
    bus.value = portFilter ?? "";
  }
  const trace = view !== "devices";
  const count = [
    portFilter !== null && (view !== "trace" || tn4), $("#search").value.trim(),
    trace && traceTabs.quality.value, trace && traceTabs.devices.select.value,
  ].filter(Boolean).length;
  $("#monitor-filters").hidden = !count;
  const scope = portFilter !== null && view === "mixed" && !tn4 ? " · Bus filter applies to devices" : "";
  $("#filter-summary").textContent = count + (count === 1 ? " active filter" : " active filters") + scope;
}
const clientInspector = new ClientInspector((e, id, context) =>
  openDetail(e.name, [
    el(
      "p",
      "Client #" +
        id +
        " · Record #" +
        e.seq +
        (context ? " · " + context : ""),
      "capture-line",
    ),
    e.layout ? wireDiagram(e, true) : el("p", e.reason),
  ]),
);
function spark(canvas, activity) {
  const w = 180,
    h = 34,
    d = 2;
  canvas.width = w * d;
  canvas.height = h * d;
  const c = canvas.getContext("2d");
  c.scale(d, d);
  c.strokeStyle = "#dfe7e0";
  c.lineWidth = 1;
  for (let x = 0; x < w; x += 30) {
    c.beginPath();
    c.moveTo(x + 0.5, 4);
    c.lineTo(x + 0.5, h);
    c.stroke();
  }
  c.beginPath();
  c.moveTo(0, h - 2);
  c.lineTo(w, h - 2);
  c.stroke();
  const max = Math.max(3, ...activity),
    step = w / Math.max(1, activity.length - 1);
  c.beginPath();
  activity.forEach((v, i) => {
    const y = h - 2 - (v / max) * (h - 5);
    if (!i) c.moveTo(0, y);
    else c.lineTo(i * step, y);
  });
  c.strokeStyle = activity.some(Boolean) ? "#16845e" : "#adbbb3";
  c.lineWidth = 1.6;
  c.stroke();
}
function busLabel(port, model = state.status.model) {
  return port === 0 && model === 485 ? "Boiler (0)" : "Bus " + port;
}
function renderAlertInputs(st) {
  const panel = $("#alert-inputs");
  panel.hidden = !Array.isArray(st.alert_inputs);
  if (panel.hidden) return;
  const online = connected && st.connection === "online";
  const raw = online && st.mode === "raw";
  $("#alert-inputs-source").textContent = raw ? "Unavailable in Raw mode" : "485 gateway";
  $$("dd", panel).forEach((cell, i) => {
    const active = online && !raw ? st.alert_inputs[i] : null;
    const label = active === true ? "Alert" : active === false ? "Clear" : "Unknown";
    if (cell.dataset.state !== label) {
      cell.dataset.state = label;
      cell.textContent = label;
    }
  });
}
function render({skipMonitor = false} = {}) {
  if (!paused) shown = state;
  configurePortControls(state.ports.map((p) => p.port));
  const st = state.status;
  renderAlertInputs(st);
  const fw = st.firmware_update;
  const manual = fw === "manual",
    noImage = fw === "missing_image" || fw === "stock_missing_image";
  $("#firmware-warning").hidden = !connected || !(manual || noImage || fw === "peer");
  $("#firmware-steps").hidden = !(manual || fw === "stock_missing_image");
  $("#firmware-warning-title").textContent = manual
    ? "Stock firmware detected: put the 482 in update mode"
    : fw === "stock_missing_image"
      ? "Stock firmware detected: install the firmware image first"
      : fw === "peer"
        ? "Another client updated the gateway"
        : "Automatic firmware updates unavailable";
  $("#firmware-warning-text").textContent = manual
    ? "The stock firmware cannot enter the bootloader by command. tekmarshark will install the bundled firmware when it detects update mode."
    : fw === "peer"
      ? "The running build differs from the dashboard bundle. Automatic replacement is paused."
      : "Install the tekmar-tn4 client from a firmware-bearing source distribution before putting the 482 in update mode.";
  $("#connection").textContent = connected
    ? st.connection === "online"
      ? "Gateway online"
      : st.connection === "archive_only" ? "Archive only"
      : st.connection === "offline" ? "Gateway offline" : tidy(st.connection || "connecting")
    : "Disconnected";
  const online = connected && st.connection === "online";
  $("#connection").classList.toggle("online", online);
  $("#trace-title").textContent = paused ? "Paused trace" : online ? "Live trace" : "Trace";
  $(".trace-pane .live-dot").classList.toggle("off", paused || !online);
  $("#ws-dot").classList.toggle("off", !connected);
  $("#ws-status").textContent = connected ? "WebSocket connected" : "WebSocket disconnected";
  $("#sequence").textContent = "Sequence " + number(state.seq);
  $("#transport").textContent =
    (st.transport ?? "Waiting") + " / " + (st.baudrate ?? "—");
  $("#problem").hidden = !st.problem;
  $("#problem").textContent = st.problem || "";
  if (page === "wiring") {
    wiring.update(state, online && snapshotReady);
    return;
  }
  if (page === "diagnostics") {
    renderDiagnostics();
    return;
  }
  if (page === "clients") {
    renderClients(state.clients, online, st.link_clients, st.subscriptions, st.requested_streams);
    return;
  }
  if (page === "operations") {
    if (catalog.modes) climateDevices();
    return;
  }
  if (page !== "monitor" || skipMonitor) return;
  if (portFilter !== null && !shown.ports.some(p => p.port === portFilter)) portFilter = null;
  $("#devices-n").textContent = number(shown.peers.length);
  $("#rx-n").textContent = number(shown.ports.reduce((s, p) => s + p.rx, 0));
  $("#tx-n").textContent = number(shown.ports.reduce((s, p) => s + p.tx, 0));
  $("#gateway-mode").textContent = shown.status.mode || "—";
  if (view !== "trace") renderBusCharts();
  if (view !== "devices") {
    traceTabs.inventory(shown.devices, shown.peers);
    if (
      !traceTabs.chosen &&
      st.firmware === "Stock" &&
      traceTabs.active !== "trpc"
    )
      traceTabs.select("trpc", false);
    traceTabs.update(
      displayedEvents(),
      JSON.stringify([
        traceTabs.active === "tn4" ? portFilter : null,
        $("#search").value,
        traceTabs.devices.select.value,
        traceTabs.quality.value,
      ]),
    );
  }
  renderMonitorFilters();
  if (view === "trace") return;
  const search = $("#search").value.trim().toLowerCase();
  const peers = shown.peers
    .filter((p) => match(p, search))
    .sort(
      (a, b) =>
        Boolean(b.model) - Boolean(a.model) ||
        (b.temperature_f != null) - (a.temperature_f != null) ||
        a.port - b.port ||
        a.subnet - b.subnet ||
        a.node - b.node,
    );
  showCards(peers, search);
  $("#peer-count").textContent = number(peers.length) + " sources";
  rows(
    $("#peers"),
    peers,
    "No matching sources",
    4,
    (p) => {
      const source = el(
        "span",
        p.model
          ? "tekmar " + p.model
          : p.temperature_f != null
            ? "Air temperature"
            : p.port == null
              ? "tHA device"
              : "Source " + hex(p.node),
      );
      source.append(
        el(
          "small",
          (p.address != null ? "tHA " + p.address + " · " : "") +
            (p.port == null ? "RS-232" : hex(p.subnet) + " / " + hex(p.node)) +
            (p.software_version ? " · " + p.software_version : ""),
          "mono",
        ),
      );
      return [
        source,
        p.port,
        temperatureText(p.temperature_f, p.display_unit),
        number(p.count),
      ];
    },
    peerDetails,
  );
}
function renderBusCharts() {
  for (const button of $$("#ports [data-port]")) {
    if (!shown.ports.some((p) => p.port === Number(button.dataset.port))) button.remove();
  }
  for (const p of shown.ports) {
    let b = $('#ports [data-port="' + p.port + '"]');
    if (!b) {
      b = el("button", null, "port");
      b.type = "button";
      b.dataset.port = p.port;
      b.title = "Filter bus " + p.port;
      const head = el("div", null, "port-head");
      head.append(el("span"), el("span", "", "state"));
      b.append(head, el("canvas"));
      $("#ports").append(b);
      b.onclick = () => {
        portFilter = portFilter === p.port ? null : p.port;
        render();
      };
    }
    $(".port-head span", b).textContent = busLabel(p.port, shown.status.model);
    b.setAttribute("aria-pressed", String(portFilter === p.port));
    b.classList.toggle("active-filter", portFilter === p.port);
    $(".state", b).textContent = p.activity.some(Boolean) ? "Active" : "Quiet";
    spark($("canvas", b), p.activity);
  }
}
const deviceViews = new Map();
function showCards(peers, search) {
  const devices = shown.devices.filter(d => match(d, search));
  const box = $("#device-cards"),
    present = new Set();
  function append(d, summary, open) {
    present.add(d.key);
    const sig = JSON.stringify([
      d.model,
      d.family,
      d.software_version,
      d.address,
      d.port,
      d.node,
      d.subnet,
      d.temperature_f,
      d.display_unit,
      d.routes?.map((p) => p.key),
      d.selected?.key,
      summary,
    ]);
    const old = deviceViews.get(d.key);
    if (old?.sig === sig) return;
    const node = old?.node || el("article", null, "device-record");
    node.dataset.device = d.key;
    node.replaceChildren(deviceCard(d, open, summary));
    if (!old) box.append(node);
    deviceViews.set(d.key, { node, sig });
  }
  if (portFilter === null && !search) {
    const status = shown.status;
    append(
      { key: "gateway", model: status.model, family: "gateway" },
      [status.mode, status.connection].filter(Boolean),
      () => {
        const s = shown.status;
        openDetail(s.model ? `tekmar ${s.model} · Gateway` : "tN4 gateway", [deviceSections([
          ["Configuration", [el("h3", "Gateway configuration"), fieldDiagram(s),
            btn("Open diagnostics", () => {
              $("#detail").close();
              setPage("diagnostics");
            })]],
          ["Traffic", [trafficPanel(null, key => traceTabs.devices.name(key))]],
        ])]);
      },
    );
  }
  const paths = inventoryPaths(shown.devices, shown.peers);
  for (const d of devices) {
    const r = shown.device_details[d.key],
      p = paths.get(d.key);
    append(
      {
        ...d,
        temperature_f: d.temperature_f ?? p?.temperature_f,
        display_unit: p?.display_unit,
        software_version: d.software_version ?? p?.software_version,
      },
      thermostatSummary(r?.settings, p),
      () => deviceDetails(d.address),
    );
  }
  const additional = additionalDeviceKeys(paths, shown.peers);
  for (const p of groupControlPaths(
    peers.filter((row) => additional.has(row.key)),
    shown.wiring,
  )) {
    const key = p.selected?.key ?? p.key;
    append(p, p.routes ? [] : thermostatSummary({}, p), () => {
      const peer = state.peers.find(row => row.key === key);
      if (peer) peerDetails(peer);
    });
  }
  for (const [key, view] of deviceViews)
    if (!present.has(key)) {
      view.node.remove();
      deviceViews.delete(key);
    }
}
function loopSelector(peer) {
  const pair = state.wiring?.inferred_controllers.find(keys => keys.includes(peer.key));
  const primary = state.wiring?.receive_aliases?.[peer.key];
  if (primary) {
    const route = state.peers.find(p => p.key === primary);
    return route ? [btn("Receive copy · Open primary bus " + route.port, () => peerDetails(route))] : [];
  }
  if (!pair) return [];
  const bar = el("div", null, "segments loop-selector");
  bar.setAttribute("role", "group");
  bar.setAttribute("aria-label", "Controller loop");
  for (const source of state.wiring.sources.filter(s => pair.includes(s.key))) {
    const button = btn(source.master_loop, () => {
      const next = state.peers.find(p => p.key === source.key);
      if (next && next.key !== peer.key) peerDetails(next);
    });
    button.setAttribute("aria-pressed", String(peer.key === source.key));
    button.append(el("small", source.expansion + " · Bus " + source.port));
    bar.append(button);
  }
  return [bar];
}
const blockPanels = new Set();
let openThermostat = null;
let openSettings = null;
function settingsSection(resolve) {
  openSettings?.dispose();
  openSettings = new PeerSettings(resolve, {authorize: canRun, send: operatorPost, openPeer: peerDetails});
  return openSettings;
}
function inventorySettingsRoute(d) {
  const row = d && state.devices.find(device => device.key === d.key);
  if (!row || row.owner !== d.owner || row.port !== d.port || row.model !== d.model || row.address !== d.address)
    return {reason: "No confirmed tN4 route for this inventory entry."};
  // An unidentified second candidate also makes the inventory address ambiguous.
  const matches = state.peers.filter(p => p.node > 0 && p.port === d.port && p.address === d.address &&
    (p.model === d.model || !(p.model || p.family)));
  const candidates = matches.filter(p => d.model && p.model === d.model);
  if (matches.length === 1 && candidates.length === 1) return {peer: candidates[0]};
  if (matches.length > 1) return {reason: "Multiple tN4 routes match this inventory address.", candidates};
  return {reason: "No confirmed tN4 route for this inventory entry."};
}
const noBlockSlots = new Map();
function placeRouteSettings(view) {
  const d = view.device;
  const matches = state.peers.filter(p => p.address === d.address && p.node && p.port === d.port &&
    (p.model === d.model || !(p.model || p.family)));
  const slots = matches.length === 1 && matches[0].key === view.route ? view.routeSlots : noBlockSlots;
  if (slots !== view.slots) view.place(slots);
}
function blockSection(peer, onRows, screens, settings) {
  const panel = new DeviceBlocks(peer, (source, report) =>
    runOperation({ name: "refresh-blocks", values: { peer: source } }, report), slots => {
      onRows?.(slots);
      settings.place(peer.key, slots);
    }, screens);
  blockPanels.add(panel);
  return panel.root;
}
function updateBlockPanels() {
  updateOperatingPanels();
  if (openThermostat) {
    const view = openThermostat, d = view.device;
    if (!$("#detail").open || !view.root.isConnected) openThermostat = null;
    else {
      const runtime = state.device_details[d.key];
      if (!runtime || runtime.owner !== d.owner) {
        $("#detail").close();
        openThermostat = null;
      } else {
        const route = inventoryPaths([d], state.peers).get(d.key);
        view.update(runtime, route?.display_unit ?? null);
        if (view.route) placeRouteSettings(view);
      }
    }
  }
  if (openSettings) {
    if (!openSettings.open) { openSettings.dispose(); openSettings = null; }
    else openSettings.update(connected && snapshotReady, state.status);
  }
  for (const p of blockPanels) {
    if (!$("#detail").open || !p.root.isConnected) blockPanels.delete(p);
    else {
      const pair = state.wiring?.inferred_controllers.find(keys => keys.includes(p.key));
      const other = pair && state.peers.find(row => row.key !== p.key && pair.includes(row.key));
      p.update(state.peers.find(peer => peer.key === p.key), state.status, state.block_refresh,
        connected, other, state.wiring?.receive_aliases?.[p.key]);
    }
  }
  updateRefreshButtons();
}
let detailRevision = 0;
$("#detail").addEventListener("close", () => {
  if (!$("#detail").open) {
    detailRevision++;
    updateBlockPanels();
  }
});
function updateRefreshButtons() {
  $("#refresh-devices").disabled = busy || !connected || state.status.connection !== "online" || state.status.mode !== "normal";
  for (const p of blockPanels) p.button.disabled = busy || !p.canRefresh;
}
function operatingSample(port, sample) {
  const item = el("section", null, "operating-sample");
  const header = el("div");
  header.append(el("strong", sample.name || "Operating sample"),
    el("small", "Bus " + port + " · uptime " + number(sample.observed_seconds) + " s", "mono"));
  if (sample.predates_return) header.append(el("span", "Before device returned"));
  if (sample.capture_gap) header.append(el("span", "Capture gap"));
  item.append(header, fieldDiagram(sample.fields));
  return item;
}
function operatingPanels(sources) {
  return sources.filter(p => p.operating_owner && (p.operating_samples.length || state.status.status_cache)).map(p => {
    const panel = el("div", null, "operating-panel");
    panel.dataset.key = p.key;
    panel.dataset.owner = p.operating_owner;
    panel.dataset.port = p.port;
    panel.append(...p.operating_samples.map(s => operatingSample(p.port, s)));
    return panel;
  });
}
function updateOperatingPanels() {
  if (!$("#detail").open || document.hidden) return;
  for (const panel of $$("#detail .operating-panel")) {
    if (panel.closest("[hidden]") || panel.dataset.busy) continue;
    const version = state.operating_version;
    if (!connected || state.status.connection !== "online") {
      panel.replaceChildren(el("p", "Gateway offline", "meta"));
      delete panel.dataset.version;
    } else if (Number(panel.dataset.version) !== version) {
      refreshOperating(panel);
    }
  }
}
async function refreshOperating(panel) {
  const {key, owner, port} = panel.dataset;
  panel.dataset.busy = "true";
  try {
    const response = await fetch("/api/peers/" + encodeURIComponent(key) +
      "/operating?owner=" + encodeURIComponent(owner));
    if (!response.ok) throw Error(response.status === 404 ?
      "Device no longer present on this route" : "Operating samples unavailable");
    const {version, rows} = await response.json();
    panel.dataset.version = version;
    panel.replaceChildren(...rows.map(sample => operatingSample(port, sample)));
    if (!rows.length) panel.append(el("p", "No operating samples yet", "meta"));
  } catch (err) {
    panel.replaceChildren(el("p", err.message, "meta"));
    panel.dataset.version = state.operating_version;
  } finally {
    delete panel.dataset.busy;
  }
}
document.addEventListener("visibilitychange", updateOperatingPanels);
function deviceSections(groups) {
  const root = el("div", null, "device-sections"), nav = el("div", null, "device-switch panel-tabs");
  root.append(nav);
  const panels = [];
  for (const [label, elements] of groups) {
    if (!elements.length) continue;
    const page = el("section");
    const toggle = btn(label, () => {
      for (const [b, p] of panels) {
        b.setAttribute("aria-pressed", String(b === toggle));
        p.hidden = p !== page;
      }
      syncTrafficPanels();
      updateOperatingPanels();
    });
    toggle.setAttribute("aria-pressed", String(!panels.length));
    page.addEventListener("reveal-device-section", () => toggle.click());
    page.hidden = Boolean(panels.length);
    panels.push([toggle, page]);
    nav.append(toggle);
    page.append(...elements);
    root.append(page);
  }
  return root;
}
function configurationViews(d, native, view, settingsView) {
  const screens = new Map();
  if (d.display_pages) {
    for (const p of native) if (p.model === d.model)
      screens.set(p.key, new DevicePages(d.display_pages, p, settingsView));
    if (!screens.size) screens.set(null, new DevicePages(d.display_pages));
  }
  const pages = ["Device pages", [...screens.values()].map(screen => screen.root)];
  if (view) {
    const config = el("div", null, "thermostat-config");
    openThermostat = view;
    config.append(settingsView.root, view.instruments);
    if (native.length === 1) {
      view.route = native[0].key;
      view.routeSlots = new Map();
      config.append(blockSection(native[0], slots => {
        view.routeSlots = slots;
        placeRouteSettings(view);
      }, screens.get(view.route), settingsView));
    } else if (native.length) {
      config.append(...native.map(peer => blockSection(peer, null, screens.get(peer.key), settingsView)));
    } else {
      config.append(el("p", "No tN4 route observed for this thermostat.", "meta"));
      if (d.model_blocks?.length) {
        const list = new BlockList(slots => view.place(slots));
        list.show(d.model_blocks);
        config.append(el("h3", "tN4 blocks · model candidates"), list.root);
      }
    }
    config.append(view.root);
    return [["Configuration", [config]], pages, ["Device info", [view.details]]];
  }
  const blocks = native.map(peer => blockSection(peer, null, screens.get(peer.key), settingsView));
  const editor = d.controls?.length ? [settingEditor(d, d.controls).form] : [];
  const gateway = el("section", null, "gateway-settings");
  const settings = d.settings || {};
  const secondary = editor.length || Object.keys(settings).length || d.setback_events != null ? "Gateway settings" : "Device info";
  gateway.setAttribute("aria-label", secondary);
  if (Object.keys(settings).length) gateway.append(fieldDiagram(settings));
  if (d.setback_events != null)
    gateway.append(fieldDiagram({ setback_events: d.setback_events }));
  const caps = supportedCapabilities(d.capabilities);
  if (caps) gateway.append(caps);
  for (const [label, values] of [
    ["Metadata", d.metadata],
    ["Raw gateway values", d.raw_settings],
  ]) {
    if (Object.keys(values || {}).length)
      gateway.append(el("h3", label), fieldDiagram(values, values === d.raw_settings));
  }
  if (gateway.childElementCount || editor.length) {
    gateway.prepend(el("h3", secondary));
    editor.push(gateway);
  }
  return [["Configuration", [settingsView.root, ...blocks]], pages, [secondary, editor]];
}
async function deviceDetails(address) {
  try {
    const resp = await fetch("/api/devices/" + address);
    if (!resp.ok) throw Error("Device is no longer in the inventory");
    const d = await resp.json(),
      intro = el("div", null, "device-intro");
    const native = d.native_sources || [];
    d.display_unit = inventoryPaths([d], native).get(d.key)?.display_unit ?? null;
    const identity = el("div", null, "device-identity");
    identity.append(el("strong", d.family ? tidy(d.family) : "Device"),
      el("span", [busLabel(d.port), "tHA " + d.address,
        d.software_version ?? (native.length === 1 ? native[0].software_version : null)]
        .filter(Boolean).join(" · "), "mono"));
    const art = instrument(d);
    intro.append(art, identity);
    let thermostat = null;
    if (d.family === "thermostat") {
      intro.classList.add("thermostat-head");
      const controls = thermostatControls();
      intro.append(controls.root);
      thermostat = new ThermostatSettings(d, catalog.thermostat_settings, controls, art.querySelector(".lcd"));
    }
    intro.append(traceShortcut(d.key, "trpc"));
    const sections = deviceSections([
      ...configurationViews(d, native, thermostat, settingsSection(() => inventorySettingsRoute(d))),
      ["MCU operating state", operatingPanels(native)],
      ["Traffic", native.map((p) => trafficPanel(p))],
    ]);
    openDetail(
      (d.model ? "tekmar " + d.model : "Device") + " · " + d.address,
      [intro, sections],
    );
  } catch (err) {
    showResult(err.message);
  }
}
const adjustmentLabels = {heat: "Heat target", cool: "Cool target", floor: "Floor target",
  target: "Device target", fan: "Fan percentage", humidity_min: "Minimum humidity", humidity_max: "Maximum humidity", mode: "Mode"};
function settingEditor(d, choices, inHeader = false) {
  const form = el("form", null, "work-form"),
    fields = el("div", null, "formrow");
  const label = (text, input) => {
    const l = el("label", text);
    input.setAttribute("aria-label", text);
    l.append(input);
    return l;
  };
  const setting = el("select"),
    slot = el("select"),
    mode = el("select"),
    display = el("output");
  choose(
    setting,
    choices.map(k => [k, adjustmentLabels[k] || tidy(k)]),
  );
  choose(
    mode,
    catalog.modes.map(k => [k, k[0] + k.slice(1).toLowerCase()]),
  );
  choose(
    slot,
    Object.entries(catalog.setbacks)
      .filter(
        ([k]) =>
          k === "CURRENT" || k === "AWAY" || k.endsWith("_" + d.setback_events),
      )
      .map(([k, v]) => [v, periodName(k.toLowerCase())]),
  );
  slot.value = catalog.setbacks.CURRENT;
  const target = el("div", null, "stepper"),
    down = btn("", () => adjust(-1)),
    up = btn("", () => adjust(1)),
    apply = el("button", "Review change", "primary");
  for (const [b, n] of [
    [down, "Decrease"],
    [up, "Increase"],
  ]) {
    b.title = n;
    b.ariaLabel = n;
    b.append(icon("chevron-right"));
    b.className = n.toLowerCase();
  }
  display.setAttribute("aria-live", "polite");
  const valueDisplay = el("span", null, "step-reading"), alternate = el("small", null, "step-alternate");
  if (inHeader) valueDisplay.append(display, alternate);
  target.append(down, inHeader ? valueDisplay : display, up);
  const sl = label("Setback", slot),
    ml = label("Mode", mode),
    vl = el("div", null, "step-field"),
    caption = el("span");
  vl.append(caption, target);
  let value, base, step, temperature;
  function update() {
    display.textContent =
      value == null ? "Not reported" : temperature ?
        (d.display_unit ? temperatureText(value * 1.8 + 32, d.display_unit) : value + " °C") : value + " %";
    alternate.hidden = !temperature || value == null || Boolean(d.display_unit);
    alternate.textContent = alternate.hidden ? "" : temperatureText(value * 1.8 + 32, "F");
    apply.disabled =
      setting.value === "mode"
        ? !mode.value || mode.value === base
        : value == null || value === base;
  }
  function reported(record) {
    const s = setting.value;
    if (s === "mode") return record.settings?.mode_setting?.name?.toUpperCase();
    const tag = Object.keys(catalog.setbacks).find(k => catalog.setbacks[k] === Number(slot.value))?.toLowerCase();
    const k = {
      heat: "heat_setpoints",
      cool: "cool_setpoints",
      floor: "slab_setpoints",
      target: "setpoint_targets",
      fan: "fan_percent",
      humidity_min: "humidity_setpoint_min",
      humidity_max: "humidity_setpoint_max",
    }[s];
    const cell = record.settings?.[k],
      reading = s.startsWith("humidity") ? cell : cell?.[tag];
    return reading?.celsius ?? reading?.percent ?? (typeof reading === "number" ? reading : null);
  }
  function reset() {
    const s = setting.value;
    temperature = ["heat", "cool", "floor", "target"].includes(s);
    vl.hidden = s === "mode";
    ml.hidden = s !== "mode";
    sl.hidden = s === "mode" || s.startsWith("humidity");
    caption.textContent = inHeader && choices.length === 1 ? adjustmentLabels[s] : temperature ? "Target" : "Percentage";
    step = temperature
      ? s === "target"
        ? 0.1
        : 0.5
      : s === "fan"
        ? d.fan_step || 1
        : 1;
    base = reported(d);
    if (s === "mode") mode.value = base || "";
    else value = base;
    update();
  }
  function adjust(dir) {
    const start =
      value ??
      (temperature ? (d.settings?.current_temperature?.celsius ?? 20) : 0);
    value = Math.round((start + dir * step) * 10) / 10;
    if (!temperature) value = Math.min(100, Math.max(0, value));
    update();
  }
  setting.onchange = slot.onchange = reset;
  mode.onchange = update;
  if (!inHeader || choices.length > 1) fields.append(label("Setting", setting));
  fields.append(vl, ml, sl);
  if (inHeader) {
    const isMode = choices[0] === "mode";
    form.setAttribute("aria-label", isMode ? "Thermostat mode" : "Thermostat target");
    apply.textContent = "Review";
    apply.ariaLabel = isMode ? "Review mode change" : "Review target change";
  }
  const status = el("small", null, "setting-result");
  status.setAttribute("role", "status");
  form.append(fields, apply, status);
  reset();
  form.onsubmit = (e) => {
    e.preventDefault();
    if (apply.disabled) return;
    const {key, owner, display_unit} = d, baseline = base;
    review({
      name: "device-setting",
      apply: true,
      values: {
        address: d.address,
        setting: setting.value,
        owner: d.owner,
        setback: Number(slot.value),
        value: setting.value === "mode" ? mode.value : value,
      },
    }, {displayUnit: display_unit,
      valid: () => {
        const current = state.device_details[key];
        return form.isConnected && $("#detail").open && connected && state.status.connection === "online" &&
          current && current.owner === owner && current.controls?.includes(setting.value) && reported(current) === baseline &&
          (!temperature || display_unit === d.display_unit);
      },
      report: (result, error) => {
        status.textContent = error || ["Gateway reply", result.service, result.method].filter(Boolean).join(" · ");
        const current = state.device_details[key];
        if (current && current.owner === owner && (!error || reported(current) !== baseline)) {
          d = {...d, ...current};
          reset();
        }
      },
    });
  };
  return {
    form,
    update(next) {
      const clean = apply.disabled;
      d = next;
      if (clean) reset();
      else update();
    },
    focus(control) {
      if (!choices.includes(control)) return false;
      if (control !== setting.value) { setting.value = control; reset(); }
      form.scrollIntoView({block: "nearest"});
      (control === "mode" ? mode : up).focus({preventScroll: true});
      return true;
    },
  };
}
function thermostatControls() {
  const root = el("section", null, "thermostat-controls");
  root.setAttribute("aria-label", "Thermostat controls");
  let signature, editors = [];
  return {
    root,
    update(d) {
      const keys = d.controls || [];
      const next = JSON.stringify([keys, d.setback_events, d.fan_step]);
      if (signature === next) {
        for (const editor of editors) editor.update(d);
        return;
      }
      signature = next;
      const targets = keys.filter(k => k !== "mode");
      if (d.settings?.mode_setting?.name === "cool" && targets.includes("cool"))
        targets.unshift(...targets.splice(targets.indexOf("cool"), 1));
      editors = [targets, keys.includes("mode") ? ["mode"] : []]
        .filter(choices => choices.length).map(choices => settingEditor(d, choices, true));
      root.replaceChildren(...editors.map(e => e.form));
      if (!editors.length) root.append(el("small", "No controls reported.", "meta"));
    },
    focus(control) { editors.some(editor => editor.focus(control)); },
  };
}
$("#refresh-devices").onclick = () => runOperation({ name: "inventory-read" });
function climateDevices() {
  const select = $("#climate-device"),
    ds = state.devices.filter((d) => d.controls?.length);
  const sig = JSON.stringify(ds.map(d => [d.key, d.model, d.address]));
  if (select.dataset.items === sig) return;
  const old = select.value;
  choose(select, ds.length ? ds.map(d =>
    [d.key, (d.model ? "tekmar " + d.model : "Device") + " · tHA " + d.address]
  ) : [["", "No controllable devices"]]);
  if (ds.some((d) => d.key === old)) select.value = old;
  select.disabled = $("#open-controls").disabled = !ds.length;
  select.dataset.items = sig;
}
$("#climate").onsubmit = (e) => {
  e.preventDefault();
  const d = state.device_details[$("#climate-device").value];
  if (d?.controls?.length) deviceDetails(d.address);
};
function openDetail(title, body) {
  detailRevision++;
  $("#detail-title").textContent = title;
  $("#detail-body").replaceChildren(...body);
  if (!$("#detail").open) $("#detail").showModal();
  syncTrafficPanels();
  updateBlockPanels();
}
function eventDetails(e) {
  const info = ["#" + e.seq, stamp(e.at), "Gateway " + tracePath(e)];
  if (e.port != null) info.push(busLabel(e.port));
  if (e.host_monotonic_ns != null)
    info.push("Host clock " + e.host_monotonic_ns + " ns");
  const endpoints = el("div", null, "frame-endpoints");
  traceTabs.devices.fill(endpoints, e);
  const body = [
    el("p", info.join(" · "), "capture-line"),
    endpoints,
    packet(e, true),
  ];
  openDetail(e.name, body);
}
async function peerDetails(p) {
  const revision = ++detailRevision;
  try {
    const resp = await fetch("/api/peers/" + encodeURIComponent(p.key));
    if (!resp.ok) throw Error("Source is no longer on this connection");
    const record = await resp.json(),
      actions = el("div", null, "commands");
    if (revision !== detailRevision) return;
    actions.append(traceShortcut(p.key, p.node == null ? "trpc" : "tn4"));
    const paths = inventoryPaths(state.devices, state.peers);
    const device = state.devices.find(d => d.controls?.length &&
      (d.key === p.key || paths.get(d.key)?.key === p.key));
    if (device) actions.append(btn("Open device controls", () => deviceDetails(device.address)));
    else if (p.node != null && !state.wiring?.receive_aliases?.[p.key] && catalog.commands.some(c => c.name === "read-device"))
      actions.append(btn("Open block reader", () => {
        $("#detail").close();
        setPage("operations");
        selectOperation("catalog");
        $("#catalog").elements.command.value = "read-device";
        commandHelp(p);
      }));
    const inventory = state.devices.find(d => d.key === p.key);
    const settings = settingsSection(() => {
      if (p.node == null) return inventorySettingsRoute(inventory);
      if (state.wiring?.receive_aliases?.[p.key]) return {reason: "Receive-only path."};
      const peer = state.peers.find(row => row.key === p.key && row.node > 0 &&
        row.port === p.port && row.subnet === p.subnet && row.node === p.node && (!p.model || row.model === p.model));
      return peer ? {peer} : {reason: "Physical route no longer observed on this connection."};
    });
    const screens = record.display_pages && new DevicePages(record.display_pages, p, settings);
    const full = p.node != null ? deviceSections([
      ["Configuration", [settings.root, blockSection(p, null, screens, settings)]],
      ["Device pages", screens ? [screens.root] : []],
      ["MCU operating state", operatingPanels([record])],
      ["Reported messages", [fieldDiagram(record.values || {})]],
      ["Traffic", [trafficPanel(p)]],
    ]) : deviceSections([["Configuration", [settings.root]], ["Reported messages", [fieldDiagram(record.values || {})]]]);
    openDetail(p.model ? "tekmar " + p.model : "Network source " + p.key, [
      ...loopSelector(p),
      fieldDiagram(Object.fromEntries(Object.entries({
        bus: p.port,
        display_address: p.address,
        model: p.model,
        software_version: p.software_version,
        family: p.family,
        air_temperature:
          p.temperature_f == null ? null : temperatureText(p.temperature_f, p.display_unit),
        calling: p.calling,
        heat_stage_1: record.heat_stage1_active == null ? null : record.heat_stage1_active ? "On" : "Off",
        state_source: record.cached_state ? "MCU cache" : "Live traffic",
        last_observation: p.last == null ? "No live frames" : stamp(p.last),
        frames: p.count,
      }).filter(([,value]) => value != null))),
      actions,
      full,
    ]);
  } catch (e) {
    if (revision === detailRevision) showResult(e.message);
  }
}
function streamLabels(streams) {
  const list = el("div", null, "stream-labels");
  if (!streams) return list;
  const labels = [];
  for (const [key, text] of Object.entries({
    reporting: "Reports", setbacks: "Setbacks", block_cache: "Blocks",
    status_cache: "Status", presence: "Devices",
  })) if (streams[key]) labels.push(text);
  for (const [name, mask] of [["Trace", streams.trace_mask], ["Errors", streams.error_mask]]) {
    const ports = [0, 1, 2, 3, 4].filter(i => mask & (1 << i));
    if (mask & 32) ports.push("GW");
    if (ports.length) labels.push(name + " · " + ports.join(", "));
  }
  if (!labels.length) list.append(el("span", "None", "meta"));
  else for (const label of labels) list.append(el("span", label));
  return list;
}
function renderClients(c, online, clients, subscriptions, requested) {
  const peers = online ? clients : null;
  const streams = $("#gateway-streams");
  streams.hidden = !online || !subscriptions;
  if (!streams.hidden) streams.replaceChildren(
    el("strong", "MCU enabled"), streamLabels(subscriptions),
    el("strong", "Clients request"), streamLabels(requested),
  );
  const count = $("#link-client-count");
  count.textContent = peers ? number(peers.length) : "–";
  count.classList.toggle("online", Boolean(peers?.length));
  rows(
    $("#link-client-rows"),
    peers ?? [],
    !online ? "Gateway offline" : !peers
      ? "Client presence unavailable" : "Waiting for announcements",
    5,
    (peer) => {
      const app = el("strong", peer.application);
      if (peer.local) app.append(el("span", "This dashboard", "badge online"));
      return [app, peer.version, el("code", peer.id), stamp(peer.last_seen), streamLabels(peer.wants)];
    },
  );
  clientInspector.update(c);
  const live = c?.active ?? [],
    recent = c?.recent ?? [];
  $("#client-listener").textContent = !connected
    ? "Disconnected"
    : !c?.listening
      ? "Disabled"
      : c.available
        ? "Listening"
        : "Waiting for gateway";
  $("#client-binding").textContent = c?.listening
    ? `TCP · ${c.host.includes(":") ? "[" + c.host + "]" : c.host}:${c.port}`
    : "";
  $("#client-active").textContent = number(live.length);
  $("#client-total").textContent = number(c?.total ?? 0);
  const label = (s) => (s ? tidy(s.toLowerCase()) : null);
  rows(
    $("#client-rows"),
    live,
    "No compatibility clients connected",
    8,
    (p) => [
      p.peer,
      stamp(p.connected),
      number(p.received),
      number(p.sent),
      number(p.filtered),
      label(p.last_request),
      label(p.last_reply),
      p.activity ? stamp(p.activity) : null,
    ],
    (p) => clientInspector.choose(p.id),
  );
  rows(
    $("#client-history"),
    recent,
    "No recent disconnects",
    5,
    (p) => [
      p.peer,
      stamp(p.closed),
      number(p.received),
      number(p.sent),
      p.reason,
    ],
    (p) => clientInspector.choose(p.id),
  );
}

function arenaUsage(cache) {
  const free = cache.payload_capacity - cache.payload_used;
  if (!cache.arena_capacity) return number(free) + " bytes free";
  const usage = el("div", null, "status-usage");
  const meter = el("meter");
  meter.setAttribute("aria-label", "Shared device SRAM used");
  meter.max = cache.arena_capacity;
  meter.value = meter.max - free;
  usage.append(el("span", "Used"), meter, el("b", Math.round(100 * meter.value / meter.max) + "%"),
    el("span", number(free) + " of " + number(meter.max) + " bytes free", "status-families"));
  return usage;
}

function statusUsage(cache) {
  const usage = el("div", null, "status-usage");
  const families = [
    ["snowmelt", "Snowmelt"], ["io", "I/O"], ["air", "Air"],
    ["demand", "Demand"], ["plant", "Plant"], ["line", "Line"], ["other", "Other"],
  ];
  usage.append(el("b", number(cache.used) + " samples", "status-families"));
  const counts = diagnosticCounts(families.map(([key, label]) => [label, cache.families[key]]));
  if (counts.childElementCount) usage.append(counts);
  return usage;
}

function diagnosticCounts(groups) {
  const counts = el("div", null, "status-families");
  for (const [label, count] of groups) {
    if (!count) continue;
    const item = el("span", label + " ");
    item.append(el("b", number(count)));
    counts.append(item);
  }
  return counts;
}

function readDifferences(changes) {
  const telemetry = changes.filter(c => c.category === "telemetry").length;
  const settings = changes.filter(c => c.category === "setting_candidate").length;
  return diagnosticCounts([
    ["Telemetry", telemetry],
    ["Possible settings", settings],
    ["Other", changes.length - telemetry - settings],
  ]);
}

function renderDiagnostics() {
  const st = state.status,
    facts = $("#facts"),
    arena = st.status_cache || st.block_cache;
  $("#device-presence").hidden = !st.presence;
  if (st.presence) {
    const rows = st.presence_devices || [];
    $("#presence-total").textContent = rows.length === 1 ? "1 source" : rows.length + " sources";
    $("#presence-rows").replaceChildren(...rows.map(p => {
      const tr = el("tr");
      const elapsed = Math.max(0,Math.floor(Date.now()/1000 - p.last_heard_at));
      const age = elapsed < 60 ? elapsed + " s ago" : elapsed < 3600
        ? Math.floor(elapsed/60) + " min ago" : Math.floor(elapsed/3600) + " h ago";
      const time = el("td",age);
      time.title = new Date(p.last_heard_at*1000).toLocaleString();
      const history = el("td",p.change === "returned" ? "Heard again" :
        p.prior_address_at != null ? "Previously recorded" :
        p.change === "new" ? "New this session" : "Seen by gateway");
      if (p.prior_address_at != null) history.title = "Address recorded " +
        new Date(p.prior_address_at*1000).toLocaleString();
      const source = el("th", [p.model && "tekmar " + p.model, p.software_version, p.key]
        .filter(Boolean).join(" · "));
      source.scope = "row";
      tr.append(source, el("td",p.ports.join(", ")),time,history);
      return tr;
    }));
  }
  if (st.connection === "online") {
    const settings = JSON.stringify([
      st.mode,
      st.errors,
      st.trace_ports,
      st.ack_ports,
      st.error_sources,
    ]);
    const form = $("#monitor-config");
    if (form.dataset.settings !== settings) {
      form.dataset.settings = settings;
      form.elements.mode.value = st.mode;
      form.elements.errors.checked = st.errors;
      for (const name of ["trace_ports", "ack_ports", "error_sources"])
        for (const input of form.querySelectorAll("input[name=" + name + "]"))
          input.checked = (st[name] || []).includes(Number(input.value));
    }
  }
  facts.replaceChildren();
  for (const [k, v] of [
    ["Connection", st.connection],
    ["Firmware", st.firmware],
    ["Revision", st.revision],
    ["Transport", st.transport ? st.transport + " · " + st.baudrate + " baud" : null],
    ["Mode", st.mode],
    ["Native capture", st.trace ? "Active" : "Off"],
    ["Frame log", st.frame_log?.read_only ? "Read-only archive" : st.frame_log?.enabled
      ? (st.frame_log.write_error || number(st.frame_log.written_this_run) + " written · " +
        number(st.frame_log.dropped_this_run) + " dropped")
      : "Off"],
    ...(st.frame_log?.database_bytes != null ? [
      ["Archive storage", (st.frame_log.database_bytes / MiB).toFixed(1) +
        (st.frame_log.retention_bytes ? " / " + number(st.frame_log.retention_bytes / MiB) : "") + " MiB"],
    ] : []),
    ["Error reporting", st.errors ? "Enabled" : "Off"],
    ...(arena ? [
      ["Shared device SRAM", arenaUsage(arena)],
    ] : []),
    ...(st.block_cache ? [
      ["Device block cache", number(st.block_cache.used) + " blocks · " +
        number(st.block_cache.payload_used) + " bytes"],
      ["Endpoints with confirmed alternate paths", number(st.block_cache.alias_groups)],
      ["Block cache since boot", number(st.block_cache.read_discoveries) +
        " changes found by reads · " + number(st.block_cache.missed_reports) +
        " reports not cached"],
      ...(st.block_cache.changes?.length ? [
        ["Recent read differences", readDifferences(st.block_cache.changes)],
      ] : []),
    ] : []),
    ...(st.status_cache ? [
      ["Operating cache", statusUsage(st.status_cache)],
      ["Operating sample storage", number(st.status_cache.payload_used) + " bytes"],
      ["Status retention", number(st.status_cache.evictions) + " evicted · " +
        number(st.status_cache.missed_reports) + " not retained"],
      ["Background status reads", number(st.status_cache.completed_probes)],
    ] : []),
    ...(st.presence ? [
      ["Cache evictions", number(st.presence.evicted_rows) + " blocks · " +
        number(st.presence.cache_evictions) + " devices"],
      ["Presence directory", number(st.presence.used) +
        " sources · " + number(st.presence.untracked_rx) + " RX not tracked"],
    ] : []),
    ["Capabilities", (st.features || []).map(tidy).join(", ")],
  ]) {
    const value = el("dd");
    value.append(v ?? "—");
    facts.append(el("dt", k), value);
  }
  const counters = [...state.counters].sort(
    (a, b) =>
      Number(b.count > 0) - Number(a.count > 0) ||
      b.last_seen_ms - a.last_seen_ms,
  );
  const groups = $("#errors");
  const sources = [
    "gateway",
    ...state.ports.map((p) => "port_" + p.port),
  ];
  for (const group of groups.querySelectorAll("[data-source]"))
    if (!sources.includes(group.dataset.source)) group.remove();
  for (const source of sources) {
    let group = groups.querySelector("[data-source=" + source + "]");
    if (!group) {
      group = el("section", null, "counter-group");
      group.dataset.source = source;
      const title = el(
        "h3",
        source === "gateway" ? "Gateway / UART" : "tN4 bus " + source.slice(-1),
      );
      const table = el("table"),
        heading = table.createTHead().insertRow();
      for (const label of ["Reason", "Count", "Last seen (ms)"])
        heading.append(el("th", label));
      table.createTBody();
      group.append(title, table);
      groups.append(group);
    }
    const items = counters.filter((item) => item.source === source);
    const signature = JSON.stringify(items);
    if (signature !== group.dataset.signature) {
      rows($("tbody", group), items, "Not reported", 3, (e) => [
        tidy(e.reason),
        countLabel(e.count),
        e.count === "0" ? "–" : e.last_seen_ms,
      ]);
      group.dataset.signature = signature;
    }
  }
}
function connect() {
  const ws = new WebSocket(
    (location.protocol === "https:" ? "wss:" : "ws:") +
      "//" +
      location.host +
      "/ws",
  );
  ws.onopen = () => {
    connected = true;
    retry = 500;
    render();
  };
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.type === "snapshot") snapshotReady = true;
    viewfinder.pinRevision(m.pins_revision);
    viewfinder.ports(m.ports.length ? m.ports.map(p => p.port) : [0, 1, 2, 3, 4]);
    const events = (m.type === "snapshot" ? [] : state.events)
      .concat(m.events)
      .slice(-1200);
    const patch = (key, list) => {
      const result = m.type === "snapshot" ? {} : state[key];
      Object.assign(result, m[key]);
      const keys = new Set(list.map((item) => item.key));
      for (const id of Object.keys(result))
        if (!keys.has(id)) delete result[id];
      return result;
    };
    Object.assign(state, m, {
      events,
      device_details: patch("device_details", m.devices),
    });
    updateBlockPanels();
    render({skipMonitor: paused});
  };
  ws.onclose = () => {
    connected = false;
    snapshotReady = false;
    updateBlockPanels();
    state.status.alert_inputs?.fill(null);
    render();
    setTimeout(connect, retry);
    retry = Math.min(8000, retry * 2);
  };
}
$("#pause").onclick = () => {
  paused = !paused;
  if (paused) shown = structuredClone(state);
  $("#pause").replaceChildren(icon(paused ? "play" : "pause"), ...(paused ? ["Paused"] : []));
  $("#pause").title = paused ? "Resume monitor display" : "Pause monitor display";
  $("#pause").setAttribute("aria-label", $("#pause").title);
  $("#pause").setAttribute("aria-pressed", String(paused));
  render();
};
$("#search").oninput = render;
$("#export").onclick = () => {
  const blob = new Blob(
    [
      displayedEvents()
        .map((e) => JSON.stringify(e))
        .join("\n") + "\n",
    ],
    { type: "application/x-ndjson" },
  );
  const a = el("a");
  a.href = URL.createObjectURL(blob);
  a.download = "tekmar-tn4-trace.ndjson";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
};
$$("[data-close]").forEach(
  (b) => (b.onclick = () => b.closest("dialog").close()),
);
$("#operator").onclick = () => {
  if (key) {
    key = "";
    $("#operator").replaceChildren(icon("lock-keyhole"), "Unlock controls");
  } else $("#auth").showModal();
};
async function post(url, body, k = key) {
  const r = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: "Bearer " + k,
    },
    body: JSON.stringify(body),
  });
  const v = await r.json();
  if (!r.ok)
    throw Error(
      Array.isArray(v.detail)
        ? v.detail.map((error) => error.msg).join("; ")
        : String(v.detail || "Operation failed"),
    );
  return v;
}
$("#auth-form").onsubmit = async (e) => {
  e.preventDefault();
  const k = e.target.elements.key.value;
  try {
    await post("/api/operator", {}, k);
    key = k;
    e.target.reset();
    $("#auth-error").textContent = "";
    $("#operator").replaceChildren(icon("unlock-keyhole"), "Lock controls");
    $("#auth").close();
  } catch (err) {
    $("#auth-error").textContent = err.message;
  }
};
function showResult(output) {
  $("#output").hidden = false;
  $("#result").replaceChildren(
    typeof output === "object" && output !== null
      ? facts(output)
      : el("p", String(output)),
  );
}
$("#dismiss-output").onclick = () => ($("#output").hidden = true);
function canRun(report) {
  if (catalog.locked && !key) {
    $("#auth").showModal();
    return false;
  }
  if (busy) {
    const message = "Another operation is in progress.";
    if (report) report(null, message);
    else showResult(message);
    return false;
  }
  return true;
}
function review(payload, {valid, report, displayUnit} = {}) {
  if (!canRun(report)) return;
  pending = {payload, valid, report};
  const settings = { ...payload.values };
  delete settings.owner;
  if (payload.name === "device-setting") {
    const {address, setting, setback, value} = settings, isMode = setting === "mode";
    const temp = ["heat", "cool", "floor", "target"].includes(setting);
    const period = Object.keys(catalog.setbacks).find(k => catalog.setbacks[k] === setback)?.toLowerCase();
    const preview = el("section", null, "setting-review");
    preview.append(el("h3", adjustmentLabels[setting]), el("strong", isMode ? tidy(value) :
      temp ? settingTemperature(value, displayUnit) : value + "%"),
    el("small", ["tHA " + address, !isMode && !setting.startsWith("humidity") && period ? periodName(period) : ""].filter(Boolean).join(" · ")));
    $("#review").replaceChildren(preview);
  } else {
    $("#review").replaceChildren(facts({
      operation: payload.name,
      ...settings,
      ...(payload.args?.length ? { arguments: payload.args.join(" ") } : {}),
    }));
  }
  $("#confirm").showModal();
}
$("#execute").onclick = () => {
  const request = pending;
  pending = null;
  $("#confirm").close();
  if (!request) return;
  if (request.valid && !request.valid()) {
    request.report(null, "Setting is no longer current. Review the latest value.");
    return;
  }
  runOperation({ ...request.payload, confirmed: true }, request.report);
};
$("#confirm").addEventListener("close", () => { if (!$("#confirm").open) pending = null; });
async function runOperation(op, report = null) {
  if (!canRun(report)) return;
  if (!report) showResult("Operation in progress…");
  try {
    const res = await operatorPost("/api/operations", op);
    if (report) report(res.result, null);
    else showResult(res.result);
  } catch (err) {
    if (report) report(null, err.message);
    else showResult(err.message);
  }
}
async function operatorPost(url, data) {
  busy = true;
  updateRefreshButtons();
  try {
    return await post(url, data);
  } finally {
    busy = false;
    updateRefreshButtons();
  }
}
function mask(name) {
  return $$('input[name="' + name + '"]:checked').map((input) =>
    Number(input.value),
  );
}
$("#monitor-config").onsubmit = (e) => {
  e.preventDefault();
  const f = e.target.elements;
  review({
    name: "monitor",
    values: {
      mode: f.mode.value,
      errors: f.errors.checked,
      trace_ports: mask("trace_ports"),
      ack_ports: f.mode.value === "raw" ? mask("ack_ports") : [],
      error_sources: mask("error_sources"),
    },
  });
};
$("#trace-state").onclick = () => review({ name: "trace-state" });
$("#read-error").onsubmit = (e) => {
  e.preventDefault();
  const f = e.target.elements;
  review({
    name: "error-read",
    values: { source: Number(f.source.value), reason: f.reason.value },
  });
};
let readTransaction, readRaw, readTool;
function trpcFields() {
  readTransaction = transactionEditors(
    $("#trpc-fields"),
    $("#trpc").elements.method.value,
    catalog,
    state.devices,
  );
}
$("#trpc").elements.method.onchange = trpcFields;
$("#trpc").onsubmit = (e) => {
  e.preventDefault();
  const f = e.target.elements;
  if (readTransaction)
    review({
      name: "trpc",
      apply: f.service.value === "update",
      values: {
        service: f.service.value,
        method: f.method.value,
        fields: readTransaction(),
      },
    });
};
$("#raw").onsubmit = (e) => {
  e.preventDefault();
  if (readRaw)
    review({
      name: "raw-send",
      apply: true,
      values: { port: Number(e.target.elements.port.value), hex: readRaw() },
    });
};
function commandHelp(peer) {
  const form = $("#catalog"),
    c = catalog.commands.find((c) => c.name === form.elements.command.value);
  $("#tool-apply").hidden = !c?.can_apply;
  const buses = state.ports.map(({port}) => [port, busLabel(port)]);
  readTool = c ? toolEditors($("#tool-fields"), c, catalog, peer, buses) : null;
}
$("#catalog").elements.command.onchange = () => commandHelp();
$("#catalog").onsubmit = (e) => {
  e.preventDefault();
  if (!readTool) return;
  try {
    review({
      name: e.target.elements.command.value,
      args: readTool(),
      apply: e.submitter?.value === "apply",
    });
  } catch (err) {
    showResult(err.message);
  }
};
function configurePortControls(indices) {
  const masks = $("#masks"), key = [state.status.model, ...indices].join(",");
  if (masks.dataset.ports === key) return;
  masks.dataset.ports = key;
  masks.replaceChildren();
  delete $("#monitor-config").dataset.settings;
  const ports = indices.map((p) => [p, busLabel(p)]);
  for (const [name, title, options, checked] of [
    ["trace_ports", "Normal trace", ports, true],
    ["ack_ports", "Raw link ACK", ports, false],
    ["error_sources", "Error sources", [...ports, [5, "Gateway"]], true],
  ]) {
    const row = el("fieldset", null, "mask");
    row.append(el("legend", title));
    for (const [port, label] of options) {
      const wrap = el("label", null, "check"),
        box = el("input");
      box.type = "checkbox";
      box.name = name;
      box.value = port;
      box.checked = checked;
      wrap.append(box, document.createTextNode(label));
      row.append(wrap);
    }
    masks.append(row);
  }
  choose($("#raw").elements.port, ports);
  choose($("#read-error select[name=source]"), [...ports, [5, "Gateway"]]);
  $("#read-error").elements.source.onchange?.();
  if (catalog.commands.length) commandHelp();
}
async function init() {
  connect();
  try {
    const res = await fetch("/api/catalog");
    catalog = await res.json();
    if (Viewfinder.linked()) setPage("viewfinder");
    if (catalog.live === false) {
      for (const el of $$("[data-live-only]")) el.hidden = true;
      if (!Viewfinder.linked()) setPage(defaultPage());
      return;
    }
    if (location.hash === "#wiring") setPage("wiring");
    $("#operator").hidden = !catalog.locked;
    $("#access-status").hidden = catalog.locked;
    choose(
      $("#trpc select[name=method]"),
      catalog.methods.map((m) => [m, tidy(m)]),
    );
    trpcFields();
    readRaw = rawEditor($("#raw-fields"), catalog);
    function reasons() {
      const host = $("#read-error").elements.source.value === "5";
      choose(
        $("#read-error").elements.reason,
        catalog.reasons
          .filter((r) => /^(UART_|TPCK_|ADDRESS_NOTICE)/.test(r) === host)
          .map((r) => [r, tidy(r)]),
      );
    }
    $("#read-error").elements.source.onchange = reasons;
    reasons();
    const select = $("#catalog").elements.command;
    for (const group of [...new Set(catalog.commands.map((c) => c.group))]) {
      const g = el("optgroup");
      g.label = group;
      for (const c of catalog.commands.filter((c) => c.group === group))
        g.append(new Option(c.name, c.name));
      select.append(g);
    }
    commandHelp();
    render();
  } catch (err) {
    showResult(err.message);
  }
}
init();
