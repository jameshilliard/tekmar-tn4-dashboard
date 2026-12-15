import { temperatureText } from "./temperature.js";

// Presentation colors distinguish buses, not the insulation on a real cable.
const colors = ["#086bad", "#018265", "#854ab9", "#ae5418", "#b23669"];
const ink = "#1b302c", muted = "#526760", common = "#687a83";
const paper = "#fcfdfc", edge = "#cfdbd5";
const mono = "ui-monospace, Consolas, monospace";
const ns = "http://www.w3.org/2000/svg";
const rowHeight = 142;
const widePitch = 226;

function draw(parent, tag, attrs, text) {
  const node = document.createElementNS(ns, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text != null) node.textContent = text;
  parent?.append(node);
  return node;
}
function label(parent, x, y, text, size = 12, fill = ink, weight = 500, anchor = "start") {
  return draw(parent, "text", {
    x, y, fill, "font-size": size, "font-weight": weight, "text-anchor": anchor,
  }, text);
}
function box(parent, x, y, width, height, fill, stroke = "none", rx = 0) {
  return draw(parent, "rect", { x, y, width, height, rx, fill, stroke });
}
function wire(parent, d, stroke, dashed = false, width = 2) {
  return draw(parent, "path", {
    d, stroke, fill: "none", "stroke-width": width,
    "stroke-dasharray": dashed ? "5 4" : "none",
  });
}
function dot(parent, cx, cy, r, fill) {
  draw(parent, "circle", { cx, cy, r, fill });
}
function screw(parent, x, y) {
  dot(parent, x, y, 7, "#52615e");
  dot(parent, x, y, 5.5, "#e2e7e5");
  wire(parent, `M${x - 3} ${y + 3}l6 -6`, "#687775", false, 1.5);
}

function address(source) {
  const hex = n => n.toString(16).toUpperCase().padStart(2, "0");
  if (source.node == null) return "Inventory";
  return hex(source.subnet) + ":" + hex(source.node);
}
function family(source) {
  switch (source.family) {
    case "reset_control": return "Control path";
    case "snowmelt_control":
    case "snowmelt": return "Snow melt";
    case "thermostat": return "Thermostat";
    default: return source.model ? "Module" : "Source";
  }
}

// Both conductors tap the same bus. A small break at the crossing keeps
// a C tap visually distinct from a junction on the tN4 line.
function tap(parent, x, y, color, secondary) {
  wire(parent, `M${x + 6} ${y + 9}v10`, paper, false, 6);
  for (const [tx, ty, stroke] of [[x + 6, y, common], [x - 6, y + 14, color]]) {
    wire(parent, `M${tx} ${ty}V${y + 33}`, stroke, secondary);
    dot(parent, tx, ty, 3, stroke);
  }
}

