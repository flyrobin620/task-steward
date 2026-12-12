/* TaskSteward Dashboard app: the user's direct actions (DN021). Talks only to its own server. */
(() => {
  "use strict";
  const LABELS = {accept: "验收", reject: "退回", cancel: "取消"};
  // Cards with an unsent reason or a request in flight. They are tracked here rather than found
  // in the page: the filters (status.js) take cards out of the document.
  const pending = new Set();
  const sending = new WeakSet();

  /* Copy plain text to the clipboard, updating the button label briefly. */
  async function copyWords(text, button) {
    const before = button.textContent;
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (_) {
      ok = false;
    }
    if (!ok) {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      const host = (button && button.closest && button.closest("dialog[open]")) || document.body;
      host.append(area);
      area.focus();
      area.select();
      try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
      area.remove();
    }
    button.textContent = ok ? "已复制" : "请手动选中复制";
    window.setTimeout(() => { if (button.isConnected) button.textContent = before; }, 2000);
  }

  /* While anything is unsent or a document is open, the root carries data-hold-refresh and
     status.js skips reloads. */
  function hold() {
    for (const box of pending) {
      // A rejection's reason, or an answer being written, confirmed or followed (T357).
      const text = box.querySelector(".reason textarea, .qa-free textarea");
      const busy = box.dataset.qaBusy !== undefined;
      if (!sending.has(box) && !busy && !(text && text.value.trim())) pending.delete(box);
    }
    const open = document.documentElement.dataset.docOpen !== undefined;
    if (pending.size || open) document.documentElement.dataset.holdRefresh = "";
    else delete document.documentElement.dataset.holdRefresh;
  }

  /* A write request refused for its page token (reason token_invalid): the Dashboard started
     again since this page was opened (DN032 T6). Say so once, with a reload button,
     instead of leaving only the card's own failure line: at the top of the page and inside an
     open dialog, where the page behind it cannot be reached (PR #116 review). */
  function staleTokenNotice() {
    const fetchFirst = window.fetch.bind(window);
    let shown = false;
    window.fetch = async (...args) => {
      const response = await fetchFirst(...args);
      if (response.status === 403 && !shown) {
        response.clone().json().then(body => {
          if (shown || !body || body.reason !== "token_invalid") return;
          shown = true;
          const bar = () => {
            const node = document.createElement("div");
            node.className = "stale-token";
            node.setAttribute("role", "alert");
            node.append("Dashboard 已重启，这个页面的令牌已失效：请刷新页面 ");
            const again = document.createElement("button");
            again.type = "button";
            again.textContent = "刷新";
            again.addEventListener("click", () => window.location.reload());
            node.append(again);
            return node;
          };
          document.body.prepend(bar());
          for (const dialog of document.querySelectorAll("dialog[open]")) dialog.prepend(bar());
        }).catch(() => {});
      }
      return response;
    };
  }

  function start() {
    const meta = document.querySelector('meta[name="tsw-token"]');
    if (!meta) return;
    const token = meta.content;
    staleTokenNotice();
    documents();
    lazyDetails();
    preferenceForms(token);
    answers(token);
    newTask(token);
    const accepting = acceptDialog(token);
    document.addEventListener("input", event => {
      const box = event.target instanceof Element ? event.target.closest(".acts") : null;
      if (box && event.target.matches(".reason textarea")) { pending.add(box); hold(); }
    });
    // Delegated: the filters (status.js) take cards out of the page and put them back later.
    document.addEventListener("click", event => {
      const target = event.target instanceof Element ? event.target : null;
      const button = target ? target.closest("button[data-act], button[data-reject]") : null;
      const box = button ? button.closest(".acts") : null;
      if (!box || button.disabled) return;
      if (button.dataset.act === "reject") toggleReason(box);
      else if (button.dataset.act === "accept") accepting.open(box);
      else if (button.dataset.act) confirmAndSend(box, button.dataset.act, token);
      else if (button.dataset.reject === "send") sendReason(box, token);
      else if (button.dataset.reject === "close") toggleReason(box, false);
    });
  }

  /* Lazy-load card briefs, revision history and details on first expand (DN022 §13.5). */
  function lazyDetails() {
    const loaded = new Set();
    const inflight = new Map();
    function emptyNote(text) {
      const p = document.createElement("p");
      p.className = "none";
      p.textContent = text;
      return p;
    }
    function formatTimes(root) {
      const now = Date.now();
      for (const t of root.querySelectorAll("time[datetime]")) {
        if (t.nextElementSibling?.classList.contains("rel")) continue;
        const at = Date.parse(t.getAttribute("datetime"));
        if (!Number.isFinite(at)) continue;
        const minutes = Math.round((now - at) / 60000);
        const rel = document.createElement("span");
        rel.className = "rel";
        rel.textContent = minutes < 1 ? " · 刚刚" : minutes < 60 ? ` · ${minutes} 分钟前`
          : minutes < 2880 ? ` · ${Math.round(minutes / 60)} 小时前` : ` · ${Math.round(minutes / 1440)} 天前`;
        t.after(rel);
      }
    }
    function load(taskId, card) {
      if (loaded.has(taskId)) return;
      let req = inflight.get(taskId);
      if (!req) {
        req = fetch(`./api/tasks/${encodeURIComponent(taskId)}/brief`, {credentials: "same-origin"})
          .then(res => { if (!res.ok) throw new Error(`HTTP ${res.status}`); return res.json(); })
          .finally(() => inflight.delete(taskId));
        inflight.set(taskId, req);
      }
      req.then(data => {
        if (!data || !data.ok) return;
        const scope = card || document.getElementById(`task-${taskId}`);
        if (!scope) return;
        const brief = scope.querySelector("details.brief:not(.history)");
        if (brief) {
          const box = brief.querySelector(".body");
          if (box) {
            if (data.brief) box.innerHTML = data.brief;
            else box.replaceChildren(emptyNote("无"));
            formatTimes(box);
          }
          delete brief.dataset.lazyBrief;
        }
        const hist = scope.querySelector("details.brief.history");
        if (hist) {
          const sum = hist.querySelector("summary");
          const box = hist.querySelector(".body");
          if (data.history_count > 0 && sum) sum.textContent = `历史任务书（${data.history_count}）`;
          if (box) {
            if (data.history) box.innerHTML = data.history;
            else box.replaceChildren(emptyNote("没有更早的 revision 记录。"));
            formatTimes(box);
          }
          delete hist.dataset.lazyBrief;
        }
        const more = scope.querySelector("details.more");
        if (more) {
          const box = more.querySelector(".body");
          if (box) {
            if (data.more) box.innerHTML = data.more;
            else box.replaceChildren(emptyNote("无"));
            formatTimes(box);
          }
          delete more.dataset.lazyMore;
        }
        loaded.add(taskId);
      }).catch(() => {
        const scope = card || document.getElementById(`task-${taskId}`);
        if (!scope) return;
        for (const d of scope.querySelectorAll("details[data-lazy-brief], details[data-lazy-more]")) {
          if (!d.open) continue;
          const box = d.querySelector(".body");
          if (box) box.replaceChildren(emptyNote("加载失败，请收起后重试。"));
        }
      });
    }
    document.addEventListener("toggle", event => {
      const target = event.target;
      if (!(target instanceof HTMLDetailsElement) || !target.open) return;
      const taskId = target.dataset.lazyBrief || target.dataset.lazyMore;
      if (!taskId) return;
      load(taskId, target.closest("article.card"));
    }, true);
  }

  /* Answering a worker's question on its card (DN025 "在 Dashboard 中回答问题", T357):
     pick an option or write, confirm, and the app delivers the words to the worker's session,
     where the hook records them and the worker registers the answer. The app records nothing
     itself; the progress after sending is read from the ledger. */
  function answers(token) {
    const state = new WeakMap();  // .qa -> {words, command, late, timer}
    const POLL_MS = 2000, QUIET_MS = 30000, STOP_MS = 120000;

    function commandId() {
      const random = window.crypto && window.crypto.randomUUID
        ? window.crypto.randomUUID()
        : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
      return `dashboard-answer-${random}`;
    }
    function el(tag, cls, text) {
      const node = document.createElement(tag);
      if (cls) node.className = cls;
      if (text !== undefined) node.textContent = text;
      return node;
    }
    function button(label, action, primary) {
      const b = el("button", primary ? "qa-go" : "qa-back", label);
      b.type = "button";
      b.dataset.qa = action;
      return b;
    }
    function quote(words, cls) {
      return el("blockquote", cls || "", words);
    }
    function info(qa) {
      return {task: qa.dataset.task, request: qa.dataset.request};
    }
    function busy(qa, on) {
      if (on) qa.dataset.qaBusy = ""; else delete qa.dataset.qaBusy;
      pending.add(qa);
      hold();
    }
    function step(qa, cls, ...nodes) {
      const ans = qa.querySelector(".qa-ans");
      const box = qa.querySelector(".qa-step");
      if (!box) return null;
      if (ans) ans.hidden = true;
      box.hidden = false;
      box.className = `qa-step ${cls}`;
      box.replaceChildren(...nodes);
      return box;
    }
    function back(qa) {
      const s = state.get(qa);
      if (s && s.timer) window.clearTimeout(s.timer);
      state.delete(qa);
      const ans = qa.querySelector(".qa-ans");
      const box = qa.querySelector(".qa-step");
      if (box) { box.hidden = true; box.replaceChildren(); }
      if (ans) ans.hidden = false;
      busy(qa, false);
    }
    function confirmStep(qa, words) {
      if (!words) return;
      const {task, request} = info(qa);
      state.set(qa, {words, command: commandId(), late: false});
      busy(qa, true);
      const box = step(
        qa, "confirm",
        el("div", "qa-confirm-t", `把下面这句话发给 ${task} 的 worker，作为你的答复？`),
        quote(words),
        el("div", "qa-fine", `回答 ${request} · 原话发到 worker 会话，与你在那里输入的相同，由 worker 登记`),
        Object.assign(el("div", "qa-btns"), {}),
      );
      const row = box.querySelector(".qa-btns");
      row.append(button("确认发送", "go", true), button("返回修改", "back"));
      row.querySelector("button").focus();
    }
    async function deliver(qa, late) {
      const s = state.get(qa);
      if (!s) return;
      if (late) s.late = true;
      const {task, request} = info(qa);
      step(qa, "sending", Object.assign(el("div", "qa-spin"), {}), quote(s.words));
      qa.querySelector(".qa-spin").append(el("i"), document.createTextNode("正在发送…"));
      let response = null, body = {};
      try {
        response = await fetch(`/api/tasks/${encodeURIComponent(task)}/answer`, {
          method: "POST",
          headers: {"Content-Type": "application/json", "X-TSW-Token": token},
          body: JSON.stringify({request_id: request, text: s.words, command_id: s.command, late: s.late}),
          credentials: "same-origin",
          referrerPolicy: "same-origin",
        });
        body = await response.json().catch(() => ({}));
      } catch (_) {
        response = null;
      }
      if (response && response.ok && body.ok) return follow(qa, body, Date.now());
      const code = body.code || (response ? `http_${response.status}` : "network");
      if (code === "answered") return answered(qa, body.effective || {});
      if (code === "changed" || code === "command_reused") {
        return refused(qa, "没有发出：任务在你打开页面之后有变化", body.message, true);
      }
      if (code === "unsupported") {
        return refused(
          qa,
          "当前宿主不支持直接投递",
          body.message || "请复制下面的原话，在 worker 会话中直接回复。",
          false,
          true,
        );
      }
      if (code === "not_running") {
        return refused(qa, "没有发出：worker 会话不在运行", `${body.message || ""}。可以在 worker 会话中回答，或在主会话中回答。`, false, true);
      }
      if (code === "failed") {
        return refused(qa, "没有发出", `${body.message || ""}。可以在 worker 会话中回答，或在主会话中回答。`, false, true);
      }
      if (code === "unknown" || code === "network" || (response && response.status >= 500)) return unknown(qa);
      return refused(qa, "没有发出", body.message || `HTTP ${response ? response.status : ""}`, true);
    }
    function follow(qa, body, since) {
      const s = state.get(qa);
      const {task} = info(qa);
      // Sent: the words are in the result now, not a draft that holds the refresh (review F4).
      const draft = qa.querySelector(".qa-free textarea");
      if (draft && draft.value.trim() === s.words.trim()) {
        draft.value = "";
        draft.style.height = "";
        qa.querySelector(".qa-send").disabled = true;
      }
      const lines = el("ul", "qa-progress");
      const box = step(
        qa, "done",
        el("div", "qa-res ok", body.duplicate ? `✓ 之前已发到 ${task} 的 worker 会话` : `✓ 已发到 ${task} 的 worker 会话`),
        quote(s.words),
        lines,
      );
      if (!box) return;
      const render = (progress) => {
        const items = [["sent", "已发出"], ["received", "worker 已收到"], ["registered", "已登记答复"]];
        const reached = {sent: 0, received: 1, registered: 2}[progress.state];
        lines.replaceChildren(...items.map(([key, label], i) => {
          const li = el("li", reached !== undefined && i <= reached ? "on" : "", label);
          if (key === "received" && progress.message_id && i <= reached) li.textContent += `（${progress.message_id}）`;
          return li;
        }));
        const note = box.querySelector(".qa-fine");
        if (note) note.remove();
        let text = "";
        if (progress.state === "registered") text = "worker 已按你的答复继续；app 中的提问框会在它这一轮结束时换掉。";
        else if (progress.late) text = "问题此前已有答复：worker 会按迟到答复处理（你的话优先于主会话代答）。";
        else if (progress.state === "answered") text = "问题已由别处答复，worker 会按迟到答复处理。";
        else if (progress.state === "sent" && (body.unconfirmed || Date.now() - since > QUIET_MS)) {
          text = body.unconfirmed
            ? "上次发送时出错，还没看到 worker 会话收到。为免重复，不会再发同一次答复；打开 worker 会话查看，确实没收到时可以「重新发送」。"
            : "已写入，worker 会话还没有收到：它可能在等待其他确认。不会自动重发，可以打开 worker 会话查看。";
        }
        if (text) box.append(el("div", "qa-fine", text));
        const again = box.querySelector('button[data-qa="resend"]');
        if (progress.state === "sent" && body.unconfirmed && !again) {
          const row = el("div", "qa-btns");
          row.append(button("重新发送", "resend", true));
          box.append(row);
        } else if (progress.state !== "sent" && again) {
          again.parentElement.remove();
        }
      };
      render(body);
      busy(qa, true);
      const poll = async () => {
        let progress = null;
        try {
          const {request} = info(qa);
          const query = `request_id=${encodeURIComponent(request)}&command_id=${encodeURIComponent(s.command)}`;
          const r = await fetch(`/api/tasks/${encodeURIComponent(task)}/answer?${query}`, {
            credentials: "same-origin",
            referrerPolicy: "same-origin",
          });
          progress = await r.json();
        } catch (_) { progress = null; }
        if (progress && progress.ok) render(progress);
        const done = progress && (progress.state === "registered" || progress.late || progress.state === "answered");
        if (done || Date.now() - since > STOP_MS || !progress || !progress.ok) {
          busy(qa, false);  // auto-refresh may show the new state from here on
          return;
        }
        s.timer = window.setTimeout(poll, POLL_MS);
      };
      s.timer = window.setTimeout(poll, POLL_MS);
    }
    function answered(qa, effective) {
      const s = state.get(qa);
      const box = step(
        qa, "warn",
        el("div", "qa-res warn", "这个问题已经有答复，你这次的话没有发出"),
        el("div", "qa-prev", `生效的答复（${effective.by || "其他渠道"}）：${effective.text || "—"}`),
        quote(`你刚写的：${s.words}`, "mine"),
        el("div", "qa-btns"),
        el("div", "qa-fine", "「仍发给 worker」把你的话发到 worker 会话，由它按迟到答复处理：你的话优先于主会话代答，与你此前的答复冲突时它会再问你。"),
      );
      box.querySelector(".qa-btns").append(button("仍发给 worker", "late", true), button("知道了", "back"));
    }
    function refused(qa, head, why, reload, copy) {
      const s = state.get(qa);
      const box = step(
        qa, "unknown",
        el("div", "qa-res err", `✗ ${head}`),
        el("div", "qa-fine", why || ""),
        quote(`你写的（没有发出，可复制）：${s.words}`, "mine"),
        el("div", "qa-btns"),
      );
      const row = box.querySelector(".qa-btns");
      if (copy) {
        const cp = button("复制原话", "copy", true);
        cp.addEventListener("click", () => copyWords(s.words, cp));
        row.append(cp);
      }
      if (reload) row.append(button("刷新", "reload", true));
      row.append(button("返回", "back"));
    }
    function unknown(qa) {
      const s = state.get(qa);
      const box = step(
        qa, "unknown",
        el("div", "qa-res err", "⚠ 结果未知：发送时出错，不知道 worker 会话是否收到"),
        quote(s.words),
        el("div", "qa-fine", "重试会先按账本核对 worker 会话是否已收到同样的话，收到了就不再发。"),
        el("div", "qa-btns"),
      );
      box.querySelector(".qa-btns").append(button("重试", "retry", true), button("刷新页面查看", "reload"));
    }

    document.addEventListener("input", event => {
      const area = event.target instanceof Element ? event.target.closest(".qa-free textarea") : null;
      if (!area) return;
      const qa = area.closest(".qa");
      qa.querySelector(".qa-send").disabled = !area.value.trim();
      area.style.height = "auto";
      area.style.height = `${Math.min(area.scrollHeight, 200)}px`;
      pending.add(qa);
      hold();
    });
    document.addEventListener("keydown", event => {
      const area = event.target instanceof Element ? event.target.closest(".qa-free textarea") : null;
      if (area && event.key === "Enter" && (event.ctrlKey || event.metaKey) && area.value.trim()) {
        event.preventDefault();
        confirmStep(area.closest(".qa"), area.value.trim());
      }
    });
    document.addEventListener("click", event => {
      const target = event.target instanceof Element ? event.target : null;
      const b = target ? target.closest(".qa button") : null;
      if (!b || b.disabled) return;
      const qa = b.closest(".qa");
      if (b.classList.contains("qa-opt")) confirmStep(qa, b.textContent);
      else if (b.classList.contains("qa-send")) confirmStep(qa, qa.querySelector(".qa-free textarea").value.trim());
      else if (b.classList.contains("qa-more")) {
        qa.classList.toggle("open");
        b.textContent = qa.classList.contains("open") ? "收起" : "展开全文";
      } else if (b.dataset.qa === "go") deliver(qa, false);
      else if (b.dataset.qa === "late") deliver(qa, true);
      else if (b.dataset.qa === "retry") deliver(qa, false);
      else if (b.dataset.qa === "resend") {
        // A new answer with the same words: the user saw that the session never got them.
        const s = state.get(qa);
        if (s) { if (s.timer) window.clearTimeout(s.timer); s.command = commandId(); deliver(qa, s.late); }
      }
      else if (b.dataset.qa === "back") back(qa);
      else if (b.dataset.qa === "reload") window.location.reload();
    });

    /* The task flow: a card waiting on a question opens the same panel in a dialog. */
    let dialog = null;
    // Puts the panel shown in the dialog back on its card and lets the page refresh again; called
    // by every way of closing (the close event alone was not always delivered in a headless
    // browser, T363). Doing it twice does nothing more.
    let restore = () => {};
    const closed = () => {
      if (dialog && dialog.open) return;  // a late close event after the dialog opened again
      restore();
      delete document.documentElement.dataset.docOpen;
      hold();
    };
    document.addEventListener("click", event => {
      const target = event.target instanceof Element ? event.target : null;
      const node = target ? target.closest('.fnode[data-flags~="asking"]') : null;
      if (!node || event.defaultPrevented) return;
      const source = document.querySelector(`#task-${CSS.escape(node.dataset.id)} .qa`);
      if (!source) return;
      event.preventDefault();
      if (!dialog) {
        dialog = el("dialog", "qa-dlg");
        dialog.addEventListener("click", e => { if (e.target === dialog) { dialog.close(); closed(); } });
        dialog.addEventListener("close", closed);
        document.body.append(dialog);
      }
      const bar = el("div", "qa-dlg-bar");
      const link = el("a", "tid", node.dataset.id);
      link.href = `tasks/${encodeURIComponent(node.dataset.id)}`;
      const title = source.closest(".card") ? source.closest(".card").querySelector("h3") : null;
      const close = button("✕", "close");
      close.className = "qa-x";
      close.setAttribute("aria-label", "关闭");
      close.addEventListener("click", () => { dialog.close(); closed(); });
      bar.append(link, el("b", "", title ? title.textContent : ""), close);
      const body = el("div", "qa-dlg-body");
      // The panel itself moves into the dialog and back when it closes: a copy would show its
      // state without it (review F3).
      const place = document.createComment("qa");
      source.replaceWith(place);
      body.append(source);
      restore = () => { if (place.parentNode) place.replaceWith(source); };
      dialog.replaceChildren(bar, body);
      document.documentElement.dataset.docOpen = "";
      hold();
      dialog.showModal();
    });
  }

  function info(box) {
    return {task: box.dataset.task, revision: Number(box.dataset.revision)};
  }

  /* The reason for a rejection is typed in the card itself and sent with its own button. */
  function toggleReason(box, open) {
    let form = box.querySelector(".reason");
    if (!form) {
      const {task, revision} = info(box);
      form = document.createElement("div");
      form.className = "reason";
      form.hidden = true;
      const label = document.createElement("label");
      label.textContent = `退回 ${task}（revision ${revision}）的理由`;
      const text = document.createElement("textarea");
      text.rows = 3;
      text.placeholder = "写明还缺什么、要改什么；会原样记入账本";
      label.appendChild(text);
      const send = document.createElement("button");
      send.type = "button";
      send.className = "act act-reject-send";
      send.dataset.reject = "send";
      send.textContent = "发送退回";
      const close = document.createElement("button");
      close.type = "button";
      close.className = "act act-cancel";
      close.dataset.reject = "close";
      close.textContent = "收起";
      form.append(label, send, close);
      box.appendChild(form);
    }
    form.hidden = open === undefined ? !form.hidden : !open;
    // Folding the box keeps its draft (and the hold on auto-refresh) until it is sent or cleared.
    if (!form.hidden) form.querySelector("textarea").focus();
  }

  function sendReason(box, token) {
    const text = box.querySelector(".reason textarea");
    const reason = text ? text.value.trim() : "";
    if (!reason) {
      show(box, false, "退回须写明理由");
      if (text) text.focus();
      return;
    }
    send(box, "reject", token, reason);
  }

  function confirmAndSend(box, action, token) {
    const {task, revision} = info(box);
    if (window.confirm(`${LABELS[action]} ${task}（revision ${revision}）？`)) send(box, action, token, null);
  }

  async function send(box, action, token, reason) {
    const {task, revision} = info(box);
    const buttons = box.querySelectorAll("button");
    for (const b of buttons) b.disabled = true;
    sending.add(box);
    pending.add(box);
    hold();
    show(box, null, "正在提交…");
    try {
      const response = await fetch(`/api/tasks/${encodeURIComponent(task)}/${action}`, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-TSW-Token": token},
        body: JSON.stringify({revision, reason}),
        credentials: "same-origin",
        referrerPolicy: "same-origin",
      });
      const body = await response.json().catch(() => ({message: `HTTP ${response.status}`}));
      if (response.ok && body.ok) {
        show(box, true, `已${LABELS[action]}（账本序号 ${body.sequence}），正在刷新…`);
        window.setTimeout(() => window.location.reload(), 1200);
        return;
      }
      show(box, false, body.message || `HTTP ${response.status}`);
    } catch (error) {
      show(box, false, `请求失败：${error}`);
    }
    for (const b of buttons) b.disabled = false;
    sending.delete(box);
    hold();
  }

  function show(box, ok, text) {
    const node = box.querySelector(".act-result");
    if (!node) return;
    node.textContent = text;
    node.dataset.ok = ok === null ? "" : String(ok);
  }

  /* The standing-preferences page (DN044 §2, T290): the forms are in the page, hidden until
     opened; each one is confirmed and posted to /api/preferences/..., where the app runs the same
     tools as tsw preference record / revoke as the user. Every rule is checked there. */
  function preferenceForms(token) {
    const OTHER = "__other__";
    const sent = new WeakMap();
    function commandId() {
      const random = window.crypto && window.crypto.randomUUID
        ? window.crypto.randomUUID()
        : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
      return `dashboard-pref-${random}`;
    }
    function field(form, name) {
      const node = form.querySelector(`[name="${name}"]`);
      return node ? node.value : "";
    }
    function scopeOf(form) {
      const chosen = field(form, "scope");
      return (chosen === OTHER ? field(form, "scope_other") : chosen).trim();
    }
    function open(box, which) {
      for (const form of box.querySelectorAll(".pref-form")) {
        form.hidden = form.dataset.form !== which ? true : !form.hidden;
        if (!form.hidden) {
          const first = form.querySelector("textarea, input");
          if (first) first.focus();
        }
      }
    }
    function close(box) {
      for (const form of box.querySelectorAll(".pref-form")) {
        if (form.dataset.form !== "record") form.hidden = true;
      }
    }
    function request(box, action) {
      const ref = box.dataset.prefRef || "";
      const form = box.querySelector(`.pref-form[data-form="${action}"]`);
      if (!form) return null;
      if (action === "revoke") {
        const reason = field(form, "reason").trim();
        if (!reason) return {error: "撤销须写明理由"};
        const item = box.closest("article.pref");
        const words = item ? (item.querySelector(".pref-text") || {}).textContent || "" : "";
        return {
          url: `/api/preferences/${encodeURIComponent(ref)}/revoke`,
          body: {reason},
          question: `撤销长期偏好 ${ref}（${box.dataset.prefScope}）？\n\n原文：${words}\n\n理由：${reason}`,
        };
      }
      const scope = scopeOf(form), topic = field(form, "topic").trim(), text = field(form, "text").trim();
      if (!scope || !topic || !text) return {error: "范围、主题与原文都要填写"};
      const body = {scope, topic, text, supersedes: action === "replace" ? [ref] : []};
      let head = `记录长期偏好（${scope}）`;
      if (action === "replace") {
        head = scope === box.dataset.prefScope
          ? `替代 ${ref}：新偏好（${scope}）取代它，${ref} 标为已替代`
          : `在 ${scope} 范围内覆盖 ${ref}（${box.dataset.prefScope}）：只在该范围内优先，${ref} 在其他范围仍有效`;
      }
      return {url: "/api/preferences/record", body, question: `${head}？\n\n主题：${topic}\n\n原文：${text}`};
    }
    async function submit(box, action) {
      const ask = request(box, action);
      if (!ask) return;
      if (ask.error) { show(box, false, ask.error); return; }
      if (!window.confirm(ask.question)) return;
      // A retry of the same content (say, after a lost response) keeps its command_id, so the
      // ledger returns the first result instead of recording it twice (PR #53 review).
      const key = ask.url + "\n" + JSON.stringify(ask.body);
      if (!sent.has(box) || sent.get(box).key !== key) sent.set(box, {key, id: commandId()});
      ask.body.command_id = sent.get(box).id;
      const buttons = box.querySelectorAll("button");
      for (const b of buttons) b.disabled = true;
      show(box, null, "正在提交…");
      try {
        const response = await fetch(ask.url, {
          method: "POST",
          headers: {"Content-Type": "application/json", "X-TSW-Token": token},
          body: JSON.stringify(ask.body),
          credentials: "same-origin",
          referrerPolicy: "same-origin",
        });
        const body = await response.json().catch(() => ({message: `HTTP ${response.status}`}));
        if (response.ok && body.ok) {
          const done = action === "revoke" ? `已撤销 ${body.ref}` : `已记录 ${body.ref}`;
          show(box, true, `${done}（账本序号 ${body.sequence}），正在刷新…`);
          window.setTimeout(() => window.location.reload(), 1200);
          return;
        }
        show(box, false, body.message || `HTTP ${response.status}`);
      } catch (error) {
        show(box, false, `请求失败：${error}`);
      }
      for (const b of buttons) b.disabled = false;
    }
    document.addEventListener("click", event => {
      const target = event.target instanceof Element ? event.target : null;
      const button = target ? target.closest("button[data-pref-open], button[data-pref-send], button[data-pref-close]") : null;
      const box = button ? button.closest(".pref-acts") : null;
      if (!box || button.disabled) return;
      if (button.dataset.prefOpen) open(box, button.dataset.prefOpen);
      else if (button.dataset.prefSend) submit(box, button.dataset.prefSend);
      else close(box);
    });
    // "Other" shows the field for a scope of the user's own.
    const sync = select => {
      const form = select.closest(".pref-form");
      const other = form ? form.querySelector('[name="scope_other"]') : null;
      if (other) other.closest("label").hidden = select.value !== OTHER;
    };
    for (const select of document.querySelectorAll('.pref-form select[name="scope"]')) sync(select);
    document.addEventListener("change", event => {
      const target = event.target instanceof Element ? event.target : null;
      if (target && target.matches('.pref-form select[name="scope"]')) sync(target);
    });
  }

  /* Markdown files the app serves (briefs, reports) open in a dialog on the page, rendered by the
     app (?view=html, tsw.host.markdown), instead of as plain text (DN022 §10, T278). */
  function documents() {
    let dialog = null, title = null, raw = null, body = null;
    // The latest request: a response to an older one (closed, or replaced by another document)
    // never lands in the dialog. ``shown`` is the document on display, without its fragment.
    let latest = 0, shown = "";
    // A link to a .md file of this app (its fragment kept): same origin; a modified or middle
    // click keeps the browser's way.
    function documentUrl(link) {
      if (!link || link.target === "_blank" || link.hasAttribute("download")) return null;
      let url;
      try { url = new URL(link.getAttribute("href") || "", link.baseURI); } catch (_) { return null; }
      if (url.origin !== location.origin || !/\.md$/i.test(url.pathname)) return null;
      url.search = "";
      return url;
    }
    // The heading a fragment names: the renderer's ids (md-<slug>) or a bare GitHub slug.
    function reveal(hash) {
      if (!hash || hash === "#") return;
      let name;
      try { name = decodeURIComponent(hash.slice(1)); } catch (_) { return; }
      for (const id of [name, "md-" + name.trim().toLowerCase().replace(/ /g, "-")]) {
        const target = body.querySelector(`[id="${CSS.escape(id)}"]`);
        if (target) { target.scrollIntoView({block: "start"}); return; }
      }
    }
    // Closing, by the button, the backdrop or Esc (the close event), lets the page refresh again.
    function released() {
      latest += 1;
      shown = "";
      delete document.documentElement.dataset.docOpen;
      hold();
    }
    function shut() {
      dialog.close();
      released();
    }
    function build() {
      dialog = document.createElement("dialog");
      dialog.className = "doc";
      dialog.setAttribute("aria-labelledby", "doc-title");
      const bar = document.createElement("div");
      bar.className = "doc-bar";
      title = document.createElement("h2");
      title.id = "doc-title";
      raw = document.createElement("a");
      raw.className = "ghost doc-raw";
      raw.target = "_blank";
      raw.rel = "noopener";
      raw.textContent = "打开原文";
      const close = document.createElement("button");
      close.type = "button";
      close.className = "ghost doc-close";
      close.textContent = "关闭";
      close.setAttribute("aria-label", "关闭");
      close.addEventListener("click", shut);
      bar.append(title, raw, close);
      body = document.createElement("div");
      body.className = "doc-body";
      body.tabIndex = 0;
      dialog.append(bar, body);
      // A click on the backdrop lands on the dialog itself, outside its box.
      dialog.addEventListener("click", event => {
        if (event.target !== dialog) return;
        const box = dialog.getBoundingClientRect();
        const inside = event.clientX >= box.left && event.clientX <= box.right
          && event.clientY >= box.top && event.clientY <= box.bottom;
        if (!inside) shut();
      });
      dialog.addEventListener("close", released);
      body.addEventListener("click", event => {
        const link = event.target instanceof Element ? event.target.closest("a[href]") : null;
        if (!link || event.defaultPrevented || event.button !== 0
          || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        // A link within the document scrolls the dialog; the page's own fragment (the board's
        // filters) is left alone.
        const href = link.getAttribute("href");
        if (href.startsWith("#")) { event.preventDefault(); reveal(href); return; }
        const url = documentUrl(link);
        if (url) { event.preventDefault(); open(url); }
      });
      document.body.append(dialog);
    }
    function relink(base) {
      // The fragment's relative links are relative to the file, not to this page.
      for (const a of body.querySelectorAll("a[href]")) {
        const href = a.getAttribute("href");
        if (href.startsWith("#")) continue;  // within the document: handled on click
        let url;
        try { url = new URL(href, base); } catch (_) { a.removeAttribute("href"); continue; }
        a.href = url.href;
        if (!(url.origin === location.origin && /\.md$/i.test(url.pathname))) {
          a.target = "_blank";
          a.rel = "noopener noreferrer";
        }
      }
    }
    function message(text) {
      const p = document.createElement("p");
      p.className = "none";
      p.textContent = text;
      body.replaceChildren(p);
    }
    async function open(url) {
      if (!dialog) build();
      const address = new URL(url.href);
      address.hash = "";
      if (dialog.open && shown === address.href) { reveal(url.hash); return; }
      const mine = ++latest;
      shown = "";
      const path = decodeURIComponent(url.pathname).split("/").slice(-4).join("/");
      title.textContent = path;
      title.title = decodeURIComponent(url.pathname);
      // the plain text: the address alone is the rendered page (DN022 §10 "Markdown 弹框" item 7)
      const original = new URL(address.href);
      original.searchParams.set("view", "raw");
      raw.href = original.href;
      message("正在载入…");
      if (!dialog.open) dialog.showModal();
      document.documentElement.dataset.docOpen = "";
      document.documentElement.dataset.holdRefresh = "";
      const ask = new URL(address.href);
      ask.searchParams.set("view", "html");
      try {
        const response = await fetch(ask.href, {credentials: "same-origin"});
        const html = await response.text();
        // Closed meanwhile (its close event may come later), or another document asked for.
        if (mine !== latest || !dialog.open) return;
        if (!response.ok) throw new Error(`HTTP ${response.status}：${html.slice(0, 200)}`);
        // The app escapes every piece of text; the page's CSP runs no script either way.
        const parsed = new DOMParser().parseFromString(html, "text/html");
        body.replaceChildren(...Array.from(parsed.body.childNodes));
        relink(address.href);
        shown = address.href;
        body.scrollTop = 0;
        reveal(url.hash);
      } catch (error) {
        if (mine === latest && dialog.open) message(`无法载入（${error.message || error}），可以打开原文查看。`);
      }
    }
    document.addEventListener("click", event => {
      if (event.defaultPrevented || event.button !== 0
        || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      const link = event.target instanceof Element ? event.target.closest("a[href]") : null;
      if (!link || (dialog && dialog.contains(link))) return;
      const url = documentUrl(link);
      if (!url) return;
      event.preventDefault();
      open(url);
    });
  }

  /* Narrow, the title makes room for 「＋ 新建」 (T375): when 「TaskSteward Dashboard」 would be cut
     off, it reads 「Dashboard」. Measured again on resize and once the fonts are in. */
  function fitTitle() {
    const h1 = document.querySelector("#hero h1");
    if (!h1) return;
    const full = h1.textContent;
    const fit = () => {
      h1.textContent = full;
      h1.removeAttribute("title");
      if (h1.scrollWidth > h1.clientWidth + 1) {
        h1.textContent = full.replace(/^TaskSteward\s+/, "");
        h1.title = full;
      }
    };
    fit();
    window.addEventListener("resize", fit);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(fit);
  }

  /* 「新建任务」 (DN026, DN038, T363, T375): 「＋ 新建任务」 beside the title opens it; the
     request goes to the orchestrator as the user's words, which takes it in like any other task. */
  function newTask(token) {
    const entry = document.getElementById("new-task");
    if (!entry) return;
    fitTitle();
    let dialog = null;
    let body = null;
    let state = null;
    const el = (tag, cls, text) => {
      const node = document.createElement(tag);
      if (cls) node.className = cls;
      if (text !== undefined) node.textContent = text;
      return node;
    };
    function shut() {
      // Not while a request is in flight: its answer belongs to this opening (PR #95).
      if (state && state.sending) return;
      if (dialog && dialog.open) dialog.close();
    }
    function build() {
      dialog = el("dialog", "doc ns");
      dialog.id = "new-task-dialog";
      dialog.setAttribute("aria-labelledby", "ns-title");
      const bar = el("div", "doc-bar");
      const title = el("h2", "", "新建任务");
      title.id = "ns-title";
      const close = el("button", "ghost doc-close", "关闭");
      close.type = "button";
      close.addEventListener("click", shut);
      bar.append(title, close);
      body = el("div", "doc-body ns-body");
      dialog.append(bar, body);
      dialog.addEventListener("close", () => {
        delete document.documentElement.dataset.docOpen;
        hold();
      });
      // Esc while sending would close it under the request (PR #95).
      dialog.addEventListener("cancel", event => {
        if (state && state.sending) event.preventDefault();
      });
      dialog.addEventListener("click", event => {
        if (event.target !== dialog) return;
        const box = dialog.getBoundingClientRect();
        const inside = event.clientX >= box.left && event.clientX <= box.right
          && event.clientY >= box.top && event.clientY <= box.bottom;
        if (!inside && !(state && state.sending)) shut();
      });
      document.body.append(dialog);
    }
    function count(info) {
      if (info.needed === false) {
        entry.title = "新建任务：交给主会话受理并派发";
        return 0;
      }
      const n = (info.available || []).length;
      const badge = entry.querySelector(".nt-n");
      if (badge) {
        badge.textContent = String(n);
        badge.classList.toggle("zero", n === 0);
        badge.title = n ? "可用的备用会话" : "没有可用的备用会话：任务会留在“待启动”";
      }
      // As the page writes it (status.py new_task_button).
      entry.title = n
        ? `新建任务：交给主会话受理；可用的备用会话 ${n} 个`
        : "新建任务：交给主会话受理；现在没有可用的备用会话，任务会留在“待启动”";
      return n;
    }
    function pool(info) {
      const box = el("div", "ns-pool");
      const free = info.available || [];
      box.append(el("b", "", `备用会话：可用 ${free.length} / 目标 ${info.target}`));
      if (free.length) {
        const list = el("ul");
        for (const s of free) list.append(el("li", "", `${s.spare_id} · 建于 ${s.created_at || "—"}`));
        box.append(list);
      } else if (info.enabled === false) {
        box.append(el("p", "note warn", "备用会话池已关闭（scheduling.spare.enabled）：任务会留在“待启动”。"));
      } else {
        box.append(el("p", "note warn", `没有可用的备用会话：任务会留在“待启动”。${info.hint || ""}`));
      }
      return box;
    }
    function write(info, words) {
      const area = el("textarea");
      area.id = "ns-text";
      area.rows = 4;
      area.maxLength = 4000;
      area.placeholder = "要做什么…（Ctrl+Enter 发送）";
      area.value = words || "";
      const needsSpares = info.needed !== false;
      const hint = el("p", "note", needsSpares
        ? "这句话作为你的话发给主会话：它照常登记任务、有疑问时在主会话中问你、规划并派发。这一轮不是你在 app 中输入的，需要新会话时用备用会话。"
        : "这句话作为你的话发给主会话：它照常登记任务、有疑问时在主会话中问你、规划并派发。");
      const go = el("button", "", "发送");
      go.type = "button";
      const cancel = el("button", "ghost", "取消");
      cancel.type = "button";
      cancel.addEventListener("click", shut);
      const next = () => {
        if (!area.value.trim()) { area.focus(); return; }
        confirm(info, area.value);
      };
      go.addEventListener("click", next);
      area.addEventListener("keydown", event => {
        if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); next(); }
      });
      const row = el("div", "ns-actions");
      row.append(cancel, go);
      const nodes = [el("label", "", "要做什么"), area, hint];
      if (needsSpares) nodes.push(pool(info));
      nodes.push(row);
      body.replaceChildren(...nodes);
      area.focus();
    }
    function confirm(info, words) {
      const back = el("button", "ghost", "返回修改");
      back.type = "button";
      back.addEventListener("click", () => write(info, words));
      const send = el("button", "", "确认发送");
      send.type = "button";
      send.addEventListener("click", () => post(info, words));
      const row = el("div", "ns-actions");
      row.append(back, send);
      body.replaceChildren(el("p", "", "把这句话发给主会话，新建一个任务？"), el("div", "ns-quote", words), row);
      send.focus();
    }
    function link(result) {
      const a = el("a", "session", "打开主会话");
      if (result.href) a.href = result.href;
      a.dataset.workdeckSession = result.session_id;
      a.dataset.tswSession = result.session_id;
      return a;
    }
    function commandId() {
      if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
      return `nt-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    }
    async function post(info, words) {
      const mine = state;
      if (!mine.command) mine.command = commandId();
      mine.sending = true;
      body.replaceChildren(el("p", "", "正在发送…"));
      let result;
      try {
        const response = await fetch("/api/tasks/new", {
          method: "POST",
          credentials: "same-origin",
          referrerPolicy: "same-origin",
          headers: {"Content-Type": "application/json", "X-TSW-Token": token},
          body: JSON.stringify({text: words, command_id: mine.command}),
        });
        result = await response.json();
      } catch (error) {
        result = {ok: false, state: "unknown", message: String((error && error.message) || error)};
      }
      mine.sending = false;
      if (state !== mine) return;  // the dialog was opened again since: not this answer's
      const close = el("button", "", "关闭");
      close.type = "button";
      close.addEventListener("click", shut);
      const row = el("div", "ns-actions");
      row.append(close);
      if (result.ok) {
        const again = result.duplicate ? "（之前已发出）" : "";
        const where = el("p", "");
        where.append(link(result), document.createTextNode("：主会话在那里受理，有疑问时在那里问你（经 workdeck 时在门户中打开）。任务登记后出现在看板上。"));
        const parts = [el("p", "ok", `✓ 已发给主会话${again}`), where];
        if (result.pool) {
          count(result.pool);
          if (result.pool.needed !== false) parts.push(pool(result.pool));
        }
        body.replaceChildren(...parts, row);
        return;
      }
      if (result.state === "unknown") {
        const where = el("p", "");
        if (result.session_id) where.append(link(result), document.createTextNode(" 看看是否已收到；不会自动重试。"));
        body.replaceChildren(el("p", "note warn", `结果未知：${result.message || ""}`), where, row);
        return;
      }
      mine.command = null;
      const back = el("button", "ghost", "返回修改");
      back.type = "button";
      back.addEventListener("click", () => write(info, words));
      const cp = el("button", "ghost ns-copy", "复制原话");
      cp.type = "button";
      cp.addEventListener("click", () => copyWords(words, cp));
      row.prepend(back, cp);
      const parts = [
        el("p", "note warn", result.code === "unsupported"
          ? `当前宿主不支持直接投递：${result.message || ""}`
          : `没有发出：${result.message || "出错了"}`),
      ];
      if (result.code === "unsupported" && result.session_id) {
        const where = el("p", "");
        where.append("请复制下面的原话，在", link(result), "中直接发送：");
        parts.push(where);
      }
      parts.push(el("div", "ns-quote", words), row);
      body.replaceChildren(...parts);
    }
    async function load() {
      try {
        const response = await fetch("/api/spares", {credentials: "same-origin", referrerPolicy: "same-origin"});
        const info = await response.json();
        if (!response.ok) throw new Error(info.message || `HTTP ${response.status}`);
        return info;
      } catch (error) {
        return {available: [], target: 0, hint: `无法读取备用会话池（${error.message || error}）`};
      }
    }
    entry.addEventListener("click", async () => {
      if (!dialog) build();
      if (state && state.sending) { if (!dialog.open) dialog.showModal(); return; }
      const mine = {command: null, sending: false};
      state = mine;
      body.replaceChildren(el("p", "", "正在读取备用会话池…"));
      if (!dialog.open) dialog.showModal();
      document.documentElement.dataset.docOpen = "";
      document.documentElement.dataset.holdRefresh = "";
      const info = await load();
      if (state !== mine) return;
      count(info);
      write(info, "");
    });
  }

  /* The 验收对话框 (DN024, T376): 「验收」 lists the task's open follow-ups; the user may pick
     转任务, 驳回 or 暂不处理 for each (or none) and add a comment. The app records the acceptance,
     then sends the picks to the orchestrator as the user's words. Without open follow-ups it is
     the plain confirmation, in the same dialog. */
  function acceptDialog(token) {
    const DECISIONS = [["convert", "转任务"], ["dismiss", "驳回"], ["defer", "暂不处理"]];
    const SEVERITY = {high: "高", medium: "中", low: "低"};
    const MAX_COMMENT = 300;
    let dialog = null;
    let s = null;  // {task, revision, title, items, picks: Map, command, sending, result, reload}
    const el = (tag, cls, text) => {
      const node = document.createElement(tag);
      if (cls) node.className = cls;
      if (text !== undefined) node.textContent = text;
      return node;
    };
    const btn = (label, cls, onClick) => {
      const b = el("button", cls, label);
      b.type = "button";
      if (onClick) b.addEventListener("click", onClick);
      return b;
    };
    function commandId() {
      const random = window.crypto && window.crypto.randomUUID
        ? window.crypto.randomUUID()
        : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
      return `acc-${random}`.slice(0, 64);
    }
    function shut() {
      if (s && s.sending) return;
      if (dialog && dialog.open) dialog.close();
    }
    function build() {
      dialog = el("dialog", "doc acc");
      dialog.id = "accept-dialog";
      dialog.setAttribute("aria-labelledby", "acc-title");
      dialog.addEventListener("close", () => {
        // The event comes after close(): opened again since, it belongs to the old opening.
        if (dialog.open) return;
        delete document.documentElement.dataset.docOpen;
        const reload = s && s.reload;
        s = null;
        hold();
        if (reload) window.location.reload();
      });
      dialog.addEventListener("cancel", event => { if (s && s.sending) event.preventDefault(); });
      dialog.addEventListener("click", event => {
        if (event.target !== dialog) return;
        const box = dialog.getBoundingClientRect();
        const inside = event.clientX >= box.left && event.clientX <= box.right
          && event.clientY >= box.top && event.clientY <= box.bottom;
        if (!inside) shut();
      });
      dialog.addEventListener("keydown", event => {
        if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
          const go = dialog.querySelector(".acc-go");
          if (go && !go.disabled) { event.preventDefault(); go.click(); }
        }
      });
      document.body.append(dialog);
    }
    function frame(title) {
      const bar = el("div", "doc-bar");
      const h = el("h2", "", title);
      h.id = "acc-title";
      const x = btn("✕", "ghost doc-close acc-x", shut);
      x.setAttribute("aria-label", "关闭");
      bar.append(h, x);
      const banner = el("div", "acc-banner");
      banner.hidden = true;
      banner.setAttribute("role", "alert");
      const list = el("div", "acc-list");
      const foot = el("div", "acc-foot");
      dialog.replaceChildren(bar, banner, list, foot);
      return {banner, list, foot};
    }
    function banner(text, strong) {
      const node = dialog.querySelector(".acc-banner");
      node.replaceChildren();
      if (strong) node.append(el("b", "", strong));
      node.append(document.createTextNode(text || ""));
      node.hidden = false;
      return node;
    }
    function picked() {
      const out = [];
      for (const item of s.items) {
        if (item.locked) continue;
        const p = s.picks.get(item.follow_up_id) || {};
        const comment = (p.comment || "").trim();
        if (p.decision || comment) {
          out.push({follow_up_id: item.follow_up_id, decision: p.decision || null, comment});
        }
      }
      return out;
    }
    function counts() {
      const n = {convert: 0, dismiss: 0, defer: 0, none: 0, locked: 0};
      for (const item of s.items) {
        if (item.locked) { n.locked += 1; continue; }
        const p = s.picks.get(item.follow_up_id);
        if (p && p.decision) n[p.decision] += 1; else n.none += 1;
      }
      return n;
    }
    function refresh() {
      const n = counts();
      const parts = [];
      for (const [key, label] of DECISIONS) if (n[key]) parts.push(`${label} ${n[key]}`);
      parts.push(`未选 ${n.none}`);
      if (n.locked) parts.push(`已在别处处理 ${n.locked}`);
      const sum = dialog.querySelector(".acc-sum");
      if (sum) sum.textContent = parts.join(" · ");
      const head = dialog.querySelector(".acc-head .n");
      const open = s.items.filter(i => !i.locked).length;
      if (head) head.textContent = `follow-up ${open} 条 · 已选 ${open - n.none}`;
      const go = dialog.querySelector(".acc-go");
      if (go && !s.result) go.textContent = picked().length ? "验收并发给主会话" : "验收";
    }
    function changed() {
      s.command = null;  // changed choices are a new submission
      refresh();
    }
    function detail(item) {
      const box = el("div", "acc-fu-detail", item.detail || "");
      const more = btn("展开", "acc-fu-more");
      more.hidden = true;
      more.setAttribute("aria-expanded", "false");
      more.addEventListener("click", () => {
        const folded = box.classList.toggle("fold");
        more.textContent = folded ? "展开" : "收起";
        more.setAttribute("aria-expanded", String(!folded));
      });
      return [box, more];
    }
    function fold(node) {
      // Folded only where three lines do not hold it all.
      for (const box of node.querySelectorAll(".acc-fu-detail")) {
        box.classList.add("fold");
        const more = box.nextElementSibling;
        if (box.scrollHeight > box.clientHeight + 1) more.hidden = false;
        else box.classList.remove("fold");
      }
    }
    function locked(h) {
      if (h.status === "converted") return `已在别处转为任务 ${h.converted_to || ""}`.trim();
      if (h.status === "dismissed") return "已在别处驳回";
      return "已不在待处理的 follow-up 中";
    }
    function card(item) {
      const node = el("div", "acc-fu");
      node.dataset.id = item.follow_up_id;
      const top = el("div", "acc-fu-top");
      top.append(el("span", "acc-fu-id", item.follow_up_id));
      if (item.kind_label) top.append(el("span", "acc-fu-k", item.kind_label));
      if (item.severity) top.append(el("span", `acc-fu-k sev-${item.severity}`, SEVERITY[item.severity] || item.severity));
      if (item.recheck_after) top.append(el("span", "acc-fu-k later", `暂不处理至 ${item.recheck_after}`));
      if (item.fresh) { node.classList.add("fresh"); top.append(el("span", "acc-fu-k new", "新")); }
      top.append(el("span", "acc-fu-title", item.title || ""));
      node.append(top);
      if (item.locked) {
        node.classList.add("locked");
        node.append(el("div", "acc-fu-state", item.locked));
        return node;
      }
      node.append(...detail(item));
      const when = (item.recorded_at || "").replace("T", " ").slice(0, 16);
      const by = [item.recorded_by, when].filter(Boolean).join(" · ");
      if (by) node.append(el("div", "acc-fu-by", `记录：${by}`));
      const p = s.picks.get(item.follow_up_id) || {decision: null, comment: ""};
      s.picks.set(item.follow_up_id, p);
      const seg = el("div", "acc-seg");
      seg.setAttribute("role", "group");
      seg.setAttribute("aria-label", `${item.follow_up_id} 的决定（再点一次取消）`);
      for (const [key, label] of DECISIONS) {
        const b = btn(label, `acc-${key}`);
        b.dataset.decision = key;
        b.setAttribute("aria-pressed", String(p.decision === key));
        b.addEventListener("click", () => {
          p.decision = p.decision === key ? null : key;
          for (const other of seg.querySelectorAll("button")) {
            other.setAttribute("aria-pressed", String(other.dataset.decision === p.decision));
          }
          changed();
        });
        seg.append(b);
      }
      const note = el("label", "acc-fu-note");
      const input = el("input");
      input.type = "text";
      input.maxLength = MAX_COMMENT;
      input.placeholder = "备注（可选），例如：和另一条合并成一个任务";
      input.value = p.comment || "";
      input.addEventListener("input", () => { p.comment = input.value; changed(); });
      // The soft keyboard takes half the screen: keep the item being written in view.
      input.addEventListener("focus", () => {
        window.setTimeout(() => node.scrollIntoView({block: "nearest"}), 300);
      });
      note.append(el("span", "", "备注"), input);
      node.append(seg, note);
      return node;
    }
    function editing() {
      const {list, foot} = frame(`验收 ${s.task} · revision ${s.revision}`);
      const head = el("div", "acc-head");
      head.append(el("span", "t", s.title || ""), el("span", "n", ""),
        el("span", "h", "选择与备注会作为你的一句话发给主会话处理（转任务即派发）；都不选就是不决定，再点一次取消选择。"));
      dialog.insertBefore(head, dialog.querySelector(".acc-banner"));
      for (const item of s.items) list.append(card(item));
      const row = el("span", "acc-btns");
      row.append(btn("取消", "act act-cancel", shut), btn("验收", "act act-accept acc-go", () => submit(false)));
      foot.append(el("span", "acc-sum"), row);
      refresh();
      fold(list);
    }
    function plain() {
      const {list, foot} = frame(`验收 ${s.task} · revision ${s.revision}`);
      const ask = el("div", "acc-ask", `验收 ${s.task}（revision ${s.revision}）？`);
      if (s.title) ask.append(el("div", "meta", s.title));
      list.append(ask);
      const row = el("span", "acc-btns");
      row.append(btn("取消", "act act-cancel", shut), btn("验收", "act act-accept acc-go", () => submit(false)));
      foot.append(el("span", "acc-sum", "这个任务没有待处理的 follow-up"), row);
      row.querySelector(".acc-go").focus();
    }
    function spoken(text) {
      const d = el("details", "acc-words-box");
      d.append(el("summary", "", "发出的原话"), el("div", "acc-words", text));
      return d;
    }
    function link(message) {
      const a = el("a", "session", "主会话");
      if (message.href) a.href = message.href;
      if (message.session_id) {
        a.dataset.workdeckSession = message.session_id;
        a.dataset.tswSession = message.session_id;
      }
      return a;
    }
    function result(body) {
      s.result = body;
      s.restart = null;
      s.reload = true;
      const {list, foot} = frame(`已验收 ${s.task}`);
      const ul = el("ul", "acc-res");
      const accept = body.accept || {};
      const first = el("li");
      first.append(el("span", "ok", "✓"), el("span", "", accept.accepted_before
        ? `${s.task} 之前已验收`
        : `已验收 ${s.task}（账本序号 ${accept.sequence}）${body.duplicate ? "，之前已提交" : ""}`));
      ul.append(first);
      const m = body.message || {state: "none"};
      const row = el("span", "acc-btns");
      if (m.state === "sent") {
        const c = body.counts || {};
        const what = DECISIONS.filter(([k]) => c[k]).map(([k, label]) => `${label} ${c[k]}`).join("、");
        const li = el("li", "acc-sent");
        const text = el("span");
        text.append("已发给", link(m), `：${what || "备注"}。主会话会按你的话处理${c.convert ? "并派发" : ""}。`, spoken(body.words || ""));
        li.append(el("span", "ok", "✓"), text);
        ul.append(li);
      } else if (m.state === "not_sent" || m.state === "unknown") {
        const li = el("li", "acc-unsent");
        const text = el("span");
        const unsupported = m.state === "not_sent" && m.code === "unsupported";
        const why = m.state === "unknown"
          ? `结果未知：${m.reason || "消息可能已经到达主会话"}`
          : `follow-up 的选择没有发给主会话：${m.reason || ""}`;
        const hint = el("span", "why");
        if (unsupported) {
          hint.append("follow-up 仍为 open，看板与主会话照旧列出。请复制下面的原话，在");
          hint.append(m.session_id ? link(m) : "主会话");
          hint.append("中直接粘贴发送：");
        } else {
          hint.textContent = "follow-up 仍为 open，看板与主会话照旧列出。可以再发送（主会话对同一次提交只处理一次）。要发的原话：";
        }
        text.append(why, el("br"), hint, el("div", "acc-words", body.words || ""));
        li.append(el("span", "warn", "⚠"), text);
        ul.append(li);
        if (unsupported) {
          const cp = btn("复制原话", "act acc-copy");
          cp.addEventListener("click", () => copyWords(body.words || "", cp));
          row.append(cp);
        } else {
          row.append(btn("重新发送", "act act-reject acc-resend", () => submit(true)));
        }
      }
      list.append(ul);
      const state = el("p", "acc-state");
      state.hidden = true;
      list.append(state);
      row.append(btn("完成", "act act-accept acc-go acc-done", shut));
      foot.append(el("span", "acc-sum", ""), row);
      row.querySelector(".acc-done").focus();
    }
    function changedList(body) {
      const before = new Set(s.items.map(i => i.follow_up_id));
      const items = (body.follow_ups || []).map(i => ({...i, fresh: !before.has(i.follow_up_id)}));
      for (const h of body.handled || []) {
        const old = s.items.find(i => i.follow_up_id === h.follow_up_id);
        items.push({...(old || {follow_up_id: h.follow_up_id, title: ""}), fresh: false, locked: locked(h)});
      }
      s.items = items;
      s.command = null;
      editing();
      banner("follow-up 在你打开页面之后有变化：已处理的换成了它现在的状态，新出现的标“新”。其余的选择与备注已保留，检查后再点一次。",
        "没有验收，也没有发出任何消息。");
    }
    function busy(on) {
      s.sending = on;
      for (const b of dialog.querySelectorAll(".acc-foot button, .acc-seg button, .acc-banner button, .acc-x")) b.disabled = on;
      for (const i of dialog.querySelectorAll(".acc-fu-note input")) i.disabled = on;
    }
    async function submit(resend) {
      if (s.sending) return;
      const mine = s;
      const body = {
        revision: s.revision,
        command_id: s.command || (s.command = commandId()),
        follow_ups_seen: s.items.filter(i => !i.locked).map(i => i.follow_up_id),
        follow_ups: picked(),
        resend,
      };
      busy(true);
      // After the acceptance went through, only the words are being sent again: the label that
      // changes is 「重新发送」's, not 「完成」's (review r1 F3).
      const again = s.result || s.restart;
      const label = dialog.querySelector(again ? ".acc-resend" : ".acc-go");
      const before = label ? label.textContent : "";
      if (label) label.textContent = resend ? "正在发送…" : "正在提交…";
      try {
        const response = await fetch(`/api/tasks/${encodeURIComponent(s.task)}/accept`, {
          method: "POST",
          headers: {"Content-Type": "application/json", "X-TSW-Token": token},
          body: JSON.stringify(body),
          credentials: "same-origin",
          referrerPolicy: "same-origin",
        });
        // A body that cannot be read (the connection dropped after the headers) is an unknown
        // result, not a failure: the server may have done it all (review r2 F4).
        const answer = await response.json();
        if (s !== mine) return;
        busy(false);
        if (response.ok && answer.ok) { result(answer); return; }
        if (answer.code === "follow_ups_changed") { changedList(answer); return; }
        if (again) {
          if (label) label.textContent = before;
          note(`再次发送没有成功：${answer.message || `HTTP ${response.status}`}`);
          return;
        }
        refresh();
        if (answer.words) { restart(answer); return; }
        const node = banner(` ${answer.message || `HTTP ${response.status}`}`, response.status >= 500 ? "出错了：" : "");
        if (response.status === 409) node.append(" ", btn("刷新", "ghost", () => window.location.reload()));
      } catch (error) {
        if (s !== mine) return;
        busy(false);
        if (again) {
          // The words may have reached the orchestrator this time: say so, and keep the button.
          if (label) label.textContent = before;
          note(`结果未知：再次发送没有得到回答（${error.message || error}），消息可能已经到达主会话。可以再点「${before}」：主会话对同一次提交只处理一次。`);
          return;
        }
        refresh();
        const go = dialog.querySelector(".acc-go");
        if (go) go.textContent = "重试";
        banner(` 请求没有得到回答（${error.message || error}），不知道是否已验收、消息是否发出。「重试」带同一个编号重发：已验收时不会重复记录，主会话也只处理一次。`,
          "结果未知：");
      }
    }
    // The state of a resend, in the result or restart view.
    function note(text) {
      const line = dialog.querySelector(".acc-state");
      if (line) { line.textContent = text; line.hidden = false; }
    }
    // A retry refused after the app restarted (review r1 F2): the task is accepted, perhaps by this
    // very submission. The words sit in the scrolling list, the button in the fixed footer.
    function restart(answer) {
      s.restart = answer.words;
      s.reload = true;
      const {list, foot} = frame(`验收 ${s.task}`);
      list.append(
        el("p", "acc-ask", `任务已经验收。${answer.message || ""}`),
        el("p", "why", "如果这是你之前的那次提交（Dashboard 在此期间重启过），可以把 follow-up 的选择发给主会话（主会话对同一次提交只处理一次）："),
        el("div", "acc-words", answer.words));
      const state = el("p", "acc-state");
      state.hidden = true;
      list.append(state);
      const row = el("span", "acc-btns");
      row.append(btn("关闭", "act act-cancel acc-done", shut), btn("发给主会话", "act act-reject acc-resend", () => submit(true)));
      foot.append(el("span", "acc-sum", ""), row);
    }
    async function open(box) {
      if (!dialog) build();
      if (s && s.sending) { if (!dialog.open) dialog.showModal(); return; }
      const task = box.dataset.task;
      const revision = Number(box.dataset.revision);
      s = {task, revision, title: "", items: [], picks: new Map(), command: null, sending: false, result: null, reload: false};
      const mine = s;
      frame(`验收 ${task} · revision ${revision}`).list.append(el("p", "acc-ask", "正在读取 follow-up…"));
      if (!dialog.open) dialog.showModal();
      document.documentElement.dataset.docOpen = "";
      hold();
      try {
        const response = await fetch(`/api/tasks/${encodeURIComponent(task)}/follow-ups`,
          {credentials: "same-origin", referrerPolicy: "same-origin"});
        const info = await response.json();
        if (s !== mine) return;
        if (!response.ok || !info.ok) throw new Error(info.message || `HTTP ${response.status}`);
        s.title = info.title;
        s.items = info.follow_ups || [];
        if (s.items.length) editing(); else plain();
      } catch (error) {
        if (s !== mine) return;
        frame(`验收 ${task} · revision ${revision}`);
        banner(` ${error.message || error}`, "无法读取 follow-up：");
        const row = el("span", "acc-btns");
        row.append(btn("关闭", "act act-cancel", shut));
        dialog.querySelector(".acc-foot").append(row);
      }
    }
    return {open};
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
