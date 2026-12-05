import { settingTemperature, temperatureText } from "./temperature.js";

const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
};
function icon(name) {
  const img = el("img", "icon-image");
  img.src = "/static/icons/" + name + ".svg";
  img.alt = "";
  return img;
}
function button(label, action, symbol) {
  const b = el("button", null, symbol ? null : label);
  b.type = "button";
  b.onclick = action;
  if (symbol) {
    b.title = b.ariaLabel = label;
    b.append(icon(symbol));
  }
  return b;
}
const field = (title, input) => {
  const wrap = el("label", "rs-field", title);
  input.ariaLabel = title;
  wrap.append(input);
  return wrap;
};
const routeName = p => "Port " + p.port + " · Subnet " + p.subnet + " · Node " + p.node;
const empty = {settings: [], editable: false};

function display(s, value, unit) {
  const special = s.specials.find(c => c.value === value);
  if (special) return special.label;
  const label = s.choices.find(c => c.value === value)?.label;
  const temperature = s.unit === "°C" || s.unit === "°F";
  if (temperature && (!label || Number(label.replace(/\s*°[CF]$/, "")) === value)) {
    if (s.unit === "°C") return settingTemperature(value, unit);
    // Adjacent 0.1 °F settings must remain distinguishable in Celsius.
    const fine = (s.step > 0 && s.step < 0.18) || s.choices.some(c => !Number.isInteger(c.value));
    const c = fine ? ((value - 32) / 1.8).toFixed(2) + " °C" : temperatureText(value, "C");
    return unit === "C" ? c : unit === "F" ? temperatureText(value, "F") : value + " °F / " + c;
  }
  if (s.unit === "min" && Number.isInteger(value) && value >= 60 &&
      (!label || Number(label.replace(/\s*min$/, "")) === value)) {
    const minutes = value % 60;
    return Math.floor(value / 60) + " h" + (minutes ? " " + minutes + " min" : "") + " (" + value + " min)";
  }
  if (label && (!s.unit || Number(label) !== value)) return label;
  return [value, s.unit].filter(v => v !== "").join(" ");
}

// The slider traverses integer positions, never interpolating a wire value or
// offering the gaps in a discrete list. All request values stay in physical units.
function domain(s) {
  if (s.choices.length) {
    const {choices} = s;
    return {
      select: choices.length <= (s.unit ? 8 : 32),
      last: choices.length - 1,
      at: i => choices[i].value,
      index: v => choices.findIndex(c => c.value === v),
    };
  }
  if (![s.min, s.max, s.step].every(Number.isFinite) || s.step <= 0 || s.max < s.min)
    return null;
  const offset = s.specials.length, last = offset + Math.floor((s.max - s.min) / s.step + 1e-8);
  if (!Number.isSafeInteger(last) || last < 1) return null;
  const at = i => i < offset ? s.specials[i].value : Number((s.min + (i - offset) * s.step).toPrecision(14));
  const index = v => {
    const special = s.specials.findIndex(c => c.value === v);
    if (special >= 0) return special;
    const i = offset + Math.round((v - s.min) / s.step);
    return i >= offset && i <= last && Math.abs(at(i) - v) <= s.step * 1e-8 ? i : -1;
  };
  return index(s.current) < 0 ? null : {last, at, index};
}