function drawSource(parent, x, y, bus, source, wide, open) {
  const secondary = source.port !== bus.port;
  tap(parent, x, y, colors[bus.port], secondary);
  const addr = address(source);
  const name = [
    source.model && "tekmar " + source.model, family(source), source.master_loop, source.software_version,
    source.address != null && "tHA " + source.address, addr,
    "Primary bus " + source.port,
    source.also_received_on.length && "Also received on " + source.also_received_on.join(", "),
  ].filter(Boolean).join(" · ");
  const g = draw(parent, "g", {
    transform: `translate(${x},${y + 33})`, role: "button", tabindex: "0",
    "aria-label": name, "data-source": source.key,
  });
  draw(g, "title", {}, name);
  box(g, -41, -4, wide ? 215 : 82, 102, "transparent");
  const thermo = source.family === "thermostat";
  const w = thermo ? 64 : 78;
  const face = box(g, -w/2, 0, w, 57, "#eff3f1", "#768982", thermo ? 7 : 3);
  face.classList.add("housing");
  if (secondary) face.setAttribute("stroke-dasharray", "4 2");
  label(g, 0, 15, source.model || "tN4", 12, ink, 750, "middle");
  box(g, 4 - w/2, 20, w - 8, 21, thermo ? "#d8e8d0" : "#d2e6ee", "#a3b6ac", 2);
  const screen = source.master_loop || (thermo ? "--" : family(source));
  const lcd = label(g, 0, 34, screen, thermo ? 12 : 10, "#204336", 650, "middle");
  if (thermo) lcd.setAttribute("data-reading", source.key);
  if (thermo) {
    for (const left of [-17, -4, 9]) box(g, left, 47, 8, 3, "#94a49c", "none", 1);
  } else {
    for (let left = -30; left < 31; left += 6) box(g, left, 46, 3, 6, "#75867e");
  }
  const id = source.address == null ? addr : "tHA " + source.address;
  label(g, 0, 74, id, 12, ink, 700, "middle").setAttribute("font-family", mono);
  const caption = secondary ? "Primary B" + source.port
    : source.address == null ? family(source) : addr;
  label(g, 0, 89, caption, 11, secondary ? colors[source.port] : muted, 550, "middle");
  if (wide) {
    label(g, 52, 15, family(source), 14, ink, 700);
    label(g, 52, 33, source.software_version || (source.model ? "tekmar " + source.model : "Unidentified"), 12, muted);
    if (source.also_received_on.length)
      label(g, 52, 51, "RX buses " + [source.port, ...source.also_received_on].join(", "), 11, colors[bus.port], 600);
  }
  g.onclick = () => open(source);
  g.onkeydown = e => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      open(source);
    }
  };
}

function drawBus(parent, bus, rows, y, panel, pitch, open) {
  const color = colors[bus.port], pin = panel - 14;
  const group = draw(parent, "g", { "data-bus": bus.port });
  const top = y - 21;
  const height = rows.length ? rows.length * rowHeight : 61;
  box(group, 0, top, panel, height, "#edf2ef", edge);
  box(group, 0, top, 5, height, color);
  label(group, 12, y - 3, bus.label, panel < 150 ? 12 : 14, color, 750);
  const total = rows.flat().length;
  label(group, 14, y + 16, total + (total === 1 ? " path" : " paths"), 11, muted);
  if (total) {
    const count = label(group, 14, y + 50, "", 11, muted);
    count.setAttribute("data-count", bus.port);
    count.setAttribute("font-family", mono);
  }
  box(group, pin - 54, y - 12, 67, 40, "#d7e0dc", "#b3c2bb", 3);
  const terminals = [
    ["C" + bus.port, bus.common_terminal, common],
    ["tN4", bus.tn4_terminal, color],
  ];
  const start = panel + 30;
  const wide = pitch >= widePitch;
  const tapX = i => Math.round(start + i * pitch + (wide ? 51 : pitch / 2));
  for (const [i, [signal, terminal, stroke]] of terminals.entries()) {
    const ty = y + i * 14;
    label(group, pin - 49, ty + 4, signal, 10, ink, 650);
    label(group, pin - 11, ty + 4, terminal ?? "?", 11, ink, 750, "end");
    if (rows.length) {
      const trunk = start - (i ? 16 : 6);
      wire(group, `M${pin} ${ty}H${trunk}v${(rows.length - 1) * rowHeight}`, stroke);
      for (const [index, row] of rows.entries()) {
        const end = tapX(row.length - 1) + (i ? -6 : 6);
        const lineY = ty + index * rowHeight;
        if (i && index < rows.length - 1)
          wire(group, `M${start - 6} ${lineY - 4}v8`, paper, false, 6);
        wire(group, `M${trunk} ${lineY}H${end}`, stroke);
      }
    }
    screw(group, pin, ty);
  }
  if (!total) label(group, start, y + 12, "No mapped paths", 12, muted);
  for (const [index, row] of rows.entries()) {
    for (const [column, source] of row.entries())
      drawSource(group, tapX(column), y + index * rowHeight, bus, source, wide, open);
  }
  return height;
}

