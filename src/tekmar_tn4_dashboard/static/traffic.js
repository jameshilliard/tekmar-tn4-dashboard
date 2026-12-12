const readers = new WeakMap(), active = new Map();
const visible = panel => panel.isConnected && !document.hidden && !panel.closest("[hidden], dialog:not([open])");

export function syncTrafficPanels() {
  for (const [panel, controller] of active) {
    if (visible(panel)) continue;
    controller.abort();
    active.delete(panel);
  }
  for (const panel of document.querySelectorAll(".traffic-panel")) {
    if (active.has(panel) || !visible(panel)) continue;
    const controller = new AbortController();
    active.set(panel, controller);
    readers.get(panel)(controller.signal);
  }
}
document.addEventListener("visibilitychange", syncTrafficPanels);
document.addEventListener("close", syncTrafficPanels, true);
const node = (tag, text) => {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  return el;
};
const maximum = 0xffffffff;
export function countLabel(value, saturated = Number(value) === maximum) {
  return Number(value).toLocaleString() + (saturated ? "+" : "");
}
function direction(label, total, outcomes, subset, note) {
  const group = node("section"), heading = node("h5", label), bar = node("div"), key = node("div");
  group.className = "traffic-direction"; group.setAttribute("aria-label", label);
  bar.className = "traffic-bar"; bar.setAttribute("aria-hidden", "true");
  key.className = "traffic-key";
  const saturated = total === maximum || outcomes.some(([, n]) => Number(n) === maximum);
  const value = node("strong", countLabel(total, saturated));
  if (value.textContent.length > 16) value.className = "wide-count";
  group.append(heading, value, bar, key);
  for (const [name, value, style] of outcomes) {
    if (value == null) continue;
    const count = Number(value), item = node("span", name + " " + countLabel(count));
    item.dataset.outcome = style; key.append(item);
    if (total && count) {
      const part = node("i");
      part.dataset.outcome = style;
      part.style.flexGrow = String(count * 10000 / total);
      bar.append(part);
    }
  }
  if (subset != null) group.append(node("small", countLabel(subset) + " " + note));
  return group;
}
function flows(rows) {
  const wrap = node("div");
  if (!rows.length) wrap.append(node("small", "No tracked devices"));
  for (const r of rows) {
    const flow = node("div"); flow.className = "traffic-flow";
    if (r.label) flow.append(node("h4", r.label));
    flow.append(direction("RX frames", Number(r.rx_valid) + Number(r.rx_invalid ?? 0),
      [["Valid", r.rx_valid, "valid"], ["Invalid", r.rx_invalid, "error"]], r.rx_untracked, "untracked"),
    direction("TX attempts", Number(r.tx_attempts), [["ACK", r.tx_ack, "ack"], ["No ACK", r.tx_no_ack, "no-ack"],
      ["Failed", r.tx_failed, "error"]], r.tx_unattributed, "unattributed"));
    wrap.append(flow);
  }
  return wrap;
}
export function trafficPanel(path = null, nameFor = () => null) {
  const panel = node("section"),
    heading = node("h3", path ? "Device route traffic" : "Traffic since gateway boot"),
    result = node("div", "Reading counters…");
  panel.className = "traffic-panel";
  panel.append(heading, result);
  const url = path
    ? "/api/traffic/" + [path.port, path.subnet, path.node].join("/")
    : "/api/traffic/ports";
  async function fetchData(url, signal) {
    const response = await fetch(url, {signal});
    if (!response.ok)
      throw Error(
        response.status === 409
          ? "Counters unavailable on this gateway"
          : "Could not read gateway counters",
      );
    return response.json();
  }
  readers.set(panel, signal => {
    let timer;
    signal.addEventListener("abort", () => clearTimeout(timer), {once: true});
    async function tick() {
      try {
        const data = await fetchData(url, signal);
        if (signal.aborted) return;
        result.replaceChildren(
          data == null
            ? node("small", "Path not tracked")
            : flows(
                path
                  ? [{...data, label: path.key}]
                  : data.map((r) => ({ ...r, label: "Bus " + r.port })),
              ),
        );
      } catch (err) {
        if (!signal.aborted) result.textContent = err.message;
      }
      if (!signal.aborted) timer = setTimeout(tick, 10000);
    }
    tick();
  });
  if (!path) {
    const button = node("button", "Read tracked routes"),
      devices = node("div");
    button.type = "button";
    button.onclick = async () => {
      const signal = active.get(panel)?.signal;
      if (!signal) return;
      button.disabled = true;
      try {
        const rows = await fetchData("/api/traffic/devices", signal);
        if (signal.aborted) return;
        devices.replaceChildren(
          flows(
            rows.map((r) => {
              const key =
                r.port +
                ":" +
                [r.subnet, r.node]
                  .map((n) => n.toString(16).padStart(2, "0").toUpperCase())
                  .join(":");
              return { ...r, label: nameFor(key) || key };
            }),
          ),
        );
      } catch (err) {
        if (!signal.aborted) devices.textContent = err.message;
      } finally {
        button.disabled = false;
      }
    };
    panel.append(button, devices);
  }
  return panel;
}
