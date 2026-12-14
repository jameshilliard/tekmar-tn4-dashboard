import { badge, qualityFilter, qualityLabel, tracePath } from "./instruments.js";
import { wireDiagram } from "./wire.js";

const $ = (id) => document.getElementById("vf-" + id);
const node = (tag, value, cls) => {
  const el = document.createElement(tag);
  if (value != null) el.textContent = value;
  if (cls) el.className = cls;
  return el;
};
const layers = {
  tn4: "tN4",
  trpc: "tRPC",
  host: "Host",
  tpck: "TPCK",
  error: "Diagnostics",
  system: "System",
};
const clock = new Intl.DateTimeFormat(undefined, {
  dateStyle: "short",
  timeStyle: "medium",
});
const when = (row) => clock.format(row.at * 1000);
const place = (row) => {
  const ports = row.port == null ? row.ports || [] : [row.port];
  return [layers[row.layer] || row.layer, ...ports.map((p) => "Bus " + p)].join(
    " · ",
  );
};
const route = () =>
  /^#viewfinder(?:\/(history|pinned)(?:\/([0-9a-f]{32})\/([1-9]\d*))?)?$/.exec(
    location.hash,
  );
const address = (section, archive, id) =>
  "#viewfinder/" + [section, archive, id].join("/");
async function get(path, signal) {
  const response = await fetch("/api/viewfinder/" + path, { signal });
  if (!response.ok) {
    const err = await response.json();
    throw Error(
      typeof err.detail === "string" ? err.detail : "Invalid archive filter",
    );
  }
  return response.json();
}

export class Viewfinder {
  constructor() {
    this.active = false;
    this.section = "history";
    this.revision = null;
    this.cursors = [null];
    this.chooseInitialLayer = true;
    $("refresh").onclick = () => this.reset();
    qualityFilter($("filters").elements.quality);
    $("filters").onchange = () => {
      this.chooseInitialLayer = false;
      this.reset();
    };
    $("filters").onsubmit = (e) => {
      e.preventDefault();
      this.reset();
    };
    $("newer").onclick = () => {
      this.cursors.pop();
      this.load();
    };
    $("older").onclick = () => {
      this.cursors.push(this.next);
      this.load();
    };
  }

  static linked() {
    return !!route();
  }

  ports(ports) {
    const select = $("filters").elements.port;
    const key = ports.join(",");
    if (select.dataset.ports === key) return;
    select.dataset.ports = key;
    const old = select.value;
    select.replaceChildren(
      new Option("All buses", ""),
      ...ports.map((p) => new Option("Bus " + p, p)),
    );
    if (ports.some((p) => String(p) === old)) select.value = old;
  }

  open() {
    const match = route();
    this.active = true;
    this.section = match?.[1] || "history";
    for (const a of document.querySelectorAll(".vf-tabs a")) {
      if (a.dataset.section === this.section)
        a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    }
    const history = this.section === "history";
    $("filters").hidden = $("paging").hidden = !history;
    $("note-head").hidden = history;
    this.through = this.archive = null;
    this.cursors = [null];
    this.load(match?.[3] ? { archive: match[2], id: Number(match[3]) } : null);
  }

  close() {
    this.active = false;
    this.listRequest?.abort();
    this.detailRequest?.abort();
  }

  reset() {
    this.through = this.archive = null;
    this.cursors = [null];
    history.replaceState(null, "", "#viewfinder/" + this.section);
    this.load();
  }

  pinRevision(value) {
    if (!value || this.revision === value) return;
    const initial = this.revision == null;
    this.revision = value;
    if (!initial && this.active && this.section === "pinned")
      this.load(null, true);
  }

