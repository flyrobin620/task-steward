/* Drives 「＋ 新建任务」 beside the title and the 「新建任务」 dialog of the Dashboard app's page in a
   real browser (DN006 §8.10, T363, T375) and writes what it saw into #check-result. The page is
   opened from a file, so reading the pool and sending fail like a lost connection. */
(() => {
  "use strict";
  const mode = new URLSearchParams(location.search).get("mode") || "wide";
  const checks = [], sizes = {};
  const check = (name, ok, detail) => checks.push({name, ok: !!ok, detail: detail === undefined ? "" : String(detail)});
  const box = el => el.getBoundingClientRect();
  const click = el => el.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true, view: window}));
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  async function until(test, ms) {
    for (let waited = 0; waited < ms; waited += 50) {
      if (test()) return true;
      await pause(50);
    }
    return test();
  }
  const visible = () => [...document.querySelectorAll(".card")].filter(c => box(c).height > 0).length;

  async function run() {
    const entry = document.getElementById("new-task");
    const hero = document.getElementById("hero"), h1 = hero.querySelector("h1"), more = document.getElementById("hero-more");
    const text = el => el.innerText.replace(/\s+/g, " ").trim();
    check("entry: beside the title in the header", entry && entry.closest("#hero") && entry.previousElementSibling === h1.parentElement);
    check("entry: not in the tiles row", entry && !entry.closest("section.tiles"));
    check("tiles: no 「备用」 tile", ![...document.querySelectorAll("section.tiles .tile")].some(t => text(t).includes("备用")));
    check("entry: no other header button", !document.getElementById("new-session"));
    if (!entry) return;
    const label = text(entry), badge = entry.querySelector(".nt-n");
    sizes.entry = [Math.round(box(entry).left), Math.round(box(entry).top), Math.round(box(entry).width), Math.round(box(entry).height), label];
    // 「＋ 新建 N」 on a narrow screen and up to 1120px wide, 「＋ 新建任务 N」 above.
    check("entry: labelled", mode === "wide" ? /^＋ ?新建任务 ?\d+$/.test(label) : /^＋ ?新建 ?\d+$/.test(label), label);
    check("entry: in view without scrolling", box(entry).right <= document.documentElement.clientWidth && box(entry).bottom <= innerHeight && box(entry).top >= 0);
    check("entry: the spare count is a badge", badge && /^\d+$/.test(badge.textContent));
    // The page has no spare sessions: the badge is amber and the entry still opens the dialog.
    check("entry: amber at 0", badge && badge.textContent === "0" && badge.classList.contains("zero")
      && getComputedStyle(badge).backgroundColor === "rgb(251, 191, 36)", badge && getComputedStyle(badge).backgroundColor);
    // Readable: the label and the badge, at 0 and above, at least 4.5:1 (WCAG AA for small text; PR #104 review).
    const rgb = c => (c.match(/[\d.]+/g) || []).slice(0, 3).map(Number);
    const lum = c => {
      const [r, g, b] = rgb(c).map(v => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05); };
    const solid = el => getComputedStyle(el).backgroundColor;
    const contrast = () => [ratio(getComputedStyle(entry).color, solid(entry)), ratio(getComputedStyle(badge).color, solid(badge))];
    const atZero = contrast();
    badge.classList.remove("zero");
    const above = contrast();
    badge.classList.add("zero");
    sizes.contrast = [...atZero, ...above].map(v => Math.round(v * 100) / 100);
    check("entry: readable at 0 and above", [...atZero, ...above].every(v => v >= 4.5), sizes.contrast);
    // It costs no height: the header and the first card stay where they are without it.
    const at = () => [Math.round(box(hero).height), Math.round(box(document.querySelector("#board .card")).top)];
    const withEntry = at();
    entry.style.display = "none";
    const without = at();
    entry.style.display = "";
    sizes.header = [withEntry, without];
    check("header: the entry costs no height", withEntry[0] === without[0] && withEntry[1] === without[1], sizes.header);
    const block = box(h1.parentElement);
    const middle = r => r.top + r.height / 2;
    check("header: one row with the title", Math.abs(middle(box(entry)) - middle(block)) < 3, [box(entry).top, box(entry).bottom, block.top, block.bottom].map(Math.round));
    if (mode !== "narrow") check("header: as tall as the title block", Math.abs(box(hero).height - block.height) < 2, [box(hero).height, block.height].map(Math.round));
    check("title: whole when it fits", h1.textContent === "TaskSteward Dashboard" && h1.scrollWidth <= h1.clientWidth + 1, `${h1.textContent} ${h1.scrollWidth}/${h1.clientWidth}`);
    if (mode === "narrow") {
      check("narrow: as tall as 「⋯」", Math.abs(box(entry).height - box(more).height) < 1, `${box(entry).height} / ${box(more).height}`);
      const hit = getComputedStyle(entry, "::after");
      check("narrow: the hit area is about 44px tall", Math.round(box(entry).height - parseFloat(hit.top) - parseFloat(hit.bottom)) >= 44, `${hit.top} ${hit.bottom}`);
      check("narrow: a press just above it hits it", document.elementFromPoint(box(entry).left + box(entry).width / 2, box(entry).top - 5) === entry);
      // A narrower title row (a wider font on a phone): the title gives way rather than being cut.
      const main = document.querySelector("main"), pad = main.style.paddingRight;
      main.style.paddingRight = `${h1.clientWidth - 90}px`;
      window.dispatchEvent(new Event("resize"));
      check("title: gives way when cut off", h1.textContent === "Dashboard" && h1.title === "TaskSteward Dashboard" && h1.scrollWidth <= h1.clientWidth + 1, `${h1.textContent} ${h1.scrollWidth}/${h1.clientWidth}`);
      main.style.paddingRight = pad;
      window.dispatchEvent(new Event("resize"));
      check("title: whole again when it fits", h1.textContent === "TaskSteward Dashboard" && !h1.title, h1.textContent);
    }
    // Fields on a phone or tablet (T375): iOS zooms into one under 16px when it gets the focus.
    const touch = mode === "narrow" || mode === "tablet";
    const fields = () => Array.from(document.querySelectorAll("input:not([type=checkbox]):not([type=radio]), textarea, select"));
    const fontOf = el => parseFloat(getComputedStyle(el).fontSize);
    if (touch) {
      check("touch: a coarse pointer", matchMedia("(pointer:coarse)").matches);
      check("touch: every field is 16px", fields().length > 0 && fields().every(f => fontOf(f) >= 16), fields().map(fontOf).join(","));
      const q = document.getElementById("q"), first = () => box(document.querySelector("#board .card")).top;
      const at16 = [box(q).height, first(), box(hero).height];
      q.style.setProperty("font-size", "14px", "important"); q.style.lineHeight = "1.6";
      const at14 = [box(q).height, first(), box(hero).height];
      q.style.removeProperty("font-size"); q.style.lineHeight = "";
      sizes.search = [at16, at14].map(v => v.map(Math.round));
      check("touch: the 16px search box keeps its height", at16.every((v, i) => Math.abs(v - at14[i]) < 0.5), sizes.search);
    } else {
      check("desktop: fields keep the page's size", fields().every(f => fontOf(f) < 16), fields().map(fontOf).join(","));
    }
    const before = visible();
    click(entry);
    const dialog = await until(() => document.getElementById("new-task-dialog") && document.getElementById("new-task-dialog").open, 2000)
      && document.getElementById("new-task-dialog");
    check("dialog: the entry opens it", dialog);
    if (!dialog) return;
    check("dialog: the entry filters nothing", visible() === before, `${visible()} / ${before}`);
    check("dialog: titled 新建任务", dialog.querySelector("h2").textContent === "新建任务");
    const area = await until(() => dialog.querySelector("textarea"), 3000) && dialog.querySelector("textarea");
    check("dialog: a field for the request", area);
    if (area && touch) check("touch: the dialog's field is 16px", fontOf(area) >= 16, getComputedStyle(area).fontSize);
    if (!area) return;
    check("dialog: the pool is shown", dialog.querySelector(".ns-pool"));
    check("entry: the count follows the pool", badge.textContent === "0" && badge.classList.contains("zero") && entry.title.includes("没有可用的备用会话"), entry.title);
    check("dialog: sending is possible without a spare", !area.disabled);
    const r = box(dialog), vw = document.documentElement.clientWidth, vh = window.innerHeight;
    const cs = getComputedStyle(dialog), body = dialog.querySelector(".ns-body");
    sizes.dialog = [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height), vw, vh];
    sizes.css = [cs.height, cs.maxHeight, cs.marginTop, cs.display, body && body.scrollHeight, body && getComputedStyle(body).flex, body && Math.round(box(body).height)];
    check("layout: centred across", Math.abs(r.left - (vw - r.right)) < 3, sizes.dialog);
    check("layout: centred down", Math.abs(r.top - (vh - r.bottom)) < 3, sizes.dialog);
    check("layout: as tall as its content, not to the bottom", r.bottom < vh - 8 && r.height < vh * 0.9, sizes.dialog);
    check("layout: within the window", r.left >= 0 && r.right <= vw, sizes.dialog);
    area.value = "给 workdeck 门户加一个深色主题";
    click([...dialog.querySelectorAll("button")].find(b => b.textContent === "发送"));
    const quote = dialog.querySelector(".ns-quote");
    check("confirm: the words are shown", quote && quote.textContent === "给 workdeck 门户加一个深色主题");
    check("confirm: it asks to send to the main session", dialog.textContent.includes("发给主会话"));
    click([...dialog.querySelectorAll("button")].find(b => b.textContent === "返回修改"));
    check("back: the words are kept", dialog.querySelector("textarea") && dialog.querySelector("textarea").value === "给 workdeck 门户加一个深色主题");
    click([...dialog.querySelectorAll("button")].find(b => b.textContent === "发送"));
    click([...dialog.querySelectorAll("button")].find(b => b.textContent === "确认发送"));
    const unknown = await until(() => dialog.textContent.includes("结果未知"), 3000);
    check("send: a lost connection is an unknown result", unknown, dialog.textContent.slice(0, 120));
    click([...dialog.querySelectorAll(".ns-actions button")].find(b => b.textContent === "关闭"));
    const shut = await until(() => !dialog.open, 1000);
    check("close: the dialog closes", shut);
  }

  function go() {
    run().catch(error => check("no error", false, error && error.stack || error)).finally(() => {
      const out = document.createElement("pre");
      out.id = "check-result";
      out.textContent = JSON.stringify({mode, checks, sizes});
      document.body.append(out);
    });
  }
  // After the page's own script has set up its buttons (it waits for DOMContentLoaded).
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => setTimeout(go, 0));
  else setTimeout(go, 0);
})();
