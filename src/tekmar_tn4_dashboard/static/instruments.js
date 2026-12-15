import { wireDiagram } from "./wire.js";
import { parameters } from "./parameters.js";
import { temperatureText } from "./temperature.js";

const make = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};
const readable = (s) => String(s ?? "").replaceAll("_", " ");
export function instrument(d) {
  const type =
    d.family === "gateway"
      ? "gateway"
      : d.family === "snowmelt"
        ? "snow"
        : d.family === "thermostat" || d.temperature_f != null
          ? "thermo"
          : "module";
  const art = make(
    "span",
    "instrument " + type + (d.model === "553" ? " touch" : ""),
  );
  art.setAttribute("aria-hidden", "true");
  art.append(
    make("span", "case-label", d.model || "tN4"),
    make(
      "span",
      "lcd",
      d.temperature_f == null
        ? type === "gateway"
          ? (d.model ?? "tN4")
          : type === "snow"
            ? "MELT"
            : "—"
        : temperatureText(d.temperature_f, d.display_unit, true),
    ),
    make("span", "keys"),
    make("span", "pins"),
  );
  return art;
}
export function deviceCard(d, onClick, summary = []) {
  const b = make("button", "device-card");
  b.type = "button";
  b.setAttribute(
    "aria-label",
    "Open details for " +
      (d.model ? "tekmar " + d.model : readable(d.family)) +
      (d.software_version ? " · " + d.software_version : "") +
      (d.address == null ? "" : " · " + d.address),
  );
  b.title = b.getAttribute("aria-label");
  const text = make("span", "device-text");
  const heading = make("span", "device-heading");
  heading.append(
    make(
      "strong",
      "",
      d.model ? "tekmar " + d.model : readable(d.family || "Bus source"),
    ),
  );
  if (d.software_version)
    heading.append(make("small", "device-version", d.software_version));
  text.append(
    heading,
    make(
      "small",
      "",
      d.family === "gateway"
        ? "Interface gateway"
        : d.routes
          ? d.routes.map(p => p.master_loop + " · Bus " + p.port).join(" / ")
          : (d.address != null ? "tHA " + d.address + " · " : "") +
            (d.port == null ? "Inventory" : "Bus " + d.port) +
            (d.node == null
              ? ""
              : " · " +
                [d.subnet, d.node]
                  .map((v) => v.toString(16).toUpperCase().padStart(2, "0"))
                  .join(":")),
    ),
    make("span", "reading", d.routes ? "House Control" : readable(d.family || "Unidentified")),
  );
  if (summary.length)
    text.append(make("small", "device-summary", summary.join(" · ")));
  b.append(instrument(d), text);
  b.onclick = onClick;
  return b;
}
// Direction is relative to the gateway on the link shown in the active tab.
const route = {
  rx: "RX",
  tx: "TX",
  rx_invalid: "RX",
  host_tx: "RX",
  host_rx: "TX",
  port_error: "TX",
  report: "TX",
};
export function tracePath(e) {
  return route[e.direction] || "—";
}
export function verdict(e) {
  return (
    e.quality || (["system", "operator"].includes(e.layer) ? "info" : "partial")
  );
}
const qualityNames = {good: "Decoded", partial: "Partial", error: "Invalid", info: "Informational"};
export function qualityLabel(value) { return qualityNames[value] || "Unknown"; }
export function qualityFilter(select, changed) {
  select.replaceChildren(new Option("All statuses", ""),
    ...Object.entries(qualityNames).map(([value, name]) => new Option(name, value)));
  if (changed) select.addEventListener("change", changed);
  return select;
}
export function badge(e) {
  const grade = verdict(e);
  const value = ({good: "✓ ", partial: "? ", error: "× "}[grade] || "") + qualityLabel(grade);
  const flag = make("span", "verdict " + grade, value);
  flag.title = e.reason || qualityLabel(grade);
  return flag;
}
export function packet(e, inspect = false) {
  const grade = verdict(e),
    out = make("div", "packet " + grade),
    heading = make("div", "packet-title");
  heading.append(
    badge(e),
    ...(inspect ? [] : [make("b", "", readable(e.name))]),
    make(
      "small",
      "",
      e.layer.toUpperCase() +
        (e.service ? " / " + e.service : "") +
        (e.ack === true ? " · ACK" : e.ack === false ? " · NO ACK" : ""),
    ),
  );
  out.append(heading);
  if (e.notice) out.append(make("small", "reported-notice", e.notice));
  if (e.layout) out.append(wireDiagram(e, inspect));
  else if (e.fields && Object.keys(e.fields).length)
    out.append(parameters(e.fields));
  if (grade === "error" || grade === "partial")
    out.append(
      make("small", "explanation", e.reason || "Unrecognized payload"),
    );
  return out;
}
export function live(e, flow) {
  if (!e) {
    flow.textContent = "Waiting for traffic";
    return;
  }
  const grade = verdict(e);
  flow.className = "flow " + grade;
  if (!route[e.direction]) {
    flow.replaceChildren(make("b", "flow-tag", e.name + " · #" + e.seq));
    return;
  }
  const bus = ["rx", "tx", "rx_invalid"].includes(e.direction),
    back = ["host_rx", "rx", "rx_invalid", "report", "port_error"].includes(
      e.direction,
    );
  const line = (active) =>
    make(
      "span",
      "flow-link" + (active ? " lit" : ""),
      active ? (back ? "◀" : "▶") : "",
    );
  flow.replaceChildren(
    make("span", "station", "Host"),
    line(!bus),
    make("span", "station central", "Gateway"),
    line(bus),
    make("span", "station", e.port == null ? "tN4" : "Bus " + e.port),
    make("b", "flow-tag", tracePath(e) + " · #" + e.seq),
  );
}