function drawAlerts(svg, alerts, width, y) {
  label(svg, 12, y + 22, "Alert inputs", 13, ink, 700);
  const w = Math.min(190, Math.floor((width - 16) / 3));
  for (const [i, a] of alerts.entries()) {
    const x = 8 + i * w;
    box(svg, x, y + 31, w - 5, 66, "#edf2ef", edge, 3);
    for (const [j, t] of a.terminals.entries()) {
      screw(svg, x + 11, y + 44 + j * 16);
      label(svg, x + 21, y + 48 + j * 16, t, 11);
    }
    label(svg, x + 42, y + 54, "IN " + a.input, 12, ink, 700);
    const state = a.active == null ? "Unknown" : a.active ? "Alert" : "Clear";
    label(svg, x + 8, y + 87, state, 12, a.active ? "#b42430" : muted, 600);
  }
}

function diagram(map, port, all, width, open) {
  const panel = width < 540 ? 140 : 172;
  const room = width - panel - 30;
  const columns = Math.max(1, Math.floor(room / (width < 540 ? 86 : 104)));
  const svg = draw(null, "svg", {
    width, "font-family": "system-ui,sans-serif", role: "group",
    "aria-label": "tN4 gateway terminal and route diagram",
  });
  const defs = draw(svg, "defs", {});
  const dots = draw(defs, "pattern", {id: "wiring-grid", width: 16, height: 16, patternUnits: "userSpaceOnUse"});
  dot(dots, 8, 8, 1, "#dfe8e2");
  box(svg, 0, 0, "100%", "100%", paper);
  box(svg, 0, 0, "100%", "100%", "url(#wiring-grid)");
  box(svg, 0, 0, panel, 65, "#213934");
  label(svg, 14, 27, "tekmar " + (map.model ?? "tN4"), 17, "white", 650);
  label(svg, 14, 47, "tN4 gateway", 12, "#bfdfd1");
  const title = {presence: "MCU presence", inventory: "tHA inventory", trace: "Trace sources"}[map.basis];
  label(svg, panel + 14, 26, title, 13, ink, 700);
  label(svg, panel + 14, 46, all ? "All RX paths" : "Primary paths", 12, muted);
  if (width >= 680) {
    const x = panel + 175;
    for (const [i, text] of ["Common (C)", "tN4", "Additional RX"].entries()) {
      const px = x + [0, 124, 197][i];
      wire(svg, `M${px} 33h22`, i ? colors[1] : common, i === 2);
      label(svg, px + 29, 37, text, 12, muted);
    }
  }
  let y = 65;
  for (const bus of map.buses) {
    if (port !== "" && bus.port !== Number(port)) continue;
    const entries = map.sources.filter(s => s.port === bus.port);
    if (all) entries.push(...map.sources.filter(s => s.also_received_on.includes(bus.port)));
    const rows = [];
    const across = entries.length ? Math.ceil(entries.length / Math.ceil(entries.length / columns)) : 1;
    const pitch = Math.min(room / across, room / across >= widePitch ? 288 : 150);
    for (let i = 0; i < entries.length; i += across) rows.push(entries.slice(i, i + across));
    y += drawBus(svg, bus, rows, y + 21, panel, pitch, open);
  }
  if (port === "" && map.alerts.length) {
    drawAlerts(svg, map.alerts, width, y);
    y += 108;
  }
  svg.setAttribute("height", y);
  svg.setAttribute("viewBox", `0 0 ${width} ${y}`);
  return svg;
}

