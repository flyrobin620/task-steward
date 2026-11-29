/* Drives the 「备用 N」 tile and the 「新建任务」 dialog of the Dashboard app's page in a real browser
   (DN006 §8.10, T363) and writes what it saw into #check-result. The page is opened from a file,
   so reading the pool and sending fail like a lost connection. */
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
    const tile = document.getElementById("new-task");
    check("tile: in the tiles row", tile && tile.closest("section.tiles"));
    check("tile: not in the header", tile && !tile.closest("header"));
    check("tile: no header button", !document.getElementById("new-session"));
    const status = document.querySelector("section.tiles button.tile[data-tile-st]");
    sizes.tile = tile && Math.round(box(tile).height);
    sizes.status = status && Math.round(box(status).height);
    check("tile: as tall as a status tile", tile && status && Math.abs(box(tile).height - box(status).height) < 2, `${sizes.tile} / ${sizes.status}`);
    check("tile: labelled 备用 with a count", tile && tile.querySelector("span").textContent === "备用" && /^\d+$/.test(tile.querySelector("b").textContent));
    const before = visible();
    click(tile);
    const dialog = await until(() => document.getElementById("new-task-dialog") && document.getElementById("new-task-dialog").open, 2000)
      && document.getElementById("new-task-dialog");
    check("dialog: the tile opens it", dialog);
    if (!dialog) return;
    check("dialog: the tile filters nothing", visible() === before, `${visible()} / ${before}`);
    check("dialog: titled 新建任务", dialog.querySelector("h2").textContent === "新建任务");
    const area = await until(() => dialog.querySelector("textarea"), 3000) && dialog.querySelector("textarea");
    check("dialog: a field for the request", area);
    if (!area) return;
    check("dialog: the pool is shown", dialog.querySelector(".ns-pool"));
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
