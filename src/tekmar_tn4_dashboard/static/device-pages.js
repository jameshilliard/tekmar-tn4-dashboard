const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
};
const blockId = n => "0x" + n.toString(16).toUpperCase().padStart(2, "0");

// Keep each menu and its navigation mounted as new reports arrive.
export class DevicePages {
  constructor(guide, peer, settings) {
    this.template = guide;
    this.peer = peer;
    this.settings = settings;
    settings?.guides.add(this);
    this.rows = [];
    this.root = el("section", "screen-guide");
    this.root.setAttribute("aria-label", "Device pages for tekmar " + guide.model);
    const head = el("header", "screen-guide-head"), nav = el("nav", "screen-index");
    nav.ariaLabel = "Device menus";
    head.append(el("h3", "", "tekmar " + guide.model),
      el("small", "meta", peer ? "Port " + peer.port + " · Subnet " + peer.subnet + " · Node " + peer.node :
        "Manual reference · No confirmed tN4 source"));
    this.root.append(head, nav);
    for (const menu of guide.menus) {
      const section = el("section", "screen-menu"), title = el("div", "screen-menu-title");
      const heading = el("h4", "", menu.name);
      heading.tabIndex = -1;
      const jump = el("button", "", menu.name);
      jump.type = "button";
      jump.onclick = () => {
        heading.focus({preventScroll: true});
        heading.scrollIntoView({block: "start"});
      };
      nav.append(jump);
      const link = el("a", "", "Manual p. " + menu.page);
      link.href = guide.manual + "#page=" + menu.page;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      title.append(heading, link);
      section.append(title);
      for (const item of menu.items) {
        const row = el("article", "screen-item"), lcd = el("div", "screen-lcd"),
          values = el("dl", "screen-values"), notes = el("div", "screen-notes"),
          status = el("span", "screen-status"), source = el("button", "screen-source", blockId(item.block));
        row.ariaLabel = item.label;
        lcd.append(el("h5", "", item.label), values);
        source.type = "button";
        source.ariaLabel = "View tN4 block " + blockId(item.block) + " for " + item.label;
        source.onclick = () => {
          const dest = this.blocks?.rows.get(blockId(item.block));
          if (!dest) return;
          dest.dispatchEvent(new Event("reveal-device-section", {bubbles: true}));
          const h = dest.querySelector("h4");
          h.tabIndex = -1;
          h.focus({preventScroll: true});
          h.scrollIntoView({block: "start"});
        };
        const origin = el("div", "screen-origin");
        origin.append(el("span", "", "tN4 block"), source, status);
        const links = el("div", "rs-links");
        notes.append(el("p", "", item.meaning), origin, links);
        row.append(lcd, notes);
        section.append(row);
        this.rows.push({values, status, source, row, links});
      }
      this.root.append(section);
    }
    this.show(null);
  }
  show(report) {
    this.report = report;
    const guide = report?.model === this.template.model ? report : this.template;
    let i = 0;
    for (const menu of guide.menus) for (const item of menu.items) {
      const row = this.rows[i++], entries = Object.entries(item.values);
      row.source.disabled = !this.blocks?.rows.has(blockId(item.block));
      // Link only this route's reported block to named settings. A manual
      // label, a model candidate or a telemetry value is not a write binding.
      const settings = entries.length && this.peer && this.settings?.peer?.key === this.peer.key &&
        guide.owner && guide.owner === this.settings.catalog.owner ?
        this.settings.catalog.settings.filter(s => s.block === item.block) : [];
      const stamp = JSON.stringify([entries, item.state, settings.map(s => [s.id, s.label])]);
      if (row.stamp === stamp) continue;
      row.stamp = stamp;
      row.row.dataset.observed = String(entries.length !== 0);
      row.status.textContent = item.state;
      row.values.replaceChildren();
      for (const [phase, value] of entries.length ? entries : [["", "—"]]) {
        const pair = el("div");
        const reading = el("dd", "", value);
        pair.append(el("dt", phase ? "" : "sr-only", phase || item.label), reading);
        row.values.append(pair);
      }
      this.settings?.links(row.links, settings);
    }
  }
}
