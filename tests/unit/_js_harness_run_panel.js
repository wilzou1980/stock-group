/* 行为夹具：在无浏览器环境里加载 stockgroup/ui/static/run-panel.js，
 * 用最小 DOM/fetch 桩驱动脚本的公开事件，把结果以 JSON 打到 stdout。
 * 只供 tests/unit/test_ui_run_panel_js.py 使用，不写入任何真实 data/ 文件。
 */
"use strict";

const fs = require("fs");
const vm = require("vm");

const src = fs.readFileSync(process.env.RUN_PANEL_JS, "utf8");
const scenario = process.argv[2] || "A";

// ---------- 最小 DOM 桩 ----------
const nodes = new Map();
let focusedId = null;
let dialogClosedCount = 0;
const timers = [];

function makeNode(id) {
  const node = {
    id: id || "",
    hidden: false,
    textContent: "",
    className: "",
    disabled: false,
    open: false,
    style: {},
    attrs: {},
    children: [],
    listeners: {},
    setAttribute(name, value) { this.attrs[name] = String(value); },
    getAttribute(name) { return this.attrs[name]; },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
    dispatch(type, ev) {
      (this.listeners[type] || []).forEach((fn) => fn(ev || {}));
    },
    appendChild(child) { this.children.push(child); return child; },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      return child;
    },
    get firstChild() { return this.children[0] || null; },
    focus() { focusedId = this.id; },
    showModal() { this.open = true; },
    close() { this.open = false; dialogClosedCount += 1; }
  };
  return node;
}

function byId(id) {
  if (!nodes.has(id)) {
    nodes.set(id, makeNode(id));
  }
  return nodes.get(id);
}

const documentStub = {
  readyState: "complete",
  hidden: false,
  listeners: {},
  getElementById: byId,
  createElement: () => makeNode(""),
  createTextNode: (text) => ({ textContent: String(text), nodeType: 3 }),
  querySelectorAll: () => [],
  addEventListener(type, fn) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
  }
};

// ---------- 路由桩 ----------
const routes = {};
const deferreds = [];
let abortCount = 0;
let runPostCount = 0;

function makeResponse(body, status) {
  return {
    ok: status >= 200 && status < 300,
    status: status || 200,
    json: () => Promise.resolve(body)
  };
}

function stubFetch(url, opts) {
  const method = (opts && opts.method) || "GET";
  const key = method + " " + url;
  if (key === "POST /api/run/abort") {
    abortCount += 1;
  }
  if (key === "POST /api/run") {
    runPostCount += 1;
  }
  const handler = routes[key];
  if (!handler) {
    return Promise.reject(new Error("未配置路由 " + key));
  }
  if (handler.deferred) {
    return new Promise((resolve) => {
      deferreds.push((value) => resolve(makeResponse(value, 200)));
    });
  }
  return Promise.resolve(makeResponse(handler.body, handler.status || 200));
}

// ---------- window 桩 ----------
let reloadCount = 0;
const windowStub = {
  setTimeout(fn, ms) { timers.push({ fn, ms }); return timers.length; },
  clearTimeout() {},
  setInterval() { return 1; },
  clearInterval() {},
  location: { reload() { reloadCount += 1; } }
};