export class PeerSettings {
  constructor(resolve, {authorize, send, openPeer}) {
    this.resolve = resolve;
    this.authorize = authorize;
    this.send = send;
    this.openPeer = openPeer;
    this.catalog = empty;
    this.blocks = new Map();
    this.guides = new Set();
    this.root = el("section", "peer-settings");
    this.root.ariaLabel = "Device settings";
    this.details = el("details");
    this.details.open = true;
    const head = el("summary");
    this.badge = el("span", "rs-badge");
    this.route = el("small", "rs-route");
    head.append(icon("settings-2"), el("strong", null, "Settings"), this.badge, this.route, icon("chevron-right"));
    this.notice = el("p", "rs-notice");
    this.retry = button("Retry settings", () => this.refresh());
    this.retry.prepend(icon("refresh-cw"));
    this.paths = el("div", "rs-paths");
    this.group = el("select");
    this.group.onchange = () => this.show();
    this.groupField = field("Group", this.group);
    this.setting = el("select");
    this.setting.onchange = () => this.show();
    this.picker = el("div", "rs-picker");
    this.picker.append(this.groupField, field("Setting", this.setting));
    this.reading = el("strong", "rs-current");
    this.description = el("p", "rs-description");
    const observation = el("div", "rs-observation");
    observation.append(el("small", "rs-caption", "Reported"), this.reading, this.description);
    this.controls = el("div", "rs-controls");
    this.entry = el("div", "rs-entry");
    this.entry.append(observation, this.controls);
    this.review = el("section", "rs-review");
    this.review.ariaLabel = "Review setting change";
    this.feedback = el("p", "rs-feedback");
    this.feedback.setAttribute("role", "status");
    const body = el("div", "rs-body");
    body.append(this.notice, this.paths, this.retry, this.picker, this.entry, this.review, this.feedback);
    this.details.append(head, body);
    this.root.append(this.details);
  }

  get open() { return Boolean(this.root.closest("dialog[open]")); }

  message(text = "", error = false) {
    this.feedback.textContent = text;
    this.feedback.dataset.error = String(error);
  }

  clearReview() {
    clearTimeout(this.expiry);
    if (this.edit) this.edit.ticket = null;
    this.review.replaceChildren();
    this.review.hidden = true;
  }

  dispose() {
    this.controller?.abort();
    this.controller = null;
    this.again = false;
    this.clearReview();
    this.edit = null;
  }

  update(connected, status) {
    const {peer, reason, candidates = []} = this.resolve();
    const scope = JSON.stringify([peer?.key, peer?.model, peer?.owner, reason, candidates.map(p => p.key)]);
    const online = connected && status.connection === "online";
    const access = JSON.stringify([online, status.mode, status.features?.includes("block_transfers")]);
    const version = peer?.block_version ?? 0, unit = peer?.display_unit ?? null;
    if (scope === this.scope && access === this.access && version === this.version && unit === this.unit) return;
    const scopeChanged = scope !== this.scope, accessChanged = access !== this.access;
    const load = scopeChanged || accessChanged || version !== this.version;
    if (scopeChanged || accessChanged) {
      const active = this.edit && (this.edit.ticket || this.edit.working || this.edit.value !== this.edit.base);
      this.dispose();
      this.message(active ? "Route or connection changed. Review a fresh setting before applying." : "", Boolean(active));
      if (scopeChanged) {
        this.catalog = empty;
        this.group.value = "";
        this.setting.value = "";
        this.paths.replaceChildren(...candidates.map(p => {
          const b = button(routeName(p), () => this.openPeer(p));
          b.append(icon("arrow-up-right"));
          return b;
        }));
      } else this.catalog = {...this.catalog, editable: false};
      this.problem = "";
    }
    if (unit !== this.unit && this.edit?.ticket) {
      this.clearReview();
      this.message("Display units changed. Review the proposed value again.", true);
    }
    Object.assign(this, {peer, reason, scope, access, version, unit, online, normal: status.mode === "normal"});
    if (peer && online && load) this.refresh();
    else this.show();
  }

  refresh() {
    if (!this.open || !this.online || !this.peer) return;
    if (this.controller) { this.again = true; return; }
    this.load();
  }

  async load() {
    const controller = new AbortController();
    this.controller = controller;
    this.again = false;
    this.show();
    try {
      const response = await fetch("/api/peers/" + encodeURIComponent(this.peer.key) + "/settings", {signal: controller.signal});
      if (!response.ok) throw Error("Could not load settings for this route.");
      const data = await response.json();
      if (this.controller !== controller || !this.open || this.again) return;
      if (data.peer !== this.peer.key || typeof data.owner !== "string" || !Array.isArray(data.settings) ||
          new Set(data.settings.map(s => s.id)).size !== data.settings.length)
        throw Error("Settings response did not identify this route.");
      this.catalog = {...data, settings: data.settings.map(s => ({...s, choices: s.choices ?? [], specials: s.specials ?? []}))};
      this.problem = "";
    } catch (err) {
      if (this.controller !== controller || !this.open) return;
      this.problem = err.message;
      this.clearReview();
    } finally {
      if (this.controller === controller) {
        this.controller = null;
        if (this.open && this.again) this.load();
        else if (this.open) this.show();
      }
    }
  }

