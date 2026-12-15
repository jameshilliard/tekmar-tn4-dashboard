import { wireDiagram } from "./wire.js";

const make = (tag, cls, text) => {
  const el = document.createElement(tag);
  el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};
const label = ({block, selector}) => "0x" + block.toString(16).padStart(2, "0").toUpperCase() +
  (selector == null ? "" : " / " + selector);

export class BlockList {
  constructor(onRows) {
    this.root = make("div", "block-list");
    this.rows = new Map();
    this.onRows = onRows;
  }

  show(blocks) {
    const current = new Map(), slots = new Map();
    let next = this.root.firstElementChild;
    for (const block of blocks) {
      const id = label(block), reported = block.payload_hex != null;
      let row = this.rows.get(id);
      if (!row) {
        row = make("section", "block-entry");
        row.setAttribute("aria-label", "Block " + id);
        const head = make("div", "block-label"), body = make("div", "block-body");
        head.append(make("h4", "", id));
        if (block.title) head.append(make("span", "block-title", block.title));
        head.append(make("small", "block-grade"), make("small", "loop-comparison"), make("small", "read-outcome"));
        body.append(make("div", "block-payload"));
        row.append(head, body);
      }
      const body = row.lastElementChild;
      if (reported && row.dataset.payloadHex !== block.payload_hex) {
        const [payload] = block.layout, first = payload?.children?.[0], heading = row.querySelector("h4");
        // The row heading owns the received two-byte block ID. Keep the
        // original byte offsets for every field that follows it.
        const idEnd = first?.kind === "field" && first.end === 2 && !first.coverage ? first.end : 0;
        if (idEnd) heading.title = "ID bytes (little-endian): " +
          block.payload_hex.slice(0, 4).match(/../g).join(" ").toUpperCase();
        else heading.removeAttribute("title");
        body.firstElementChild.removeAttribute("title");
        body.firstElementChild.replaceChildren(wireDiagram({
          wire_hex: block.payload_hex, start_offset: idEnd, wire_format: "Block " + id + " payload",
          layout: idEnd ? [{...payload, children: payload.children.slice(1)}] : block.layout,
        }));
        row.dataset.payloadHex = block.payload_hex;
        const grade = row.querySelector(".block-grade");
        grade.className = "block-grade " + block.quality;
        grade.textContent = block.quality === "error" ? block.reason : block.quality === "partial" ? "Partial decode" : "";
        grade.title = block.reason || "";
      } else if (!reported) {
        delete row.dataset.payloadHex;
        row.querySelector("h4").removeAttribute("title");
        row.querySelector(".block-grade").textContent = "";
        const payload = body.firstElementChild;
        const text = block.no_reply ? "No reply" : "Not yet queried";
        if (payload.textContent !== text) payload.textContent = text;
        payload.title = block.no_reply ? "The last dashboard read received no report." :
          "Model read candidate; no report or completed dashboard read on this connection.";
      }
      row.dataset.state = reported ? "reported" : block.no_reply ? "no-reply" : "unqueried";
      const comparison = block.comparison, badge = row.querySelector(".loop-comparison");
      badge.textContent = !comparison ? "" : comparison.same_payload == null
        ? "No " + comparison.loop + " report" : comparison.same_payload
          ? "Same on both" : "Differs from " + comparison.loop;
      badge.classList.toggle("different", comparison?.same_payload === false);
      row.querySelector(".read-outcome").textContent = reported && block.no_reply ? "No reply · last report" : "";
      current.set(id, row);
      if (block.selector == null) slots.set(block.block, body);
      if (row !== next) this.root.insertBefore(row, next);
      next = row.nextElementSibling;
    }
    for (const [id, row] of this.rows) if (!current.has(id)) row.remove();
    this.rows = current;
    this.onRows?.(slots);
  }
}

