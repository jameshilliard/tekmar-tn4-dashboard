import { temperatureText } from "./temperature.js";

// Presentation colors distinguish buses, not the insulation on a real cable.
const colors = ["#086bad", "#018265", "#854ab9", "#ae5418", "#b23669"];
const ink = "#1b302c", muted = "#526760";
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

function terminals(bus, expansion) {
  if (bus.common_terminal == null) return bus.label;
  const to = label => expansion ? " → " + expansion + " " + label : "";
  return bus.label + ": " + bus.common_terminal + " C" + to("C") +
    " · " + bus.tn4_terminal + " tN4" + to("tN4");
}

function linkSource(g, name, source, port, open) {
  g.setAttribute("role", "button");
  g.setAttribute("tabindex", "0");
  g.setAttribute("aria-label", name);
  g.dataset.source = source.key;
  g.dataset.port = port;
  draw(g, "title", {}, name);
  g.onclick = () => open(source);
  g.onkeydown = e => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      open(source);
    }
  };
}

function drawSource(parent, x, y, bus, source, wide, open) {
  const secondary = source.port !== bus.port;
  wire(parent, `M${x} ${y}v26`, colors[bus.port], secondary);
  dot(parent, x, y, 3, colors[bus.port]);
  const addr = address(source);
  const name = [
    source.model && "tekmar " + source.model, family(source), source.master_loop, source.software_version,
    source.address != null && "tHA " + source.address, addr,
    secondary ? "Primary bus " + source.port : terminals(bus, source.expansion),
    source.also_received_on.length && "Also received on " + source.also_received_on.join(", "),
  ].filter(Boolean).join(" · ");
  const g = draw(parent, "g", { transform: `translate(${x},${y + 26})` });
  linkSource(g, name, source, bus.port, open);
  box(g, -41, -4, wide ? 215 : 82, 102, "transparent");
  const thermo = source.family === "thermostat";
  const w = thermo ? 64 : 78;
  const face = box(g, -w/2, 0, w, 57, "#eff3f1", "#768982", thermo ? 7 : 3);
  face.classList.add("housing");
  if (secondary) face.setAttribute("stroke-dasharray", "4 2");
  label(g, 0, 15, source.model || "tN4", 12, ink, 750, "middle");
  box(g, 4 - w/2, 20, w - 8, 21, thermo ? "#d8e8d0" : "#d2e6ee", "#a3b6ac", 2);
  const screen = source.expansion || source.master_loop || (thermo ? "--" : family(source));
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
}