function download(svg, model, caption) {
  const copy = svg.cloneNode(true);
  // The export is self-contained, with no clickable controls or external assets.
  for (const node of copy.querySelectorAll("[role=button]")) {
    node.removeAttribute("tabindex");
    node.removeAttribute("role");
  }
  const y = Number(copy.getAttribute("height"));
  const width = Number(copy.getAttribute("width"));
  copy.setAttribute("viewBox", `0 0 ${width} ${y + 47}`);
  copy.setAttribute("height", y + 47);
  label(copy, 10, y + 19, new Date().toISOString(), 11, muted);
  label(copy, 10, y + 36, caption, 12, ink);
  const blob = new Blob([new XMLSerializer().serializeToString(copy)], {type: "image/svg+xml"});
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "tekmar-" + (model ?? "tn4") + "-wiring.svg";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export class Wiring {
  constructor(root, open) {
    this.open = open;
    this.sheet = root.querySelector("#wiring-sheet");
    this.select = root.querySelector("#wiring-bus");
    this.total = root.querySelector("#wiring-total");
    this.download = root.querySelector("#wiring-download");
    this.controls = root.querySelectorAll("[data-paths]");
    this.all = false;
    for (const button of this.controls) button.onclick = () => {
      this.all = button.dataset.paths === "all";
      this.redraw();
    };
    this.select.onchange = () => this.redraw();
    this.download.onclick = () => {
      if (!this.map) return;
      const exportSheet = diagram(this.map, this.select.value, this.all, 1380, this.open);
      this.refresh(exportSheet);
      download(exportSheet, this.map.model, root.querySelector(".wiring-note").textContent);
    };
    new ResizeObserver(() => {
      if (this.sheet.clientWidth && this.sheet.clientWidth !== this.width) this.redraw();
    }).observe(this.sheet);
  }

  update(state, online) {
    this.state = state;
    const map = online && state.wiring?.buses.length ? state.wiring : null;
    if (map === this.map) {
      if (map) this.refresh(this.sheet);
      return;
    }
    this.map = map;
    this.download.disabled = !map;
    this.select.disabled = !map;
    const filter = this.select.value;
    this.select.replaceChildren(new Option("All buses", ""),
      ...(map?.buses ?? []).map(b => new Option(b.label, b.port)));
    if (map?.buses.some(b => String(b.port) === filter)) this.select.value = filter;
    if (map && map.basis !== "presence") this.all = false;
    this.redraw();
  }

  redraw() {
    this.width = this.sheet.clientWidth;
    const map = this.map;
    for (const button of this.controls) {
      button.disabled = !map || (button.dataset.paths === "all" && map.basis !== "presence");
      button.setAttribute("aria-pressed", (button.dataset.paths === "all") === this.all);
    }
    if (!map) {
      this.total.textContent = "";
      this.sheet.textContent = "Waiting for a connected gateway";
      return;
    }
    const port = this.select.value;
    const primary = map.sources.filter(s => port === "" || s.port === Number(port)).length;
    const extra = map.sources.reduce((n, s) => n + (port === ""
      ? s.also_received_on.length : Number(s.also_received_on.includes(Number(port)))), 0);
    this.total.textContent = primary + (map.basis === "presence" ? " primary" : " mapped") +
      (extra ? " · " + extra + " additional RX" : "");
    const focused = document.activeElement;
    const svg = diagram(map, port, this.all, Math.max(270, this.width), this.open);
    this.sheet.replaceChildren(svg);
    this.refresh(svg);
    if (focused?.dataset.source) {
      const source = [...svg.querySelectorAll("[data-source]")].find(
        item => item.dataset.source === focused.dataset.source &&
          item.parentNode.dataset.bus === focused.parentNode.dataset.bus);
      source?.focus({preventScroll:true});
    }
  }

  refresh(root) {
    const {ports, peers, devices} = this.state;
    const readings = new Map([...devices, ...peers.filter(p => p.node != null)].map(p => [p.key, p]));
    for (const lcd of root.querySelectorAll("[data-reading]")) {
      const d = readings.get(lcd.dataset.reading);
      const value = temperatureText(d?.temperature_f, d?.display_unit, true);
      if (lcd.textContent !== value) lcd.textContent = value;
    }
    for (const cell of root.querySelectorAll("[data-count]")) {
      const count = ports.find(p => p.port === Number(cell.dataset.count))?.rx;
      const value = count == null ? "" : "RX " + count;
      if (cell.textContent !== value) cell.textContent = value;
    }
  }
}
