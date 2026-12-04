/* Drives the 验收对话框 of the Dashboard app's page in a real browser (DN024, T376) and
   writes what it saw into #check-result. The page is opened from a file: the replies of the
   server come from the real app, made by the test and put in the page as inert JSON
   (#check-replies); the server itself is tested in tests/component/test_accept_dialog.py. */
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
  // Closing the dialog after a result reloads the page (status_app.js): the check saves what it
  // saw, the reloaded page runs it again, and it goes on from the step it saved (T396).
  const KEY = `accept-check-${mode}`;
  const saved = JSON.parse(sessionStorage.getItem(KEY) || "null");
  sessionStorage.removeItem(KEY);
  if (saved) {
    checks.push(...saved.checks);
    Object.assign(sizes, saved.sizes);
    const navigation = performance.getEntriesByType("navigation")[0];
    check(`reload: closing the dialog reloads the page (before ${saved.then})`,
      navigation && navigation.type === "reload", navigation && navigation.type);
  }
  async function reloads(then) {
    sessionStorage.setItem(KEY, JSON.stringify({checks, sizes, then}));
    document.getElementById("accept-dialog").close();
    // The page is replaced before this ends; the check goes on here only if it is not.
    await pause(5000);
    sessionStorage.removeItem(KEY);
    check(`reload: closing the dialog reloads the page (before ${then})`, false, "the page stayed");
  }
  const replies = JSON.parse(document.getElementById("check-replies").textContent);
  const posted = [];
  // What the next POST gets: the real app's reply (and its status), or a lost connection.
  let next = {reply: replies.accept, status: 200};
  window.fetch = async (url, init) => {
    const path = String(url);
    let reply = {ok: false, message: "unexpected"};
    let status = 200;
    if (init && init.method === "POST") {
      posted.push(JSON.parse(init.body));
      if (next.lost) throw new TypeError("Failed to fetch");
      if (next.cut) {
        // The headers arrive, the body is lost (review r2 F4).
        return {ok: true, status: 200, json: async () => { throw new TypeError("network error"); }};
      }
      ({reply, status} = next);
    } else {
      const task = decodeURIComponent(path.split("/")[3] || "");
      reply = replies.list[task] || reply;
    }
    return new Response(JSON.stringify(reply), {status, headers: {"Content-Type": "application/json"}});
  };
  const acceptOf = task => document.querySelector(`.acts[data-task="${task}"] button[data-act="accept"]`);

  function centred(dialog) {
    const r = box(dialog);
    const left = r.left, right = window.innerWidth - r.right;
    const top = r.top, bottom = window.innerHeight - r.bottom;
    sizes[`${mode}_dialog`] = {w: Math.round(r.width), h: Math.round(r.height), top: Math.round(top), bottom: Math.round(bottom), vw: window.innerWidth, vh: window.innerHeight};
    check("layout: centred across", Math.abs(left - right) <= 2, `${left} / ${right}`);
    check("layout: not to the bottom", bottom >= 8, `bottom gap ${bottom}`);
    check("layout: within the window", top >= 8 && r.height <= window.innerHeight - 16, `${top} / ${r.height}`);
  }

  async function plain() {
    click(acceptOf("T002"));
    const dialog = await until(() => document.getElementById("accept-dialog") && document.getElementById("accept-dialog").open
      && document.querySelector("#accept-dialog .acc-ask:not(p)"), 3000) && document.getElementById("accept-dialog");
    check("plain: no follow-ups is the plain confirmation", dialog && !dialog.querySelector(".acc-fu"),
      `${!!acceptOf("T002")} ${(document.getElementById("accept-dialog") || {}).outerHTML || "no dialog"}`.slice(0, 300));
    if (!dialog) return;
    check("plain: asks to accept", dialog.querySelector(".acc-ask").textContent.startsWith("验收 T002"));
    const r = box(dialog);
    check("plain: as tall as its content", r.height < 300, r.height);
    centred(dialog);
    click(dialog.querySelector(".act-cancel"));
    check("plain: 取消 closes it", !dialog.open);
    check("plain: nothing sent", posted.length === 0);
  }

  async function many() {
    click(acceptOf("T001"));
    const dialog = document.getElementById("accept-dialog");
    const ready = await until(() => dialog.open && dialog.querySelectorAll(".acc-fu").length > 0, 3000);
    check("list: the dialog lists the follow-ups", ready, dialog.querySelectorAll(".acc-fu").length);
    if (!ready) return;
    const items = [...dialog.querySelectorAll(".acc-fu")];
    check("list: every open follow-up", items.length === replies.list.T001.follow_ups.length, items.length);
    check("hold: auto-refresh is held while open", document.documentElement.dataset.holdRefresh !== undefined);
    centred(dialog);
    const list = dialog.querySelector(".acc-list");
    check("scroll: only the list scrolls", list.scrollHeight > list.clientHeight + 10, `${list.scrollHeight} / ${list.clientHeight}`);
    const foot = dialog.querySelector(".acc-foot");
    check("scroll: the buttons stay in view", box(foot).bottom <= box(dialog).bottom + 1 && box(foot).top > box(list).top);
    // Details: shown, folded past three lines, 展开 and 收起.
    const first = items[0];
    const detail = first.querySelector(".acc-fu-detail");
    const more = first.querySelector(".acc-fu-more");
    check("detail: shown by default", detail && detail.textContent.length > 0 && box(detail).height > 0);
    check("detail: a long one is folded with 展开", detail.classList.contains("fold") && !more.hidden && more.textContent === "展开");
    const folded = box(detail).height;
    click(more);
    check("detail: 展开 shows it all, then 收起", !detail.classList.contains("fold") && more.textContent === "收起" && box(detail).height > folded + 10,
      `${folded} → ${box(detail).height}`);
    click(more);
    const short = items[1].querySelector(".acc-fu-detail");
    check("detail: a short one has no 展开", !short.classList.contains("fold") && items[1].querySelector(".acc-fu-more").hidden);
    // Three options in one row, wide or narrow; none picked; a second click takes it back.
    const seg = [...first.querySelectorAll(".acc-seg button")];
    check("options: three, none picked", seg.length === 3 && seg.every(b => b.getAttribute("aria-pressed") === "false"),
      seg.map(b => b.textContent).join("/"));
    check("options: in one row", seg.every(b => Math.abs(box(b).top - box(seg[0]).top) < 2));
    const tall = Math.min(...seg.map(b => box(b).height));
    sizes[`${mode}_option_height`] = Math.round(tall);
    if (mode === "narrow") check("options: at least 44px tall on a narrow screen", tall >= 43.5, tall);
    const go = dialog.querySelector(".acc-go");
    check("submit: 验收 with nothing picked", go.textContent === "验收");
    click(seg[0]);
    check("options: a click picks", seg[0].getAttribute("aria-pressed") === "true");
    click(seg[0]);
    check("options: a second click takes it back", seg[0].getAttribute("aria-pressed") === "false");
    click(seg[0]);
    const note = first.querySelector(".acc-fu-note input");
    note.value = "和下一条合并成一个任务";
    note.dispatchEvent(new Event("input", {bubbles: true}));
    click(items[1].querySelectorAll(".acc-seg button")[1]);
    const third = items[2].querySelector(".acc-fu-note input");
    third.value = "先问一下";
    third.dispatchEvent(new Event("input", {bubbles: true}));
    check("summary: counts the picks", dialog.querySelector(".acc-sum").textContent.startsWith("转任务 1 · 驳回 1 · 未选"),
      dialog.querySelector(".acc-sum").textContent);
    check("submit: names the message", go.textContent === "验收并发给主会话");
    // Hit test: the button a finger lands on is the button, also after scrolling to the end.
    list.scrollTop = list.scrollHeight;
    await pause(50);
    const last = [...dialog.querySelectorAll(".acc-fu")].pop().querySelector(".acc-seg button");
    const lb = box(last);
    const hit = document.elementFromPoint(lb.left + lb.width / 2, lb.top + lb.height / 2);
    check("tap: the last item's option is reachable", hit === last, hit && hit.className);
    const gb = box(go);
    check("tap: the submit button is not covered", document.elementFromPoint(gb.left + gb.width / 2, gb.top + gb.height / 2) === go);
    click(go);
    const shown = await until(() => dialog.querySelector(".acc-res"), 3000);
    check("submit: one request", posted.length === 1, posted.length);
    const sent = posted[0] || {};
    check("submit: the picks and comments", JSON.stringify(sent.follow_ups) === JSON.stringify([
      {follow_up_id: "F-T001-1", decision: "convert", comment: "和下一条合并成一个任务"},
      {follow_up_id: "F-T001-2", decision: "dismiss", comment: ""},
      {follow_up_id: "F-T001-3", decision: null, comment: "先问一下"},
    ]), JSON.stringify(sent.follow_ups));
    check("submit: the page's revision and the listed ids", sent.revision === 1 && sent.follow_ups_seen.length === items.length && /^acc-/.test(sent.command_id));
    check("result: accepted", shown && dialog.querySelector(".acc-res").textContent.includes("已验收 T001"));
    check("result: the words not sent, with 重新发送", dialog.querySelector(".acc-unsent .acc-words")
      && dialog.querySelector(".acc-resend"), dialog.querySelector(".acc-res").textContent.slice(0, 120));
    centred(dialog);
    click(dialog.querySelector(".acc-resend"));
    await until(() => posted.length === 2, 2000);
    check("resend: the same submission again", posted[1] && posted[1].command_id === sent.command_id && posted[1].resend === true);
    // A resend whose answer is lost: the result is unknown, and it can be sent again (review r1 F3).
    await until(() => dialog.querySelector(".acc-resend") && !dialog.querySelector(".acc-resend").disabled, 2000);
    next = {lost: true};
    click(dialog.querySelector(".acc-resend"));
    const unknown = await until(() => {
      const line = dialog.querySelector(".acc-state");
      return line && !line.hidden && line.textContent.includes("结果未知");
    }, 2000);
    check("resend: a lost answer is an unknown result", unknown, (dialog.querySelector(".acc-state") || {}).textContent);
    const resend = dialog.querySelector(".acc-resend");
    check("resend: the button is back", resend && !resend.disabled && resend.textContent === "重新发送", resend && resend.textContent);
    check("resend: 完成 keeps its label", dialog.querySelector(".acc-done").textContent === "完成");
    // The answer's headers arrive but its body does not: unknown as well.
    dialog.querySelector(".acc-state").hidden = true;
    next = {cut: true};
    click(dialog.querySelector(".acc-resend"));
    const cut = await until(() => {
      const line = dialog.querySelector(".acc-state");
      return line && !line.hidden && line.textContent.includes("结果未知");
    }, 2000);
    check("resend: a lost body is an unknown result", cut, (dialog.querySelector(".acc-state") || {}).textContent);
    next = {reply: replies.accept, status: 200};
  }

  async function restarted() {
    // The app restarted after the first submission: the retry is refused with the words, which
    // may be long; the button to send them stays in the fixed footer (review r1 F2).
    click(acceptOf("T003"));
    const opened = () => document.getElementById("accept-dialog");
    const ready = await until(() => opened() && opened().open && opened().querySelectorAll(".acc-fu").length > 0, 3000);
    const dialog = opened();
    check("restart: the dialog lists the follow-ups", ready);
    if (!ready) return;
    next = {reply: replies.restart, status: 409};
    click(dialog.querySelector(".acc-go"));
    const shown = await until(() => dialog.querySelector(".acc-list .acc-words"), 2000);
    check("restart: the words are in the list", shown);
    if (!shown) return;
    centred(dialog);
    const list = dialog.querySelector(".acc-list");
    check("restart: the long words scroll in the list", list.scrollHeight > list.clientHeight + 10, `${list.scrollHeight} / ${list.clientHeight}`);
    const send = dialog.querySelector(".acc-foot .acc-resend");
    const r = send && box(send);
    check("restart: 发给主会话 is in the footer, inside the dialog", r && r.bottom <= box(dialog).bottom + 1 && r.top >= box(dialog).top);
    check("restart: 发给主会话 can be tapped", r && document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === send);
  }

  async function run() {
    // The app's script starts on DOMContentLoaded; this check is parsed before that.
    if (document.readyState === "loading") await new Promise(resolve => document.addEventListener("DOMContentLoaded", resolve));
    await pause(50);
    if (!saved) {
      await plain();
      await many();
      await reloads("restarted");
    }
    if (!saved || saved.then === "restarted") {
      await restarted();
      await reloads("stale");
    }
    await stale();
  }

  async function stale() {
    // The Dashboard started again while the dialog was open: the page token is refused. The
    // notice with its reload button is inside the modal dialog, where it can be tapped (T382,
    // PR #116 review); the page behind the dialog cannot be reached.
    click(acceptOf("T001"));
    const opened = () => document.getElementById("accept-dialog");
    const ready = await until(() => opened() && opened().open && opened().querySelectorAll(".acc-fu").length > 0, 3000);
    const dialog = opened();
    check("stale: the dialog is open", ready);
    if (!ready) return;
    next = {reply: {ok: false, message: "令牌无效：Dashboard 可能已重启，请刷新页面", reason: "token_invalid"}, status: 403};
    click(dialog.querySelector(".acc-go"));
    const shown = await until(() => dialog.querySelector(".stale-token button"), 2000);
    check("stale: the notice is inside the open dialog", shown);
    if (!shown) return;
    const again = dialog.querySelector(".stale-token button");
    again.scrollIntoView({block: "nearest"});
    const r = box(again);
    check("stale: its reload button can be tapped", document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === again);
    check("stale: the page has it too", document.querySelector("body > .stale-token"));
  }

  run().catch(error => check("no exception", false, error && error.stack)).finally(() => {
    const out = document.createElement("pre");
    out.id = "check-result";
    out.textContent = JSON.stringify({checks, sizes});
    document.body.appendChild(out);
  });
})();