  get editable() {
    return this.online && this.normal && !this.problem && this.catalog.editable === true && Boolean(this.catalog.owner);
  }

  show() {
    const {settings} = this.catalog;
    const loading = Boolean(this.controller);
    this.route.textContent = this.peer ? routeName(this.peer) : "No confirmed route";
    this.badge.textContent = !this.online ? "Offline" : this.problem ? "Unavailable" :
      loading && !this.editable ? "Checking" : !settings.length || !this.editable ? "Monitored only" :
      settings.length + (settings.length === 1 ? " setting" : " settings");
    this.badge.dataset.active = String(Boolean(this.editable && settings.length));
    this.notice.textContent = this.reason || (!this.online ? "Disconnected. Settings cannot be changed." :
      this.problem || (loading && !this.editable ? "Checking reported settings…" :
        !settings.length ? "No verified settings on this route." :
        !this.normal ? "Settings are read-only outside Normal mode." :
        !this.editable ? "Reported settings are read-only on this route." : ""));
    this.retry.hidden = !this.online || !this.peer || !this.problem || loading;
    this.picker.hidden = this.entry.hidden = !settings.length;
    this.syncShortcuts();
    const groups = [...new Set(settings.map(s => s.group))], groupSig = JSON.stringify(groups);
    if (this.groupSig !== groupSig) {
      const old = this.group.value;
      this.group.replaceChildren(new Option("All groups", ""), ...groups.map(g => new Option(g, g)));
      this.group.value = groups.includes(old) ? old : "";
      this.groupSig = groupSig;
    }
    this.groupField.hidden = groups.length < 2;
    const choices = settings.filter(s => !this.group.value || s.group === this.group.value);
    const sig = JSON.stringify(choices.map(s => [s.id, s.group, s.label]));
    if (sig !== this.choiceSig) {
      const old = this.setting.value;
      this.setting.replaceChildren();
      for (const group of groups) {
        const items = choices.filter(s => s.group === group);
        if (!items.length) continue;
        const g = el("optgroup");
        g.label = group;
        g.append(...items.map(s => new Option(s.label, s.id)));
        this.setting.append(g);
      }
      if (choices.some(s => s.id === old)) this.setting.value = old;
      this.choiceSig = sig;
    }
    const s = choices.find(s => s.id === this.setting.value);
    const stamp = s && JSON.stringify([this.catalog.owner, s.id, s.baseline, s.block, s.current, s.unit,
      s.choices, s.specials, s.min, s.max, s.step, this.editable]);
    if (this.edit?.stamp !== stamp) {
      const old = this.edit;
      this.clearReview();
      if (old && old.working !== "apply" && (old.id === s?.id || !settings.some(item => item.id === old.id)) &&
          (old.value !== old.base || old.working))
        this.message(old.s.label + " changed or is no longer editable. Review the latest report.", true);
      else if (old && s && old.id !== s.id) this.message();
      this.edit = null;
      this.controls.replaceChildren();
      if (s) this.build(s, stamp);
    }
    if (s) {
      this.reading.textContent = display(s, s.current, this.unit);
      this.description.textContent = s.description;
      if (this.editable && !this.edit?.preview) this.notice.textContent = "No verified choices for this setting.";
      this.paint();
    }
  }