// 场景 B/C 需要在脚本启动那次 fetchStatus 之前就备好路由，
// 因此先按场景预置初始 /api/run-status 响应（B1/B2/B3/C）。
if (scenario === "B1" || scenario === "C" || scenario === "E") {
  routes["GET /api/run-status"] = {
    body: {
      overall_status: "RUNNING",
      as_of: "2026-12-21",
      progress: {
        stages: [
          { name: "采集行情", status: "RUNNING", elapsed_sec: 12, progress: { done: 3, total: 10 } }
        ]
      }
    }
  };
} else if (scenario === "B4") {
  routes["GET /api/run-status"] = {
    body: {
      overall_status: "RUNNING",
      as_of: "2026-12-21",
      progress: {
        stages: [
          { name: "采集行情", status: "OK" },
          { name: "派生层生产", status: "RUNNING", elapsed_sec: 4 }
        ]
      }
    }
  };
} else if (scenario === "B2") {
  routes["GET /api/run-status"] = {
    body: {
      overall_status: "RUNNING",
      as_of: "2026-12-21",
      progress: { stages: [{ name: "选股", status: "RUNNING", elapsed_sec: 3 }] }
    }
  };
} else if (scenario === "B3") {
  routes["GET /api/run-status"] = {
    body: { overall_status: "NOT_STARTED", as_of: "2026-12-21", progress: {} }
  };
} else if (scenario === "F" || scenario === "G") {
  // W184：点浮动按钮后先进入检查态；两种未更新/已更新分支共用的初始路由
  routes["GET /api/run-status"] = {
    body: { overall_status: "NOT_STARTED", as_of: "2026-12-21", progress: {} }
  };
} else if (scenario.indexOf("U") === 0) {
  // W-UpdateUI：检查判定相关场景，启动时的 fetchStatus 先回未运行
  routes["GET /api/run-status"] = {
    body: { overall_status: "NOT_STARTED", as_of: "2026-12-21", progress: {} }
  };
}

const sandbox = {
  window: windowStub,
  document: documentStub,
  fetch: stubFetch,
  console
};
vm.createContext(sandbox);
vm.runInContext(src, sandbox);

async function flush(turns) {
  const n = turns || 6;
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve();
  }
  await new Promise((resolve) => setTimeout(resolve, 0));
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve();
  }
}

function snapshot() {
  const out = {};
  for (const [id, node] of nodes.entries()) {
    out[id] = {
      hidden: node.hidden,
      text: node.textContent,
      disabled: node.disabled,
      attrs: node.attrs,
      width: node.style.width || ""
    };
  }
  return out;
}

function textOf(id) { return byId(id).textContent; }

// 递归展开一个节点（含子孙）的可见文字，用来校验步骤列表行内容
function flatText(node) {
  if (!node) { return ""; }
  let out = "";
  if (typeof node.textContent === "string" && node.textContent) {
    out += node.textContent;
  }
  const kids = node.children || [];
  for (let i = 0; i < kids.length; i += 1) {
    out += flatText(kids[i]);
  }
  return out;
}

function stepRows() {
  const host = byId("stepList");
  return (host.children || []).map((row) => ({
    cls: row.className,
    text: flatText(row)
  }));
}