function drawBus(parent, bus, entries, total, y, panel, width, groups, open) {
  const color = colors[bus.port], pin = panel - 8;
  const group = draw(parent, "g", { "data-bus": bus.port });
  const top = y - 21;
  const compact = width < 540;
  // A shared controller occupies the final row only. Earlier rows can use
  // the full width, except for leads passing through an intermediate bus.
  let start = panel + 12;
  let tail = start;
  for (const g of groups) {
    if (bus.port > g.top && bus.port < g.bottom) start = g.right;
    if (bus.port === g.top) tail = g.right;
  }
  tail = Math.max(start, tail);
  const capacity = x => Math.max(1, Math.floor((width - x) / (compact ? 86 : 104)));
  const before = Math.ceil(Math.max(0, entries.length - capacity(tail)) / capacity(start));
  const lines = before + 1;
  const height = total ? lines * rowHeight : 58;
  box(group, 0, top, panel, height, "#edf2ef", edge);
  box(group, 0, top, 4, height, color);
  label(group, 10, y + 4, bus.label, compact ? 11 : 14, color, 750);
  label(group, 10, y + 24, total + (total === 1 ? " path" : " paths"), 11, muted);
  if (total) {
    const count = label(group, 10, y + 42, "", compact ? 10 : 11, muted);
    count.setAttribute("data-count", bus.port);
    count.setAttribute("font-family", mono);
  }
  const connector = draw(group, "g", {});
  draw(connector, "title", {}, terminals(bus));
  dot(connector, pin, y, 7, color);
  dot(connector, pin, y, 3, "white");
  const trunk = panel + 6;
  const last = y + before * rowHeight;
  if (total) wire(group, `M${pin + 6} ${y}H${trunk}V${last}`, color);
  else label(group, start, y + 5, "No mapped paths", width - start < 110 ? 9 : 12, muted);
  const tailSize = Math.min(capacity(tail), Math.floor(entries.length / lines));
  const rest = entries.length - tailSize;
  const columns = before ? Math.ceil(rest / before) : tailSize;
  let offset = 0;
  for (let i = 0; i < lines && offset < entries.length; i++) {
    const line = y + i * rowHeight;
    const end = i === before ? entries.length : Math.ceil((i + 1) * rest / before);
    const x = i === before ? tail : start;
    const room = (width - x) / (x === start ? columns : tailSize);
    const wide = room >= widePitch;
    const pitch = Math.min(room, wide ? 288 : 150);
    const tapX = j => Math.round(x + j * pitch + (wide ? 51 : pitch / 2));
    wire(group, `M${trunk} ${line}H${tapX(end - offset - 1)}`, color);
    for (let j = offset; j < end; j++)
      drawSource(group, tapX(j - offset), line, bus, entries[j], wide, open);
    offset = end;
  }
  return { first: y, last, height };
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

// A single enclosure has two independent source keys. Draw the taps on the
// last line of the upper bus and the first line of the lower bus, even when
// the source rows wrap. Only the selected primary bus gets a physical line.
function drawController(svg, group, buses, lines, lane, panel, all, open) {
  const {ends, x, top} = group;
  const y = lines.get(top).last + 9;
  const width = lane - 35;
  const body = draw(svg, "g", {"data-controller": ends[0].model});
  box(body, x, y, width, 112, "#e4ece8", "#75867e", 5);
  label(body, x + 8, y + 17, ends[0].model, 14, ink, 750);
  label(body, x + width - 8, y + 16, ends[0].software_version, 11, muted, 600, "end");
  for (const [i, source] of ends.entries()) {
    const bus = buses.find(b => b.port === source.port);
    const line = lines.get(source.port);
    const extra = source.also_received_on;
    const alternate = !line && all && extra.includes(top);
    const color = colors[source.port];
    const cy = y + 43 + i * 42;
    const pin = x + width;
    if (line) {
      const joint = pin + (i ? 21 : 10);
      const ty = source.port === top ? line.last : line.first;
      wire(body, `M${panel + 6} ${ty}H${joint}`, color);
      const lead = `M${pin} ${cy}H${joint}V${ty}`;
      // Crossing the other expansion lead is not a junction.
      wire(body, lead, paper, false, 6);
      wire(body, lead, color);
      dot(body, joint, ty, 3, color);
    }
    const g = draw(body, "g", {opacity: line || alternate ? 1 : 0.48});
    if (line || alternate) {
      const name = [
        "tekmar " + source.model, source.master_loop, address(source),
        terminals(bus, source.expansion), "Also received on " + extra.join(", "),
      ].join(" · ");
      linkSource(g, name, source, alternate ? top : source.port, open);
    }
    const socket = box(g, x + 4, cy - 19, width - 8, 38, "white", color, 3);
    socket.classList.add("housing");
    if (alternate) socket.setAttribute("stroke-dasharray", "4 2");
    label(g, x + 9, cy - 4, source.expansion, 11, color, 750);
    label(g, pin - 10, cy - 4, "B" + source.port, 11, color, 700, "end");
    label(g, x + 9, cy + 11, address(source), 10, muted).setAttribute("font-family", mono);
    if (all) {
      const rx = extra.length === 1 ? "+RX B" + extra[0] : "+" + extra.length + " RX";
      label(g, pin - 10, cy + 11, rx, 10, muted, 600, "end");
    } else if (width >= 120) {
      label(g, pin - 10, cy + 11, source.master_loop, 10, muted, 600, "end");
    }
    dot(g, pin, cy, 4, color);
  }
}

function diagram(map, port, all, width, open) {
  const compact = width < 540;
  const panel = compact ? 78 : 126;
  const lane = compact ? 132 : 174;
  const groups = [];
  const grouped = new Set();
  for (const keys of map.inferred_controllers) {
    const ends = keys.map(key => map.sources.find(s => s.key === key));
    if (port !== "" && !ends.some(s => s.port === Number(port) ||
        (all && s.also_received_on.includes(Number(port))))) continue;
    const ports = port === "" ? ends.map(s => s.port) : [Number(port)];
    const x = panel + 12 + groups.length * lane;
    groups.push({ends, x, right: x + lane, top: Math.min(...ports), bottom: Math.max(...ports)});
    for (const key of keys) grouped.add(key);
  }
  width = Math.max(width, panel + 12 + groups.length * lane + 86);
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
  label(svg, 10, 27, compact ? "tekmar" : "tekmar " + (map.model ?? "tN4"), 16, "white", 650);
  label(svg, 10, 47, compact ? (map.model ?? "tN4") : "tN4 gateway", 13, "#bfdfd1", 650);
  const title = {presence: "MCU presence", inventory: "tHA inventory", trace: "Trace sources"}[map.basis];
  label(svg, panel + 14, 26, title, 13, ink, 700);
  label(svg, panel + 14, 46, all ? "All RX paths" : "Primary paths", 12, muted);
  if (width >= 600) {
    const x = panel + 175;
    for (const [i, text] of ["tN4 bus (C + tN4)", "Additional RX"].entries()) {
      const px = x + 158 * i;
      wire(svg, `M${px} 33h22`, colors[1], i === 1);
      label(svg, px + 29, 37, text, 12, muted);
    }
  }
  let y = 65;
  const lines = new Map();
  for (const bus of map.buses) {
    if (port !== "" && bus.port !== Number(port)) continue;
    const entries = map.sources.filter(s => s.port === bus.port);
    if (all) entries.push(...map.sources.filter(s => s.also_received_on.includes(bus.port)));
    const separate = entries.filter(s => !grouped.has(s.key));
    const line = drawBus(svg, bus, separate, entries.length, y + 21, panel, width, groups, open);
    lines.set(bus.port, line);
    y += line.height;
  }
  for (const g of groups) drawController(svg, g, map.buses, lines, lane, panel, all, open);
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
    const focused = this.sheet.querySelector("[data-source]:focus");
    const svg = diagram(map, port, this.all, Math.max(270, this.width), this.open);
    this.sheet.replaceChildren(svg);
    this.refresh(svg);
    if (focused?.dataset.source) {
      const source = [...svg.querySelectorAll("[data-source]")].find(
        item => item.dataset.source === focused.dataset.source &&
          item.dataset.port === focused.dataset.port);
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