  build(s, stamp) {
    const d = this.edit = {id: s.id, s, stamp, base: s.current, value: s.current, domain: domain(s)};
    if (!this.editable || !d.domain || !s.baseline) return;
    const {at, index, last, select} = d.domain;
    const set = v => { d.value = v; this.message(); this.paint(); };
    const adjust = by => {
      const i = index(d.value) + by;
      if (i >= 0 && i <= last) set(at(i));
    };
    const title = "Proposed " + s.label;
    if (select) {
      d.select = el("select");
      d.select.ariaLabel = title;
      if (index(s.current) < 0) d.select.add(new Option(display(s, s.current, this.unit), s.current));
      for (const c of s.choices) d.select.add(new Option("", c.value));
      d.select.onchange = () => set(Number(d.select.value));
      this.controls.append(d.select);
    } else {
      const stepper = el("div", "rs-stepper");
      d.down = button("Decrease " + s.label, () => adjust(-1), "chevron-left");
      d.up = button("Increase " + s.label, () => adjust(1), "chevron-right");
      d.output = el("output");
      d.output.ariaLabel = title;
      stepper.append(d.down, d.output, d.up);
      this.controls.append(stepper);
      if (last > 6) {
        d.range = el("input");
        d.range.type = "range";
        d.range.min = 0;
        d.range.max = last;
        d.range.step = 1;
        d.range.ariaLabel = title;
        d.range.oninput = () => set(at(Number(d.range.value)));
        this.controls.append(d.range);
      }
    }
    const caption = el("small", "rs-caption", "Proposed");
    d.preview = button("Review change", () => this.preview(d));
    this.controls.prepend(caption);
    this.controls.append(d.preview);
  }

  paint() {
    const d = this.edit;
    this.controls.hidden = !d?.preview || Boolean(d.ticket);
    this.review.hidden = !d?.ticket;
    this.group.disabled = this.setting.disabled = d?.working === "apply";
    if (!d?.preview) return;
    const {s, domain: {index, last}} = d, i = index(d.value);
    const disabled = Boolean(d.working || d.ticket);
    const text = display(s, d.value, this.unit);
    if (d.select) {
      if (d.labelsUnit !== this.unit) {
        for (const o of d.select.options) {
          o.text = display(s, Number(o.value), this.unit);
          o.disabled = index(Number(o.value)) < 0;
        }
        d.labelsUnit = this.unit;
      }
      d.select.value = d.value;
      d.select.disabled = disabled;
    } else {
      d.output.textContent = text;
      d.down.disabled = disabled || i <= 0;
      d.up.disabled = disabled || i >= last;
      if (d.range) {
        d.range.value = i;
        d.range.setAttribute("aria-valuetext", text);
        d.range.disabled = disabled;
      }
    }
    d.preview.disabled = disabled || Boolean(this.controller) || i < 0 || d.value === d.base;
    d.preview.textContent = d.working === "preview" ? "Checking…" : "Review change";
    if (d.ticket) {
      d.apply.disabled = Boolean(this.controller || d.working);
      d.apply.textContent = d.working === "apply" ? "Applying…" : "Apply change";
      d.back.disabled = Boolean(d.working);
    }
  }

  current(d) { return this.open && this.edit === d && this.editable; }

  async preview(d) {
    if (!this.current(d) || d.preview.disabled || !this.authorize((_, err) => this.message(err, true))) return;
    d.working = "preview";
    this.message();
    this.paint();
    const peer = this.peer.key, unit = this.unit, requested = Date.now();
    try {
      const p = await this.send("/api/settings/preview", {peer, owner: this.catalog.owner,
        setting: d.id, baseline: d.s.baseline, value: d.value});
      if (!this.current(d)) return;
      if (typeof p.ticket !== "string" || !p.ticket || p.peer !== peer || p.setting !== d.id || p.previous !== d.base ||
        p.value !== d.value || p.unit !== d.s.unit || !Number.isFinite(p.expires_in))
        throw Error("The preview did not match this change. Check the latest report.");
      if (unit !== this.unit) throw Error("Display units changed. Review the proposed value again.");
      d.deadline = requested + p.expires_in * 1000;
      if (d.deadline <= Date.now()) throw Error("Preview expired. Review the change again.");
      d.ticket = p.ticket;
      const changes = el("div", "rs-difference");
      for (const [label, value] of [["Reported", p.previous], ["Proposed", p.value]]) {
        const part = el("div");
        part.append(el("small", "rs-caption", label), el("strong", null, display(d.s, value, unit)));
        changes.append(part);
      }
      d.back = button("Back", () => { this.clearReview(); this.paint(); d.preview.focus(); });
      d.apply = button("Apply change", () => this.apply(d));
      d.apply.className = "primary";
      const actions = el("div", "rs-actions");
      actions.append(d.back, d.apply);
      const heading = el("div", "rs-review-title");
      heading.append(el("strong", null, p.label), el("small", null, d.s.group + " · " + routeName(this.peer)));
      this.review.replaceChildren(heading, changes, actions);
      this.expiry = setTimeout(() => this.expire(d), d.deadline - Date.now());
      d.working = null;
      this.paint();
      d.back.focus({preventScroll: true});
    } catch (err) {
      if (this.current(d)) {
        this.message(err.message, true);
        this.refresh();
      }
    } finally {
      if (this.current(d)) { d.working = null; this.paint(); }
    }
  }

