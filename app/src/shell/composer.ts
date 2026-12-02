// The ChatGPT-style composer: auto-growing textarea, PDF attach (button or
// drag-and-drop), send button. PDFs are parsed in the browser right away so
// errors show before anything is sent.

import { INTERACTIVITY, LEVEL_CHOICES, type Interactivity, type LevelChoice } from "../../../shared/menus";
import { LIMITS, type GenEffort, type Quality } from "../../../shared/spec";
import type { ExtractedPaper } from "../pdf";
import { h } from "../render/dom";
import { isDark } from "./mode";
import { DEFAULT_MODE, MODES, modeInfo } from "./modes";
import { LOCK_NOTE, type Lock } from "./pending";

/** Level and How hands-on in the mode menu. Hidden for v1 (only Effort and Page colours there, plus the Think button); the code stays. */
const MORE_OPTIONS = false;

export interface ComposerSubmit {
  text: string;
  paper?: ExtractedPaper & { fileName: string };
  quality: Quality;
  effort: GenEffort;
  interactivity: Interactivity;
  level: LevelChoice;
  /** Explorer only (the Think button): Haiku thinks before planning and building each playground (off = cheaper and faster). */
  planThinking: boolean;
  /** Page colours: the explainer opens and exports in this. */
  colorMode: "light" | "dark";
}

/** The composer's current choices (mode and options), without the prompt. */
export type ComposerChoices = Omit<ComposerSubmit, "text" | "paper">;
/** The composer element: `fill` puts text in the box, `choices` reads the current mode and options (✏️ Edit uses them). */
export type ComposerEl = HTMLElement & { fill?: (t: string) => void; choices?: () => ComposerChoices; setLock?: (l: Lock) => void; focusInput?: () => void };

/** A browser-remembered choice from a fixed list (first option is the default). */
function stored<T extends string>(key: string, options: readonly T[], fallback: T) {
  return {
    load(): T {
      try { const v = localStorage.getItem(key) as T; return options.includes(v) ? v : fallback; } catch { return fallback; }
    },
    save(v: T) {
      try { localStorage.setItem(key, v); } catch { /* storage blocked */ }
    },
  };
}

/** A small segmented toggle ("Effort  Low | Medium"), remembered per browser. */
function segmented<T extends string>(o: {
  label: string; key: string; fallback: T;
  /** Show the label in front of the buttons (otherwise it's only for screen readers). */
  showLabel?: boolean;
  onChange?: () => void;
  options: readonly (readonly [T, string, string])[];
  /** Choices shown but not available (greyed, with lockedTitle); a remembered locked choice reads as the fallback,
   * without overwriting it, so it comes back once unlocked. */
  locked?: readonly T[];
  lockedTitle?: string;
}) {
  const store = stored(o.key, o.options.map((x) => x[0]), o.fallback);
  const isLocked = (v: T) => !!o.locked?.includes(v);
  let chosen = store.load();
  const current = () => (isLocked(chosen) ? o.fallback : chosen);
  const btns = o.options.map(([v, label, title]) =>
    h("button.cmp-mode-btn", {
      type: "button", title: isLocked(v) ? (o.lockedTitle ?? title) : title, "aria-disabled": isLocked(v) ? "true" : undefined,
      onclick: () => { if (isLocked(v)) return; chosen = v; store.save(v); draw(); o.onChange?.(); },
    }, label));
  const el = h("div.cmp-mode", { role: "group", "aria-label": o.label }, o.showLabel ? h("span.cmp-mode-label", { "aria-hidden": "true" }, o.label) : null, ...btns);
  function draw() {
    btns.forEach((b, i) => b.setAttribute("aria-pressed", String(o.options[i][0] === current())));
  }
  draw();
  return { el, value: current };
}

/** A dropdown menu ("Explorer ▾"), remembered per browser. Each option shows its name and a one-line description.
 * footer: more controls under a divider (Effort, Page colours); using them leaves the menu open. suffix: extra text on the
 * button ("Explorer · High"), redrawn by redraw().
 * Keyboard: Enter, Space or the arrow keys open it; arrows move, Enter picks, Tab reaches the footer, Escape closes. */
