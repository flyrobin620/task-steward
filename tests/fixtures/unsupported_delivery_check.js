/* Verifies status_app.js behaviour when the host reports unsupported delivery (code: "unsupported")
   and when the host needs no spare pool (needed: false, e.g. Copilot):
   - accept dialog hides 重新发送 and offers 复制原话;
   - answer panel hides 刷新 and offers 复制原话;
   - new-task dialog hides the spare-pool block and offers 复制原话 on unsupported. */
(() => {
  "use strict";
  const checks = [];
  const check = (name, ok, detail) => checks.push({name, ok: !!ok, detail: detail === undefined ? "" : String(detail)});
  const click = el => el.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true, view: window}));
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  async function until(test, ms) {
    for (let waited = 0; waited < ms; waited += 50) {
      if (test()) return true;
      await pause(50);
    }
    return test();
  }

  const replies = JSON.parse(document.getElementById("check-replies").textContent);
  window.fetch = async (url, init) => {
    const path = String(url);
    if (path === "/api/spares") {
      return new Response(JSON.stringify(replies.spares), {status: 200, headers: {"Content-Type": "application/json"}});
    }
    if (path === "/api/tasks/new") {
      return new Response(JSON.stringify(replies.new_task), {status: 409, headers: {"Content-Type": "application/json"}});
    }
    if (path.endsWith("/follow-ups")) {
      return new Response(JSON.stringify(replies.follow_ups), {status: 200, headers: {"Content-Type": "application/json"}});
    }
    if (path.endsWith("/accept")) {
      return new Response(JSON.stringify(replies.accept), {status: 200, headers: {"Content-Type": "application/json"}});
    }
    if (path.endsWith("/answer") && init && init.method === "POST") {
      return new Response(JSON.stringify(replies.answer), {status: 409, headers: {"Content-Type": "application/json"}});
    }
    return new Response(JSON.stringify({ok: false}), {status: 404, headers: {"Content-Type": "application/json"}});
  };

  async function run() {
    if (document.readyState === "loading") {
      await new Promise(resolve => document.addEventListener("DOMContentLoaded", resolve));
    }
    await pause(50);

    // 1. Header new-task button omits spare badge on Copilot; dialog omits spare pool and shows copy on unsupported.
    const entry = document.getElementById("new-task");
    check("new-task: no spare count badge when spares not needed", entry && !entry.querySelector(".nt-n"));
    click(entry);
    const nsDlg = await until(() => document.getElementById("new-task-dialog") && document.getElementById("new-task-dialog").open && document.querySelector("#new-task-dialog textarea"), 3000)
      && document.getElementById("new-task-dialog");
    check("new-task: spare pool hidden when needed is false", nsDlg && !nsDlg.querySelector(".ns-pool"));
    if (nsDlg) {
      nsDlg.querySelector("textarea").value = "测试新建任务原话";
      click([...nsDlg.querySelectorAll("button")].find(b => b.textContent === "发送"));
      click([...nsDlg.querySelectorAll("button")].find(b => b.textContent === "确认发送"));
      const shown = await until(() => nsDlg.querySelector(".ns-copy"), 3000);
      check("new-task: unsupported shows 复制原话 and Copilot wording", shown && nsDlg.textContent.includes("GitHub Copilot app") && !nsDlg.textContent.includes("Claude app"), nsDlg.textContent.slice(0, 160));
      check("new-task: unsupported links main session", !!nsDlg.querySelector("a.session"));
      click([...nsDlg.querySelectorAll(".ns-actions button")].find(b => b.textContent === "关闭"));
      await until(() => !nsDlg.open, 1000);
    }

    // 2. Answer panel on unsupported hides 刷新 and offers 复制原话.
    const qa = document.querySelector(".card.qa-card .qa");
    check("answer: waiting card has qa panel", !!qa);
    if (qa) {
      click(qa.querySelector(".qa-opt"));
      const step = qa.querySelector(".qa-step");
      click([...step.querySelectorAll("button")].find(b => b.textContent === "确认发送"));
      const shown = await until(() => step.querySelector('button[data-qa="copy"]'), 3000);
      check("answer: unsupported offers 复制原话", shown);
      check("answer: unsupported hides 刷新", !step.querySelector('button[data-qa="reload"]'));
      check("answer: unsupported names Copilot app", step.textContent.includes("GitHub Copilot app") && !step.textContent.includes("Claude app"), step.textContent.slice(0, 160));
    }

    // 3. Accept dialog on unsupported hides 重新发送 and offers 复制原话.
    const acceptBtn = document.querySelector('.acts[data-task="T001"] button[data-act="accept"]');
    click(acceptBtn);
    const accDlg = await until(() => document.getElementById("accept-dialog") && document.getElementById("accept-dialog").open && document.querySelector("#accept-dialog .acc-fu"), 3000)
      && document.getElementById("accept-dialog");
    check("accept: dialog lists follow-up", !!accDlg);
    if (accDlg) {
      click(accDlg.querySelector(".acc-seg button"));
      click(accDlg.querySelector(".acc-go"));
      const shown = await until(() => accDlg.querySelector(".acc-res"), 3000);
      check("accept: unsupported hides 重新发送", shown && !accDlg.querySelector(".acc-resend"));
      check("accept: unsupported offers 复制原话", shown && !!accDlg.querySelector(".acc-copy"));
      check("accept: unsupported names Copilot app and links main session",
        shown && accDlg.textContent.includes("GitHub Copilot app") && !accDlg.textContent.includes("Claude app") && !!accDlg.querySelector(".acc-unsent a.session"),
        accDlg.textContent.slice(0, 200));
    }
  }

  run().catch(error => check("no exception", false, error && error.stack)).finally(() => {
    const out = document.createElement("pre");
    out.id = "check-result";
    out.textContent = JSON.stringify({checks});
    document.body.appendChild(out);
  });
})();