export class DeviceBlocks {
  constructor(peer, refresh, onRows, screens) {
    this.key = peer.key;
    this.url = "/api/peers/" + encodeURIComponent(peer.key) + "/blocks";
    this.root = make("section", "block-inspector");
    const head = make("div", "block-head");
    this.count = make("small", "meta");
    const title = make("div", "block-heading");
    title.append(make("h3", "", "tN4 blocks"), this.count);
    this.button = make("button", "block-refresh", "Refresh blocks");
    this.button.type = "button";
    const icon = make("img", "icon-image");
    icon.src = "/static/icons/refresh-cw.svg";
    icon.alt = "";
    this.button.prepend(icon);
    this.button.onclick = () => {
      this.problem.textContent = "";
      refresh(this.key, (out, err) => {
        if (err) this.problem.textContent = err;
        if (out) this.progress(out);
      });
    };
    head.append(title, this.button);
    this.bar = make("progress", "block-progress");
    this.bar.setAttribute("aria-label", "Configuration block refresh");
    this.bar.hidden = true;
    this.status = make("div", "block-status");
    this.status.setAttribute("role", "status");
    this.problem = make("div", "block-error");
    this.problem.setAttribute("role", "alert");
    this.empty = make("p", "meta", "Loading block reports…");
    this.list = new BlockList(onRows);
    this.screens = screens;
    if (screens) screens.blocks = this.list;
    this.root.append(head, this.bar, this.status, this.problem, this.empty, this.list.root);
    this.generation = 0;
  }

  update(peer, status, job, connected, other, receiveOnly) {
    const version = [peer?.block_version, other?.key, other?.block_version].join("/");
    const online = connected && status.connection === "online";
    if (this.online !== online) {
      this.online = online;
      this.generation++;
      this.version = undefined;
      this.screens?.show(null);
    }
    if (this.screens && this.routeModel !== peer?.model) {
      this.routeModel = peer?.model;
      if (this.routeModel !== this.screens.template.model) this.screens.show(null);
    }
    const available = !receiveOnly && connected && peer?.node && status.connection === "online" &&
      status.mode === "normal" && status.features?.includes("block_transfers");
    this.canRefresh = available && job?.phase !== "reading";
    this.button.title = available ? "Read configuration blocks from this device" :
      "Requires a connected Normal-mode gateway and an observed native route";
    this.progress(job?.key === this.key ? job : null);
    if (!peer) {
      if (this.version !== undefined) this.generation++;
      this.version = undefined;
      if (this.list.rows.size) this.list.show([]);
      this.screens?.show(null);
      this.count.textContent = this.key;
      this.empty.hidden = false;
      this.empty.textContent = "Route no longer observed on this connection.";
    } else if (connected && this.version !== version) {
      this.version = version;
      this.load();
    }
  }

  progress(job) {
    const signature = JSON.stringify(job);
    if (this.progressSignature === signature) return;
    this.progressSignature = signature;
    this.bar.hidden = !job;
    if (!job) this.status.textContent = "";
    else {
      this.bar.max = job.total;
      this.bar.value = job.completed;
      const where = job.phase === "reading" ? "Reading " + label(job) :
        job.phase === "complete" ? "Finished" : job.phase === "partial" ? "Partially refreshed" : "Stopped";
      const failed = Object.entries(job.failed || {}).map(([block, reason]) => `${block} (${reason})`);
      this.status.textContent = [where, job.completed + " / " + job.total + " requests processed",
        job.empty ? job.empty + " empty" : "", job.missing.length ? "No reply: " + job.missing.join(", ") : "",
        failed.length ? "Request incomplete: " + failed.join(", ") : "",
        job.error || ""].filter(Boolean).join(" · ");
    }
  }

  async load() {
    if (this.loading) return;
    this.loading = true;
    const generation = this.generation, version = this.version;
    try {
      const response = await fetch(this.url);
      if (!response.ok) throw Error("Block reports unavailable.");
      const {blocks, display_pages} = await response.json();
      if (generation === this.generation && this.root.isConnected) {
        const reported = blocks.filter(b => b.payload_hex != null).length;
        this.count.textContent = [this.key, reported + " reported",
          reported < blocks.length ? (blocks.length - reported) + " without reports" : ""].filter(Boolean).join(" · ");
        this.empty.hidden = blocks.length !== 0;
        this.empty.textContent = "No block reports received.";
        this.list.show(blocks);
        this.screens?.show(this.routeModel === display_pages?.model ? display_pages : null);
      }
    } catch (err) {
      if (generation === this.generation) {
        this.screens?.show(null);
        this.empty.hidden = false;
        this.empty.textContent = err.message;
      }
    } finally {
      this.loading = false;
      if ((generation !== this.generation || version !== this.version) &&
        this.version !== undefined && this.root.isConnected) this.load();
    }
  }
}