function dropdown<T extends string>(o: {
  label: string; key: string; fallback: T;
  onChange?: () => void;
  options: readonly (readonly [T, string, string])[];
  footer?: HTMLElement[];
  suffix?: () => string;
}) {
  const store = stored(o.key, o.options.map((x) => x[0]), o.fallback);
  let chosen = store.load();
  const name = h("span.cmp-pick-name");
  const btn = h("button.cmp-pick-btn", { type: "button", "aria-haspopup": "listbox", "aria-expanded": "false", "aria-label": o.label, title: o.label },
    name, h("span.cmp-pick-chev", { "aria-hidden": "true", html: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg>' }));
  const items = o.options.map(([v, label, desc]) => {
    const it = h("div.cmp-pick-opt", { role: "option", tabindex: "-1", "data-value": v },
      h("span.cmp-pick-opt-name", null, label), h("span.cmp-pick-opt-desc", null, desc));
    it.addEventListener("click", () => pick(v));
    return it;
  });
  // The mode items are the listbox; the footer's switches sit beside it in the menu (not inside a listbox).
  const list = h("div.cmp-pick-list", { role: "listbox", "aria-label": o.label }, ...items);
  const menu = h("div.cmp-pick-menu", { role: "dialog", "aria-label": o.label, hidden: true }, list,
    ...(o.footer?.length ? [h("div.cmp-pick-sep", { "aria-hidden": "true" }), ...o.footer] : []));
  const el = h("div.cmp-pick", null, btn, menu);

  function draw() {
    const extra = o.suffix?.() ?? "";
    name.textContent = (o.options.find((x) => x[0] === chosen)?.[1] ?? "") + (extra ? ` · ${extra}` : "");
    items.forEach((it, i) => it.setAttribute("aria-selected", String(o.options[i][0] === chosen)));
  }
  function pick(v: T) {
    const changed = v !== chosen;
    chosen = v;
    store.save(v);
    draw();
    setOpen(false);
    btn.focus();
    if (changed) o.onChange?.();
  }
  const outside = (e: Event) => { if (!el.contains(e.target as Node)) setOpen(false); };
  const onKey = (e: KeyboardEvent) => {
    const at = (items as HTMLElement[]).indexOf(document.activeElement as HTMLElement);
    if (e.key === "Escape") { e.preventDefault(); setOpen(false); btn.focus(); }
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = at < 0 ? 0 : (at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      items[next].focus();
    } else if ((e.key === "Enter" || e.key === " ") && at >= 0) { e.preventDefault(); pick(o.options[at][0]); }
    // Tab moves through the footer's switches; the menu closes once focus has left it (clicks outside: `outside`).
    else if (e.key === "Tab") setTimeout(() => { if (!el.contains(document.activeElement)) setOpen(false); });
  };
  function setOpen(open: boolean) {
    menu.hidden = !open;
    btn.setAttribute("aria-expanded", String(open));
    if (open) {
      // Open upward when there's room above inside the scrolling view (the home box sits mid-page), else downward.
      const top = btn.closest(".view")?.getBoundingClientRect().top ?? 0;
      menu.classList.toggle("is-below", btn.getBoundingClientRect().top - top < menu.offsetHeight + 16);
      items[Math.max(0, o.options.findIndex((x) => x[0] === chosen))].focus();
      document.addEventListener("pointerdown", outside);
      document.addEventListener("keydown", onKey);
    } else {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", onKey);
    }
  }
  const isOpen = () => !menu.hasAttribute("hidden");
  btn.addEventListener("click", () => setOpen(!isOpen()));
  btn.addEventListener("keydown", (e) => {
    if (!isOpen() && (e.key === "ArrowDown" || e.key === "ArrowUp")) { e.preventDefault(); setOpen(true); }
  });
  draw();
  return { el, value: () => chosen, redraw: draw };
}

/** guest: guest mode (a guest, or signed out with guest mode on): Effort High is locked (the server runs it as Medium anyway). */
export function createComposer(opts: { placeholder: string; autofocus?: boolean; guest?: boolean; onSubmit(s: ComposerSubmit): void }): HTMLElement {
  let paper: ComposerSubmit["paper"];
  let reading = false;
  let lock: Lock = ""; // pending.ts: a question waits for an answer, or something is running

  const textarea = h("textarea.cmp-input", { rows: 1, placeholder: opts.placeholder, "aria-label": "Describe a concept or add a note", maxlength: LIMITS.conceptChars });
  const file = h("input", { type: "file", accept: "application/pdf,.pdf", hidden: true });
  const attach = h("button.cmp-icon", { type: "button", title: "Attach a research paper (PDF)", "aria-label": "Attach PDF" },
    h("span", { "aria-hidden": "true", html: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>' }));
  const send = h("button.cmp-send", { type: "submit", "aria-label": "Create explainer", title: "Create explainer" },
    h("span", { "aria-hidden": "true", html: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M5 12l7-7 7 7"/></svg>' }));
  const chips = h("div.cmp-files");
  const error = h("div.cmp-error", { role: "alert" });

  const sync = () => {
    send.disabled = !!lock || reading || (!paper && textarea.value.trim().length < 3);
    textarea.disabled = lock === "question";
    attach.disabled = lock === "question";
    textarea.placeholder = lock === "question" ? "Choose an option above or press Cancel" : paper ? "Anything to focus on? (optional)" : opts.placeholder;
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, 220)}px`;
    textarea.style.overflowY = textarea.scrollHeight > 220 ? "auto" : "hidden";
  };

  function drawChip(status: string, isError = false) {
    chips.replaceChildren();
    if (!paper && !reading) return;
    chips.append(h("div.cmp-file", { class: isError ? "is-error" : "" },
      h("div.cmp-file-icon", { "aria-hidden": "true" }, "PDF"),
      h("div.cmp-file-meta", null, h("div.cmp-file-name", null, paper?.fileName ?? status), h("div.cmp-file-sub", null, paper ? `${paper.pages} pages · ${paper.sections.length} sections · ${Math.round(paper.chars / 1000)}k characters${paper.referencesCut ? ` · references removed (${Math.round(paper.referencesCut / 1000)}k)` : ""}` : "Reading…")),
      h("button.cmp-file-x", { type: "button", "aria-label": "Remove file", onclick: () => { paper = undefined; reading = false; drawChip(""); sync(); } }, "✕")));
  }

  async function takeFile(f: File | undefined) {
    if (!f || lock === "question") return;
    error.textContent = "";
    reading = true;
    paper = undefined;
    drawChip(f.name);
    sync();
    try {
      const { extractPaper } = await import("../pdf"); // pdf.js is large; load on first use
      const p = await extractPaper(f);
      paper = { ...p, fileName: f.name };
    } catch (e) {
      error.textContent = e instanceof Error ? e.message : "Couldn't read that PDF.";
    }
    reading = false;
    drawChip("");
    sync();
    textarea.focus();
  }

  attach.addEventListener("click", () => file.click());
  file.addEventListener("change", () => { takeFile(file.files?.[0]); file.value = ""; });
  textarea.addEventListener("input", sync);
  textarea.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });

  const effort = segmented<GenEffort>({
    label: "Effort", key: "effort", fallback: "medium", onChange: () => drawOptions(),
    options: [
      ["low", "Low", "Less thinking when planning and building parts: cheaper and faster, pages may be thinner"],
      ["medium", "Medium", "The default amount of thinking for planning and building parts"],
      ["high", "High", "Most thinking when planning the page (text, numbers, quizzes): fewer slips, but slower and costs more. Parts are built as on Medium"],
    ],
    ...(opts.guest ? { locked: ["high"] as const, lockedTitle: "Continue with Google to use High" } : {}),
  });

  const hands = segmented<Interactivity>({
    label: "How hands-on", key: "interactivity", fallback: "balanced", onChange: () => drawOptions(),
    options: (Object.keys(INTERACTIVITY) as Interactivity[]).map((k) => [k, INTERACTIVITY[k].split(":")[0], INTERACTIVITY[k]] as const),
  });

  // Reader level. Auto lets the server pick it (Quality+/Lite+); the other modes' planner picks it.
  const level = segmented<LevelChoice>({
    label: "Level", key: "level", fallback: "auto", onChange: () => drawOptions(),
    options: (Object.keys(LEVEL_CHOICES) as LevelChoice[]).map((k) => [k, LEVEL_CHOICES[k].split(":")[0], k === "auto" ? "Auto: chosen from the topic" : LEVEL_CHOICES[k]] as const),
  });

  // Page colours: stamped on the page, so it opens and exports in it. First time = what the app shows now.
  const colors = segmented<"light" | "dark">({
    label: "Page colours", key: "pageMode", fallback: isDark() ? "dark" : "light",
    options: [
      ["light", "Light", "A light page, in the app and in the exported file"],
      ["dark", "Dark", "A dark page, in the app and in the exported file"],
    ],
  });

  // v1 (Nov 2026): only Effort and Page colours are shown (in the mode menu), plus the Think button. Level and How hands-on
  // are hidden and send their defaults (Auto, Balanced; not a remembered choice the reader can no longer see); set
  // MORE_OPTIONS to bring them back.
  const levelValue = () => (MORE_OPTIONS ? level.value() : "auto");
  const handsValue = () => (MORE_OPTIONS ? hands.value() : "balanced");

  // The options sit under the modes in the mode menu (Nov 24 2026; they were behind an "Options" button).
  const optRow = (label: string, hint: string, el: HTMLElement) => h("div.cmp-opt", null, h("div.cmp-opt-head", null, h("span.cmp-opt-label", null, label), h("span.cmp-opt-hint", null, hint)), el);
  const EFFORT_NAMES: Record<GenEffort, string> = { low: "Low", medium: "Medium", high: "High" };
  const mode = dropdown<Quality>({
    // Reader and Explorer only (modes.ts). A saved choice of a mode no longer on the menu falls back to DEFAULT_MODE;
    // old explainers made with other modes still open and show their mode's name.
    label: "Generation mode", key: "quality", fallback: DEFAULT_MODE, onChange: () => drawOptions(),
    options: MODES.map((m) => [m.id, m.name, m.description] as const),
    footer: [
      ...(MORE_OPTIONS ? [optRow("Level", "Who the page is written for", level.el), optRow("How hands-on", "Reading vs. things to play with", hands.el)] : []),
      optRow("Effort", "More thinking: slower, fewer slips", effort.el),
      optRow("Page colours", "Kept when you export", colors.el),
    ],
    // "Explorer · High": Effort shows on the button only when it isn't the default.
    suffix: () => (effort.value() === "medium" ? "" : EFFORT_NAMES[effort.value()]),
  });
  const isChartLab = () => !!modeInfo(mode.value())?.thinking;

  // Think (Explorer): whether Haiku thinks before planning and building each playground. On by default (Nov 24 2026).
  // Measured Oct 2026: off cost ~40% less and was ~25% faster, with a few more charts rejected by the reviewer.
  const thinkStore = stored<"on" | "off">("planThinking", ["on", "off"], "on");
  let thinkOn = thinkStore.load() === "on";
  const think = h("button.cmp-think", { type: "button", "aria-label": "Think" },
    h("span", { "aria-hidden": "true", html: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18h6M10 22h4"/><path d="M12 2a7 7 0 0 0-4 12.74V16a1 1 0 0 0 1 1h6a1 1 0 0 0 1-1v-1.26A7 7 0 0 0 12 2z"/></svg>' }),
    h("span.cmp-think-label", null, "Think"));
  think.addEventListener("click", () => {
    if (!isChartLab()) return;
    thinkOn = !thinkOn;
    thinkStore.save(thinkOn ? "on" : "off");
    drawOptions();
  });

  function drawOptions() {
    mode.redraw();
    const can = isChartLab();
    think.setAttribute("aria-pressed", String(can && thinkOn));
    if (can) think.removeAttribute("aria-disabled");
    else think.setAttribute("aria-disabled", "true");
    think.title = !can ? "Thinking is only for Explorer"
      : thinkOn ? "Thinking on: plans and builds interactive parts more carefully (slower, about 40% more cost). Click to turn off."
      : "Thinking off: cheaper and faster. Click to think before building interactive parts.";
  }
  // Under the box: why it is locked (pending.ts), else nothing.
  const noteEl = h("p.cmp-note", { role: "status" });
  function drawNote() {
    noteEl.textContent = LOCK_NOTE[lock];
  }
  function choices(): ComposerChoices {
    return { quality: mode.value(), effort: effort.value(), interactivity: handsValue(), level: levelValue(),
      planThinking: isChartLab() && thinkOn, colorMode: colors.value() };
  }
  drawOptions();

  const form = h("form.composer", { novalidate: true }, chips, textarea, h("div.cmp-row", null, attach, mode.el, think, send), file);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (send.disabled) return;
    opts.onSubmit({ text: textarea.value.trim(), paper, ...choices() });
    paper = undefined;
    textarea.value = "";
    drawChip("");
    sync();
  });
  form.addEventListener("dragover", (e) => { e.preventDefault(); form.classList.add("is-drag"); });
  form.addEventListener("dragleave", () => form.classList.remove("is-drag"));
  form.addEventListener("drop", (e) => { e.preventDefault(); form.classList.remove("is-drag"); takeFile(e.dataTransfer?.files[0]); });

  const wrap = h("div.cmp-wrap", null, form, noteEl, error);
  /** Let suggestion chips fill the box. */
  (wrap as ComposerEl).fill = (t: string) => { textarea.value = t; sync(); textarea.focus(); };
  (wrap as ComposerEl).choices = choices;
  (wrap as ComposerEl).focusInput = () => textarea.focus();
  // What's typed stays in the box while it is locked.
  (wrap as ComposerEl).setLock = (l: Lock) => {
    if (l === lock) return;
    lock = l;
    form.classList.toggle("is-locked", lock === "question");
    sync();
    drawNote();
  };
  queueMicrotask(() => { sync(); if (opts.autofocus) textarea.focus(); });
  return wrap;
}