  async load(target = null, keepSelection = false) {
    this.listRequest?.abort();
    this.detailRequest?.abort();
    const ctrl = (this.listRequest = new AbortController());
    const pinned = this.section === "pinned";
    const old = keepSelection ? this.selected : null;
    $("newer").disabled = $("older").disabled = true;
    if (!keepSelection) {
      $("rows").replaceChildren();
      $("detail").hidden = true;
      $("status").textContent = "Loading frames…";
    }
    try {
      const q = new URLSearchParams();
      if (!pinned) {
        for (const [k, v] of new FormData($("filters"))) {
          if (!v) continue;
          q.set(k, k.endsWith("_at") ? new Date(v).getTime() / 1000 : v);
        }
        if (this.through != null) q.set("through_id", this.through);
        if (this.archive) q.set("archive_id", this.archive);
        if (this.cursors.at(-1) != null)
          q.set("before_id", this.cursors.at(-1));
      }
      const chooseLayer = !pinned && !target && this.chooseInitialLayer;
      if (chooseLayer) q.set("layer", "tn4");
      let page = await get(pinned ? "pins" : "history?" + q, ctrl.signal);
      if (ctrl.signal.aborted) return;
      if (chooseLayer) {
        if (page.records.length) {
          $("filters").elements.layer.value = "tn4";
        } else {
          // Stock-only and diagnostic archives may have no field-bus records.
          q.delete("layer");
          q.set("archive_id", page.archive_id);
          q.set("through_id", page.through_id);
          page = await get("history?" + q, ctrl.signal);
          if (ctrl.signal.aborted) return;
        }
        this.chooseInitialLayer = false;
      }
      this.archive = page.archive_id;
      this.through = page.through_id;
      this.next = page.next_before_id;
      const entries = pinned ? page.pins : page.records;
      $("rows").replaceChildren(
        ...entries.map((entry) => this.row(entry, pinned)),
      );
      $("newer").disabled = this.cursors.length < 2;
      $("older").disabled = this.next == null;
      $("status").textContent = pinned
        ? entries.length
          ? entries.length + " pinned"
          : "No pinned frames"
        : (entries.length
            ? "Page " +
              this.cursors.length +
              " · Snapshot through #" +
              this.through
            : "No matching historical records") +
          (page.retention_truncated ? " · Older records pruned" : "");
      if (target && target.archive !== this.archive)
        throw Error("This link belongs to a different archive");
      const id =
        target?.id ??
        (entries.some((r) => r.id === old) ? old : entries[0]?.id);
      if (keepSelection && old && old !== id && route()?.[3])
        history.replaceState(null, "", "#viewfinder/pinned");
      this.selected = null;
      if (id) await this.inspect(id);
      else $("detail").hidden = true;
    } catch (err) {
      if (!ctrl.signal.aborted) {
        $("status").textContent = err.message;
        $("detail").hidden = true;
      }
    }
  }

  row(entry, pinned) {
    const tr = node("tr");
    tr.dataset.frameId = entry.id;
    const link = node("a", "#" + entry.id);
    link.href = address(this.section, this.archive, entry.id);
    link.setAttribute("aria-label", "Inspect frame " + entry.id);
    tr.insertCell().append(link);
    for (const text of [when(entry), place(entry), tracePath(entry)])
      tr.insertCell().textContent = text;
    const message = tr.insertCell();
    message.textContent = entry.name;
    if (pinned) message.append(node("small", entry.note, "vf-mobile-note"));
    tr.insertCell().append(badge(entry));
    if (pinned) tr.insertCell().textContent = entry.note;
    tr.onclick = (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      history.replaceState(null, "", link.hash);
      this.inspect(entry.id);
    };
    return tr;
  }

  async inspect(id) {
    this.detailRequest?.abort();
    const ctrl = (this.detailRequest = new AbortController());
    this.selected = id;
    for (const tr of $("rows").rows)
      tr.toggleAttribute("data-current", Number(tr.dataset.frameId) === id);
    const box = $("detail");
    box.hidden = false;
    box.replaceChildren(node("p", "Loading frame #" + id + "…"));
    try {
      const frame = await get(
        [this.archive, this.section, id].join("/"),
        ctrl.signal,
      );
      if (ctrl.signal.aborted) return;
      const { captured, current } = frame;
      const heading = node("div", null, "vf-heading");
      const link = node("a", "#" + id, "vf-permalink");
      link.href = address(this.section, this.archive, id);
      link.title = "Permanent link to frame " + id;
      const icon = node("img", null, "icon-image");
      icon.alt = "";
      icon.src = "/static/icons/link.svg";
      link.prepend(icon);
      heading.append(node("h2", current.name || captured.name), link);
      if (["good", "partial", "error", "info"].includes(current.quality))
        heading.append(badge(current));
      const meta = node(
        "p",
        [
          when(captured),
          place(captured),
          tracePath(captured),
          captured.message_id == null
            ? ""
            : "0x" +
              captured.message_id.toString(16).toUpperCase().padStart(3, "0"),
          current.quality !== captured.quality
            ? "At capture: " + qualityLabel(captured.quality)
            : "",
        ]
          .filter(Boolean)
          .join(" · "),
        "vf-meta",
      );
      box.replaceChildren(heading, meta);
      if (frame.note != null) {
        const note = node("aside", null, "vf-note");
        const offset = frame.wire_offset;
        note.append(
          node(
            "b",
            "Agent note" +
              (offset == null
                ? ""
                : " · W+" + offset.toString(16).toUpperCase().padStart(2, "0")),
          ),
          node("p", frame.note),
        );
        box.append(note);
      }
      if (current.notice || current.reason)
        box.append(
          node(
            "p",
            [current.notice, current.reason].filter(Boolean).join(" · "),
            "vf-meta",
          ),
        );
      if (current.layout && captured.wire_hex)
        box.append(
          wireDiagram(
            { ...captured, ...current },
            true,
            null,
            frame.wire_offset,
          ),
        );
      else if (captured.wire_hex)
        box.append(
          node("code", captured.wire_hex.match(/../g).join(" "), "vf-raw"),
        );
    } catch (err) {
      if (!ctrl.signal.aborted) box.replaceChildren(node("p", err.message));
    }
  }
}