  expire(d) {
    if (!this.current(d) || !d.ticket || d.working === "apply") return;
    this.clearReview();
    this.message("Preview expired. Review the change again.", true);
    this.paint();
  }

  async apply(d) {
    if (!this.current(d) || !d.ticket || this.controller || d.working) return;
    if (Date.now() >= d.deadline) { this.expire(d); return; }
    if (!this.authorize((_, err) => this.message(err, true))) return;
    clearTimeout(this.expiry);
    d.working = "apply";
    const scope = this.scope, owner = this.catalog.owner, value = d.value;
    // Readback can arrive on the socket before the HTTP result. Attribute the
    // result to the same route and setting, not to the old form's DOM lifetime.
    const sameSetting = () => this.open && this.online && this.scope === scope &&
      this.catalog.owner === owner && this.setting.value === d.id;
    this.paint();
    try {
      const {status} = await this.send("/api/settings/apply", {ticket: d.ticket, confirmed: true});
      if (status !== "confirmed" && status !== "unchanged") throw Error("Change was not confirmed.");
      if (sameSetting()) {
        d.value = d.base;
        this.message((status === "confirmed" ? "Device confirmed: " : "Already set: ") +
          d.s.label + " · " + display(d.s, value, this.unit));
      }
    } catch (err) {
      if (sameSetting()) this.message(/no automatic retry/i.test(err.message) ? err.message :
        err.message + " Check the reported setting before reviewing again.", true);
    } finally {
      if (this.edit === d) this.clearReview();
      d.working = null;
      if (sameSetting()) this.refresh();
    }
  }

  place(key, slots) {
    this.blocks.set(key, slots);
    this.syncShortcuts();
  }

  syncShortcuts() {
    if (this.guideCatalog !== this.catalog) {
      this.guideCatalog = this.catalog;
      for (const guide of this.guides) guide.show(guide.report);
    }
    for (const [key, slots] of this.blocks) for (const [block, slot] of slots) {
      const settings = key === this.peer?.key && slot.parentElement.dataset.state === "reported" ?
        this.catalog.settings.filter(s => s.block === block) : [];
      let links = slot.querySelector(".rs-links");
      if (!settings.length) { links?.remove(); continue; }
      const sig = JSON.stringify(settings.map(s => [s.id, s.label]));
      if (links?.dataset.items === sig) continue;
      if (!links) { links = el("div", "rs-links"); slot.append(links); }
      links.dataset.items = sig;
      this.links(links, settings);
    }
  }

  links(container, settings) {
    container.replaceChildren();
    if (!settings.length) return;
    container.append(el("small", "rs-caption", "Block settings"));
    if (settings.length > 5) {
      const jump = el("select");
      jump.ariaLabel = "View a block setting";
      jump.add(new Option("Choose a setting…", ""));
      for (const s of settings) jump.add(new Option(s.group + " · " + s.label, s.id));
      jump.onchange = () => { this.focus(jump.value); jump.selectedIndex = 0; };
      container.append(jump);
      return;
    }
    container.append(...settings.map(s => {
      const b = button(s.label, () => this.focus(s.id));
      b.title = "View " + s.label + " in Settings";
      b.prepend(icon("sliders-horizontal"));
      return b;
    }));
  }

  focus(id) {
    const s = this.catalog.settings.find(s => s.id === id);
    if (!s || this.edit?.working === "apply") return;
    this.root.dispatchEvent(new Event("reveal-device-section", {bubbles: true}));
    this.details.open = true;
    this.group.value = s.group;
    this.show();
    this.setting.value = id;
    this.show();
    this.setting.focus({preventScroll: true});
    this.root.scrollIntoView({block: "nearest"});
  }
}