async function main() {
  await flush();

  if (scenario === "A") {
    // 点了「更新数据」→ 检查回可更新 → 点「开始更新」→ /api/run 未返回（pending/busy）
    // → Esc 必须弹确认
    routes["GET /api/update-check"] = {
      body: { can_update: true, latest_trade_date: "2026-12-23" }
    };
    routes["POST /api/run"] = { deferred: true };
    byId("run-launch").dispatch("click");
    await flush();
    const checkState = {
      launchInDlgHidden: byId("launchInDlg").hidden,
      runPostCount
    };
    byId("launchInDlg").dispatch("click");
    byId("runDialog").dispatch("cancel", { preventDefault() {} });
    const confirmShownWhileBusy = byId("closeConfirm").hidden === false;
    // 「继续运行」→ 确认条收起、弹窗不关
    byId("confirmStay").dispatch("click");
    const afterStay = { confirmHidden: byId("closeConfirm").hidden, dialogOpen: byId("runDialog").open };
    // 再按 Esc → 确认 → 「终止并回滚」→ 请求尚未返回时记 pendingAbort
    byId("runDialog").dispatch("cancel", { preventDefault() {} });
    byId("confirmClose").dispatch("click");
    const labelWhilePending = textOf("dlgStateLabel");
    // 让 /api/run 返回「未启动」→ 如实提示无需回滚并自动关闭
    deferreds.shift()({ ok: true, started: false });
    await flush();
    const noticeAfterNotStarted = {
      title: textOf("runNoticeTitle"),
      body: textOf("runNoticeBody"),
      noticeHidden: byId("runNotice").hidden,
      dialogOpen: byId("runDialog").open,
      closedCount: dialogClosedCount
    };
    const lastTimer = timers[timers.length - 1];
    if (lastTimer) { lastTimer.fn(); }
    const afterNoticeTimer = { dialogOpen: byId("runDialog").open, closedCount: dialogClosedCount };
    process.stdout.write(JSON.stringify({
      checkState,
      confirmShownWhileBusy,
      afterStay,
      labelWhilePending,
      noticeAfterNotStarted,
      afterNoticeTimer,
      focusedId,
      stateLabel: textOf("dlgStateLabel")
    }));
    return;
  }

  if (
    scenario === "B1" ||
    scenario === "B2" ||
    scenario === "B3" ||
    scenario === "B4"
  ) {
    // 初始 fetchStatus 已在启动时跑完（路由预置在脚本加载之前）
    const result = {
      name: textOf("stepProgressName"),
      pct: textOf("stepProgressPct"),
      count: textOf("stepProgressCount"),
      barAttrs: byId("stepProgressBar").attrs,
      fillWidth: byId("stepProgressFill").style.width,
      stepHidden: byId("stepProgressWrap").hidden,
      overallPct: textOf("progressPct"),
      overallText: textOf("progressText"),
      stateLabel: textOf("dlgStateLabel")
    };
    process.stdout.write(JSON.stringify(result));
    return;
  }

  if (scenario === "C") {
    // 运行中（初始路由已预置为 RUNNING）→ 终止回 409 → 提示无需回滚并收弹窗
    routes["POST /api/run/abort"] = {
      status: 409,
      body: { ok: false, aborted: false, rolled_back: false, error: "没有启动中的复盘" }
    };
    const runningLabel = textOf("dlgStateLabel");
    byId("abortBtn").dispatch("click");
    await flush();
    const after409 = {
      noticeTitle: textOf("runNoticeTitle"),
      noticeBody: textOf("runNoticeBody"),
      noticeHidden: byId("runNotice").hidden,
      stateLabel: textOf("dlgStateLabel"),
      errorHidden: byId("runError").hidden,
      closedCount: dialogClosedCount,
      rows: stepRows(),
      abortBtnHidden: byId("abortBtn").hidden,
      progressWrapHidden: byId("progressWrap").hidden,
      stepProgressWrapHidden: byId("stepProgressWrap").hidden
    };
    // 自动关闭定时器触发
    const lastTimer = timers[timers.length - 1];
    if (lastTimer) { lastTimer.fn(); }
    const afterTimer = { dialogOpen: byId("runDialog").open, closedCount: dialogClosedCount };
    process.stdout.write(JSON.stringify({ runningLabel, after409, afterTimer }));
    return;
  }

  if (scenario === "E") {
    // 第二种 409：子进程已自行结束（退出码 N），本次未做任何回滚
    routes["POST /api/run/abort"] = {
      status: 409,
      body: {
        ok: false,
        aborted: false,
        rolled_back: false,
        exit_code: 3,
        error: "子进程已自行结束（exit_code=3），无需终止；本次未做任何回滚。"
      }
    };
    const runningLabel = textOf("dlgStateLabel");
    byId("abortBtn").dispatch("click");
    await flush();
    const after409 = {
      noticeTitle: textOf("runNoticeTitle"),
      noticeBody: textOf("runNoticeBody"),
      noticeHidden: byId("runNotice").hidden,
      stateLabel: textOf("dlgStateLabel"),
      errorHidden: byId("runError").hidden,
      rows: stepRows(),
      abortBtnHidden: byId("abortBtn").hidden
    };
    const lastTimer = timers[timers.length - 1];
    if (lastTimer) { lastTimer.fn(); }
    const afterTimer = { dialogOpen: byId("runDialog").open, closedCount: dialogClosedCount };
    process.stdout.write(JSON.stringify({ runningLabel, after409, afterTimer }));
    return;
  }

  if (scenario === "D") {
    // 启动请求未返回时确认终止 → /api/run 回 started=true → 立刻 abort 并回滚
    routes["GET /api/update-check"] = {
      body: { can_update: true, latest_trade_date: "2026-12-23" }
    };
    routes["POST /api/run"] = { deferred: true };
    routes["POST /api/run/abort"] = {
      body: { ok: true, rolled_back: true, aborted: true }
    };
    routes["GET /api/run-status"] = {
      body: {
        overall_status: "RUNNING",
        as_of: "2026-12-21",
        progress: { stages: [{ name: "采集行情", status: "RUNNING" }] }
      }
    };
    byId("run-launch").dispatch("click");
    await flush();
    byId("launchInDlg").dispatch("click");
    byId("runDialog").dispatch("cancel", { preventDefault() {} });
    byId("confirmClose").dispatch("click");
    deferreds.shift()({ ok: true, started: true });
    await flush();
    process.stdout.write(JSON.stringify({
      noticeTitle: textOf("runNoticeTitle"),
      noticeBody: textOf("runNoticeBody"),
      stateLabel: textOf("dlgStateLabel"),
      noticeHidden: byId("runNotice").hidden,
      abortCalled: abortCount > 0
    }));
    return;
  }

  if (scenario === "F") {
    // W-UpdateUI 已是最新分支：检查态 → GET /api/update-check 回 can_update=false →
    // W319 完成态：一行「已更新到当前最新」+ 确认按钮，标题栏/底栏整块隐藏 →
    // 点确认才关弹窗，不刷新整页；再点「更新数据」重开弹窗时标题栏/底栏恢复
    routes["GET /api/update-check"] = {
      body: {
        can_update: false,
        latest_trade_date: "2026-12-23",
        db_latest_date: "2026-12-23"
      }
    };
    byId("run-launch").dispatch("click");
    const checking = {
      dialogOpen: byId("runDialog").open,
      checkingHidden: byId("runChecking").hidden,
      progressWrapHidden: byId("progressWrap").hidden,
      stepProgressWrapHidden: byId("stepProgressWrap").hidden,
      runDoneHidden: byId("runDone").hidden,
      confirmHidden: byId("confirmUpdated").hidden,
      launchInDlgHidden: byId("launchInDlg").hidden,
      abortBtnHidden: byId("abortBtn").hidden,
      rows: stepRows(),
      stateLabel: textOf("dlgStateLabel"),
      runPostCount
    };
    await flush();
    const completed = {
      dialogOpen: byId("runDialog").open,
      runDoneHidden: byId("runDone").hidden,
      doneText: textOf("runDoneText"),
      confirmHidden: byId("confirmUpdated").hidden,
      checkingHidden: byId("runChecking").hidden,
      progressWrapHidden: byId("progressWrap").hidden,
      stepProgressWrapHidden: byId("stepProgressWrap").hidden,
      rows: stepRows(),
      launchInDlgHidden: byId("launchInDlg").hidden,
      abortBtnHidden: byId("abortBtn").hidden,
      // W319：完成态标题栏/底栏/提示块/错误块/二次确认块整块不可见
      headHidden: byId("runDlgHead").hidden,
      footHidden: byId("runDlgFoot").hidden,
      noticeHidden: byId("runNotice").hidden,
      errorHidden: byId("runError").hidden,
      closeConfirmHidden: byId("closeConfirm").hidden,
      closedCount: dialogClosedCount,
      reloadCount,
      runPostCount
    };
    byId("confirmUpdated").dispatch("click");
    const afterConfirm = {
      dialogOpen: byId("runDialog").open,
      closedCount: dialogClosedCount,
      reloadCount
    };
    // W319 A-04：重开弹窗（再点「更新数据」）必须恢复常态，不残留完成态隐藏
    routes["GET /api/update-check"] = {
      body: { can_update: true, latest_trade_date: "2026-12-23" }
    };
    byId("run-launch").dispatch("click");
    await flush();
    const reopened = {
      dialogOpen: byId("runDialog").open,
      headHidden: byId("runDlgHead").hidden,
      footHidden: byId("runDlgFoot").hidden,
      runDoneHidden: byId("runDone").hidden,
      confirmHidden: byId("confirmUpdated").hidden,
      launchHidden: byId("launchInDlg").hidden,
      checkingHidden: byId("runChecking").hidden,
      rows: stepRows(),
      stateLabel: textOf("dlgStateLabel")
    };
    process.stdout.write(
      JSON.stringify({ checking, completed, afterConfirm, reopened })
    );
    return;
  }

  if (scenario === "G") {
    // W-UpdateUI 可更新分支：检查回 can_update=true → 亮「开始更新」（尚未 POST）→
    // 点「开始更新」后 POST /api/run 回 started=true → 轮询到 RUNNING →
    // 只显示两根进度条，不渲染阶段明细行（DOM 里没有任何阶段行）
    routes["GET /api/update-check"] = {
      body: {
        can_update: true,
        latest_trade_date: "2026-12-23",
        db_latest_date: "2026-12-22"
      }
    };
    routes["POST /api/run"] = { body: { ok: true, started: true } };
    routes["GET /api/run-status"] = {
      body: {
        overall_status: "RUNNING",
        as_of: "2026-12-23",
        progress: {
          stages: [
            { name: "采集行情", status: "OK" },
            { name: "数据门禁", status: "RUNNING", progress: { done: 3, total: 10 } }
          ]
        }
      }
    };
    byId("run-launch").dispatch("click");
    const checking = {
      checkingHidden: byId("runChecking").hidden,
      progressWrapHidden: byId("progressWrap").hidden,
      stepProgressWrapHidden: byId("stepProgressWrap").hidden,
      launchInDlgHidden: byId("launchInDlg").hidden,
      rows: stepRows(),
      runPostCount
    };
    await flush();
    const available = {
      dialogOpen: byId("runDialog").open,
      checkingHidden: byId("runChecking").hidden,
      launchInDlgHidden: byId("launchInDlg").hidden,
      launchDisabled: byId("launchInDlg").disabled,
      confirmHidden: byId("confirmUpdated").hidden,
      runDoneHidden: byId("runDone").hidden,
      abortBtnHidden: byId("abortBtn").hidden,
      progressWrapHidden: byId("progressWrap").hidden,
      stepProgressWrapHidden: byId("stepProgressWrap").hidden,
      errorHidden: byId("runError").hidden,
      rows: stepRows(),
      stateLabel: textOf("dlgStateLabel"),
      runPostCount
    };
    byId("launchInDlg").dispatch("click");
    await flush();
    const running = {
      dialogOpen: byId("runDialog").open,
      checkingHidden: byId("runChecking").hidden,
      progressWrapHidden: byId("progressWrap").hidden,
      stepProgressWrapHidden: byId("stepProgressWrap").hidden,
      progressText: textOf("progressText"),
      overallPct: textOf("progressPct"),
      stepName: textOf("stepProgressName"),
      stepCount: textOf("stepProgressCount"),
      rows: stepRows(),
      abortBtnHidden: byId("abortBtn").hidden,
      launchInDlgHidden: byId("launchInDlg").hidden,
      confirmHidden: byId("confirmUpdated").hidden,
      stateLabel: textOf("dlgStateLabel"),
      runPostCount
    };
    process.stdout.write(JSON.stringify({ checking, available, running }));
    return;
  }

  if (scenario === "U1") {
    // 可更新：只亮「开始更新」，此时一次 POST /api/run 都没有；
    // 点了「开始更新」才 POST 一次，重复点击不再发第二次
    routes["GET /api/update-check"] = {
      body: {
        can_update: true,
        latest_trade_date: "2026-12-29",
        db_latest_date: "2026-12-28"
      }
    };
    routes["POST /api/run"] = { body: { ok: true, started: true } };
    routes["GET /api/run-status"] = {
      body: {
        overall_status: "RUNNING",
        as_of: "2026-12-29",
        progress: { stages: [{ name: "采集行情", status: "RUNNING" }] }
      }
    };
    byId("run-launch").dispatch("click");
    await flush();
    const checked = {
      dialogOpen: byId("runDialog").open,
      checkingHidden: byId("runChecking").hidden,
      launchHidden: byId("launchInDlg").hidden,
      launchDisabled: byId("launchInDlg").disabled,
      launchText: textOf("launchInDlg"),
      confirmHidden: byId("confirmUpdated").hidden,
      runDoneHidden: byId("runDone").hidden,
      abortHidden: byId("abortBtn").hidden,
      progressWrapHidden: byId("progressWrap").hidden,
      stepProgressWrapHidden: byId("stepProgressWrap").hidden,
      errorHidden: byId("runError").hidden,
      rows: stepRows(),
      stateLabel: textOf("dlgStateLabel"),
      runPostCount
    };
    byId("launchInDlg").dispatch("click");
    await flush();
    const afterLaunch = {
      checkingHidden: byId("runChecking").hidden,
      launchHidden: byId("launchInDlg").hidden,
      confirmHidden: byId("confirmUpdated").hidden,
      runDoneHidden: byId("runDone").hidden,
      abortHidden: byId("abortBtn").hidden,
      progressWrapHidden: byId("progressWrap").hidden,
      stepProgressWrapHidden: byId("stepProgressWrap").hidden,
      stateLabel: textOf("dlgStateLabel"),
      runPostCount
    };
    // 运行中再点一次「开始更新」也不应再发 POST（运行中按钮本身也应收起）
    byId("launchInDlg").dispatch("click");
    await flush();
    const afterSecondClick = { runPostCount };
    process.stdout.write(
      JSON.stringify({ checked, afterLaunch, afterSecondClick })
    );
    return;
  }

  if (scenario === "U2") {
    // 已是最新（W319）：显示「已更新到当前最新」+ 确认，标题栏/底栏隐藏，不显示「开始更新」
    routes["GET /api/update-check"] = {
      body: {
        can_update: false,
        latest_trade_date: "2026-12-28",
        db_latest_date: "2026-12-28"
      }
    };
    byId("run-launch").dispatch("click");
    await flush();
    const checked = {
      dialogOpen: byId("runDialog").open,
      checkingHidden: byId("runChecking").hidden,
      runDoneHidden: byId("runDone").hidden,
      doneText: textOf("runDoneText"),
      confirmHidden: byId("confirmUpdated").hidden,
      launchHidden: byId("launchInDlg").hidden,
      abortHidden: byId("abortBtn").hidden,
      errorHidden: byId("runError").hidden,
      progressWrapHidden: byId("progressWrap").hidden,
      stepProgressWrapHidden: byId("stepProgressWrap").hidden,
      rows: stepRows(),
      stateLabel: textOf("dlgStateLabel"),
      headHidden: byId("runDlgHead").hidden,
      footHidden: byId("runDlgFoot").hidden,
      noticeHidden: byId("runNotice").hidden,
      errorHidden: byId("runError").hidden,
      closeConfirmHidden: byId("closeConfirm").hidden,
      closedCount: dialogClosedCount,
      reloadCount,
      runPostCount
    };
    process.stdout.write(JSON.stringify({ checked }));
    return;
  }

  if (scenario === "U3") {
    // 检查接口报错（HTTP 500）：一句人话失败提示，不显示已完成/开始更新
    routes["GET /api/update-check"] = {
      status: 500,
      body: { ok: false, error: "Traceback: boom at C:\\x.py" }
    };
    byId("run-launch").dispatch("click");
    await flush();
    const checked = {
      dialogOpen: byId("runDialog").open,
      checkingHidden: byId("runChecking").hidden,
      errorHidden: byId("runError").hidden,
      errorTitle: textOf("runErrorTitle"),
      errorText: textOf("runErrorText"),
      runDoneHidden: byId("runDone").hidden,
      confirmHidden: byId("confirmUpdated").hidden,
      launchHidden: byId("launchInDlg").hidden,
      abortHidden: byId("abortBtn").hidden,
      rows: stepRows(),
      stateLabel: textOf("dlgStateLabel"),
      runPostCount
    };
    process.stdout.write(JSON.stringify({ checked }));
    return;
  }

  if (scenario === "U4") {
    // 网络不可达（没有为 /api/update-check 配置路由 → fetch 直接 reject）
    byId("run-launch").dispatch("click");
    await flush();
    const checked = {
      dialogOpen: byId("runDialog").open,
      checkingHidden: byId("runChecking").hidden,
      errorHidden: byId("runError").hidden,
      errorTitle: textOf("runErrorTitle"),
      errorText: textOf("runErrorText"),
      runDoneHidden: byId("runDone").hidden,
      confirmHidden: byId("confirmUpdated").hidden,
      launchHidden: byId("launchInDlg").hidden,
      abortHidden: byId("abortBtn").hidden,
      rows: stepRows(),
      stateLabel: textOf("dlgStateLabel"),
      runPostCount
    };
    process.stdout.write(JSON.stringify({ checked }));
    return;
  }

  if (scenario === "U5") {
    // 接口回 200 但没给出可用的 can_update 结论（判定不出来）：同按检查失败处理
    routes["GET /api/update-check"] = {
      body: { ok: false, can_update: null, error: "源不可达" }
    };
    byId("run-launch").dispatch("click");
    await flush();
    const checked = {
      dialogOpen: byId("runDialog").open,
      checkingHidden: byId("runChecking").hidden,
      errorHidden: byId("runError").hidden,
      errorTitle: textOf("runErrorTitle"),
      errorText: textOf("runErrorText"),
      runDoneHidden: byId("runDone").hidden,
      confirmHidden: byId("confirmUpdated").hidden,
      launchHidden: byId("launchInDlg").hidden,
      abortHidden: byId("abortBtn").hidden,
      rows: stepRows(),
      stateLabel: textOf("dlgStateLabel"),
      runPostCount
    };
    process.stdout.write(JSON.stringify({ checked }));
    return;
  }

  if (scenario === "S") {
    // W319 本次跑完 SUCCESS：renderSuccess 也进统一完成态（一行「已更新到当前最新」+ 确认），
    // 不自动关弹窗、不自动刷新整页
    routes["GET /api/update-check"] = {
      body: { can_update: true, latest_trade_date: "2026-12-29" }
    };
    routes["POST /api/run"] = { body: { ok: true, started: true } };
    routes["GET /api/run-status"] = {
      body: {
        overall_status: "SUCCESS",
        as_of: "2026-12-29",
        progress: {
          stages: [{ name: "采集行情", status: "SUCCESS" }],
          finished_at: "2026-12-29T20:20:00+08:00"
        }
      }
    };
    byId("run-launch").dispatch("click");
    await flush();
    byId("launchInDlg").dispatch("click");
    await flush();
    const completed = {
      dialogOpen: byId("runDialog").open,
      runDoneHidden: byId("runDone").hidden,
      doneText: textOf("runDoneText"),
      confirmHidden: byId("confirmUpdated").hidden,
      checkingHidden: byId("runChecking").hidden,
      noticeHidden: byId("runNotice").hidden,
      errorHidden: byId("runError").hidden,
      progressWrapHidden: byId("progressWrap").hidden,
      stepProgressWrapHidden: byId("stepProgressWrap").hidden,
      headHidden: byId("runDlgHead").hidden,
      footHidden: byId("runDlgFoot").hidden,
      launchHidden: byId("launchInDlg").hidden,
      abortHidden: byId("abortBtn").hidden,
      closeConfirmHidden: byId("closeConfirm").hidden,
      rows: stepRows(),
      closedCount: dialogClosedCount,
      reloadCount,
      runPostCount
    };
    byId("confirmUpdated").dispatch("click");
    const afterConfirm = {
      dialogOpen: byId("runDialog").open,
      closedCount: dialogClosedCount,
      reloadCount
    };
    process.stdout.write(JSON.stringify({ completed, afterConfirm }));
    return;
  }

  throw new Error("未知场景 " + scenario);
}

main().catch((err) => {
  process.stderr.write(String(err && err.stack ? err.stack : err));
  process.exit(1);
});
