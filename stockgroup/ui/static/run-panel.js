/*
 * 更新数据面板：首页右下角浮动按钮 → 弹窗 → 只读轮询进度。
 *
 * 红线（docs/需求/需求_20261220_首页UI改版.md §一②③④、宪章 v1.2 第二款）：
 *   - 启动只发 POST /api/run，不发任何业务参数，日期由服务器取最新交易日；
 *   - 不直接写库（落库由 CLI 子进程按 --commit 完成），也不改任何表；
 *   - 终止走 POST /api/run/abort，把库与磁盘产物还原到点击启动之前；
 *   - 页面数字全部来自接口，脚本内不写任何示例数值；
 *   - 失败只给一句人话原因，不暴露堆栈、文件路径或命令行。
 *
 * 进度字段口径（cli-contracts.md §9.1，经 /api/run-status 转出）：
 *   progress.state ∈ NOT_STARTED / RUNNING / STALLED / SUCCESS / FAILED /
 *                    MALFORMED / ABORTED
 *   progress.progress = run_progress.json 原文（含 stages[]、exit_code、
 *                    finished_at、error），本脚本只读不写。
 *   stages[].progress = {done, total} 是后端上报的步骤内真实计数（W300）；
 *                    旧进度文件没有这个字段时按 0 / 1 如实显示，不估算。
 */
(function () {
  "use strict";

  var POLL_MS = 1500;
  var CLOSE_AFTER_DONE_MS = 2400;
  var CLOSE_AFTER_NOTICE_MS = 1600;
  var TOTAL = 9;
  // W319：完成态只留这一行文案，不再按日期拼文案
  var COMPLETE_LINE = "已更新到当前最新";

  // 九个阶段：index 0 是界面侧的快照步骤（流水线没有这个阶段），
  // 1..8 的 pipeline 字段对应 run_progress.json 里的中文阶段名
  // （W279：采集行情之后插入「派生层生产」「派生层灌库」两个阶段；
  //  W283：2026-12-29 用户拍板把「发邮件」移出 run 编排，阶段数 10→9）。
  // W184：阶段名只用于整体进度折算与读屏播报，弹窗里不再渲染阶段明细行。
  var STAGES = [
    { label: "准备快照", pipeline: null },
    { label: "采集行情", pipeline: "采集行情" },
    { label: "派生层生产", pipeline: "派生层生产" },
    { label: "派生层灌库", pipeline: "派生层灌库" },
    { label: "数据门禁", pipeline: "数据门禁" },
    { label: "选股", pipeline: "选股" },
    { label: "交易员决策", pipeline: "交易员决策" },
    { label: "全轮校验", pipeline: "全轮校验" },
    { label: "出报告", pipeline: "报告" }
  ];

  // 徽标文案逐字取设计方案 §3A；「只说不做」，本项目从不真发信
  var BADGE = {
    PENDING: "待开始",
    RUNNING: "进行中",
    SUCCESS: "已完成",
    FAILED: "失败",
    SKIP: "已跳过（未要求发信）"
  };

  var state = {
    timer: null,
    running: false,
    busy: false,
    watched: false,
    lastIndex: -1,
    doneTimer: null,
    pending: false,
    pendingAbort: false,
    aborting: false,
    checking: false,
    checkSeq: 0
  };

  function byId(id) {
    return document.getElementById(id);
  }

  function show(node, visible) {
    if (!node) {
      return;
    }
    node.hidden = !visible;
  }

  function text(id, value) {
    var node = byId(id);
    if (node) {
      node.textContent = value == null ? "" : String(value);
    }
  }

  function announce(message) {
    var node = byId("runAnnounce");
    if (!node) {
      return;
    }
    // 同一句重复播报时先清空，避免读屏软件吞掉第二次
    node.textContent = "";
    window.setTimeout(function () {
      node.textContent = message;
    }, 40);
  }

  // W319：完成态显隐总开关——极简只留 #runDone + #confirmUpdated，
  // 标题栏与底部按钮整块收起；非完成态一律复原（需求 A-01 / A-04）。
  // 参数：complete 为 true 表示进入完成态，false 表示恢复常态。
  // 返回：无。异常：无。副作用：改若干节点 hidden。
  function showCompleteChrome(complete) {
    show(byId("runDlgHead"), !complete);
    show(byId("runDlgFoot"), !complete);
  }

  function indexOfPipeline(name) {
    if (!name) {
      return -1;
    }
    for (var i = 0; i < STAGES.length; i += 1) {
      if (STAGES[i].pipeline === name) {
        return i;
      }
    }
    return -1;
  }

  // run_progress.json 的阶段状态（OK/FAIL/SKIP/RUNNING）→ 界面五态
  function mapStatus(status) {
    if (status === "OK") {
      return "SUCCESS";
    }
    if (status === "SKIP") {
      return "SKIP";
    }
    if (status === "FAIL") {
      return "FAILED";
    }
    if (status === "RUNNING") {
      return "RUNNING";
    }
    return "PENDING";
  }

  // 把进度文件折算成已做到第几步（W184：不再产出逐行状态，只要 reached）
  function computeView(prog) {
    var rawStages = (prog && prog.stages) || [];
    // 快照步骤没有对应的进度文件条目：只要有任一阶段开始，它就已完成
    var completed = rawStages.length > 0 ? 1 : 0;
    var running = false;
    for (var j = 0; j < rawStages.length; j += 1) {
      var kind = mapStatus(rawStages[j] ? rawStages[j].status : "");
      if (kind === "SUCCESS" || kind === "SKIP") {
        completed += 1;
      } else if (kind === "RUNNING") {
        running = true;
      }
    }
    var reached = completed + (running ? 1 : 0);
    if (reached > TOTAL) {
      reached = TOTAL;
    }
    return { reached: reached };
  }

  // 总体进度：第 x / 9 阶段 + 百分比（W184 弹窗里唯一一根进度条）
  function renderProgress(reached) {
    var safe = typeof reached === "number" ? reached : 0;
    var pct = Math.round((safe / TOTAL) * 100);
    text("progressText", "第 " + safe + " / " + TOTAL + " 阶段");
    text("progressPct", pct + "%");
    var bar = byId("progressBar");
    var fill = byId("progressFill");
    if (bar) {
      bar.setAttribute("aria-valuenow", String(safe));
      bar.setAttribute("aria-valuetext", "已完成 " + safe + " / " + TOTAL + " 阶段");
    }
    if (fill) {
      fill.style.width = pct + "%";
    }
    show(byId("progressWrap"), true);
  }

  // 当前步骤：优先取进度文件里 status=RUNNING 的阶段；没有 RUNNING 阶段时
  // 取最后一个阶段；进度文件为空时回到界面侧第 0 步（准备快照）
  function currentStep(prog) {
    var rawStages = (prog && prog.stages) || [];
    var i;
    for (i = 0; i < rawStages.length; i += 1) {
      if (rawStages[i] && rawStages[i].status === "RUNNING") {
        return { index: indexOfPipeline(rawStages[i].name), stage: rawStages[i] };
      }
    }
    if (rawStages.length > 0) {
      var last = rawStages[rawStages.length - 1];
      return { index: indexOfPipeline(last && last.name), stage: last };
    }
    return { index: 0, stage: null };
  }

  // 读步骤内计数：缺 progress 字段（旧进度文件）按 0 / 1，不按时间估算
  function readStepCount(stage) {
    var count = stage && stage.progress;
    var done = 0;
    var total = 1;
    if (
      count &&
      typeof count.done === "number" &&
      typeof count.total === "number"
    ) {
      done = count.done;
      total = count.total;
    }
    if (!(total > 0)) {
      total = 1;
      done = 0;
    }
    if (done < 0) {
      done = 0;
    }
    if (done > total) {
      done = total;
    }
    return { done: done, total: total };
  }

  // 第二部分「当前步骤进度」：步骤名 + 步骤内百分比 + 已完成 x / 总数
  function renderStepProgress(prog) {
    var current = currentStep(prog);
    var label =
      current.index >= 0 && STAGES[current.index]
        ? STAGES[current.index].label
        : STAGES[0].label;
    var count = readStepCount(current.stage);
    var pct = Math.round((count.done / count.total) * 100);
    text("stepProgressName", label);
    text("stepProgressPct", pct + "%");
    text("stepProgressCount", "已完成 " + count.done + " / " + count.total);
    var bar = byId("stepProgressBar");
    var fill = byId("stepProgressFill");
    if (bar) {
      bar.setAttribute("aria-valuenow", String(count.done));
      bar.setAttribute("aria-valuemax", String(count.total));
      bar.setAttribute(
        "aria-valuetext",
        "已完成 " + count.done + " / " + count.total
      );
    }
    if (fill) {
      fill.style.width = pct + "%";
    }
    show(byId("stepProgressWrap"), true);
  }

  // W184：阶段明细行不再渲染——空容器保持隐藏并清空，任何阶段名/描述/徽标/耗时都不进 DOM
  function renderSteps(view) {
    var host = byId("stepList");
    if (!host) {
      return;
    }
    show(host, false);
    while (host.firstChild) {
      host.removeChild(host.firstChild);
    }
  }

  // 点按钮后的第一个状态：只报「正在检查」，不提前渲染阶段明细（W137b）
  // W184：检查态只留转圈 + 一句检查提示，进度条与底部「开始更新」按钮都不显示
  function renderChecking() {
    showCompleteChrome(false);
    show(byId("launchInDlg"), false);
    show(byId("runChecking"), true);
    show(byId("runDone"), false);
    show(byId("confirmUpdated"), false);
    show(byId("runLoading"), false);
    show(byId("runError"), false);
    show(byId("runNotice"), false);
    show(byId("progressWrap"), false);
    show(byId("stepProgressWrap"), false);
    show(byId("abortBtn"), false);
    text("dlgStateLabel", "检查中…");
    renderSteps(null);
  }

  // W-UpdateUI-20261229：检查结论为「可更新」——只亮出底部「开始更新」，
  // 此时尚未启动任何子进程；用户点「开始更新」才走 launch() → POST /api/run。
  function renderUpdateAvailable() {
    showCompleteChrome(false);
    show(byId("runChecking"), false);
    show(byId("runDone"), false);
    show(byId("confirmUpdated"), false);
    show(byId("runError"), false);
    show(byId("runNotice"), false);
    show(byId("progressWrap"), false);
    show(byId("stepProgressWrap"), false);
    show(byId("abortBtn"), false);
    renderSteps(null);
    var btn = byId("launchInDlg");
    show(btn, true);
    if (btn) {
      btn.disabled = false;
    }
    text("dlgStateLabel", "可更新");
    announce("今天可以更新，点「开始更新」开始。");
  }

  // 检查失败（行情源不可达 / 接口报错 / 网络不通）：只说一句人话，
  // 不显示「已完成」也不显示「开始更新」，不自动启动任何东西（需求 §一.4）。
  function renderCheckFailed() {
    var line = "暂时查不到今天的数据该不该更新，请稍后再点一次「更新数据」。";
    showCompleteChrome(false);
    show(byId("runChecking"), false);
    show(byId("runDone"), false);
    show(byId("confirmUpdated"), false);
    show(byId("progressWrap"), false);
    show(byId("stepProgressWrap"), false);
    show(byId("abortBtn"), false);
    show(byId("launchInDlg"), false);
    renderSteps(null);
    text("runErrorTitle", line);
    text("runErrorText", "");
    show(byId("runError"), true);
    show(byId("runNotice"), false);
    text("dlgStateLabel", "检查失败");
    announce(line);
  }

  // W-UpdateUI-20261229：点首页「更新数据」后先只读地问服务端「今天该不该更新」
  // （GET /api/update-check），不启动子进程、不写任何东西：
  //   can_update=true  → 亮出「开始更新」，用户点了才 POST /api/run；
  //   can_update=false → 完成态「已更新到当前最新」+「确认」（W319 极简）；
  //   请求失败/回包不可信 → 一句人话失败提示，不冒充结论。
  function checkUpdate() {
    if (state.busy || state.running || state.pending || state.checking) {
      return;
    }
    state.checking = true;
    state.checkSeq += 1;
    var seq = state.checkSeq;
    renderChecking();
    announce("正在检查今天的数据是否已更新");
    fetch("/api/update-check", {
      headers: { Accept: "application/json" },
      cache: "no-store"
    })
      .then(function (res) {
        if (!res.ok) {
          throw new Error("update-check failed");
        }
        return res.json();
      })
      .then(function (data) {
        if (seq !== state.checkSeq || !state.checking) {
          return;
        }
        state.checking = false;
        if (!data || typeof data.can_update !== "boolean") {
          renderCheckFailed();
          return;
        }
        if (data.can_update === true) {
          renderUpdateAvailable();
          return;
        }
        if (
          typeof data.latest_trade_date === "string" &&
          data.latest_trade_date
        ) {
          renderCompleted({ date: data.latest_trade_date });
          return;
        }
        renderCheckFailed();
      })
      .catch(function () {
        if (seq !== state.checkSeq || !state.checking) {
          return;
        }
        state.checking = false;
        renderCheckFailed();
      });
  }

  // 点弹窗里的「开始更新」后、/api/run 尚未返回时的过渡态：
  // 明确告诉用户「正在启动」，两根进度条先收起，不显示 0% 冒充没在跑
  function renderLoading() {
    showCompleteChrome(false);
    show(byId("launchInDlg"), false);
    show(byId("runChecking"), true);
    show(byId("runDone"), false);
    show(byId("confirmUpdated"), false);
    show(byId("runError"), false);
    show(byId("runNotice"), false);
    show(byId("progressWrap"), false);
    show(byId("stepProgressWrap"), false);
    text("dlgStateLabel", "正在启动…");
    announce("正在启动更新");
  }

  // W319 完成态：正文只有一行「已更新到当前最新」+ 一个「确认」按钮；
  // 标题栏（含右上角 ×，对应标题栏里的关闭按钮）与底部按钮整块隐藏。
  // 两种来源（/api/update-check 回 can_update=false，或 /api/run 回 completed=true）
  // 以及 renderSuccess 都走这里，文案统一。
  // 参数：无；返回：无；
  // 副作用：改节点显隐与文案，不自动关弹窗、不刷新页面（需求 A-02）。
  function renderComplete() {
    text("runDoneText", COMPLETE_LINE);
    show(byId("runDone"), true);
    show(byId("confirmUpdated"), true);
    show(byId("runChecking"), false);
    show(byId("runLoading"), false);
    show(byId("progressWrap"), false);
    show(byId("stepProgressWrap"), false);
    show(byId("runNotice"), false);
    show(byId("runError"), false);
    show(byId("abortBtn"), false);
    show(byId("launchInDlg"), false);
    show(byId("closeConfirm"), false);
    show(byId("stepList"), false);
    renderSteps(null);
    showCompleteChrome(true);
    text("dlgStateLabel", "已完成");
    announce(COMPLETE_LINE);
  }

  // 旧名保留：renderCompleted() 现在只看完成态本身，不再拼日期
  function renderCompleted() {
    renderComplete();
  }

  function humanStage(stageName) {
    var index = indexOfPipeline(stageName);
    return index >= 0 ? STAGES[index].label : "未知阶段";
  }

  function renderFailure(prog) {
    showCompleteChrome(false);
    var exitCode = prog ? prog.exit_code : null;
    var stageName = (prog && prog.error && prog.error.stage) || null;
    // W137b：失败只说「更新失败」+ 一行可读原因，退出码与阶段名进原因句
    var title = "更新失败";
    var reason =
      "失败于「" + humanStage(stageName) + "」这一步，后面的步骤没有再往下跑。";
    if (typeof exitCode === "number") {
      reason += "（退出码 " + exitCode + "）";
    }
    reason += "可以让开发看一眼运行日志，再点一次更新。";
    text("runErrorTitle", title);
    text(
      "runErrorText",
      reason
    );
    show(byId("runError"), true);
    show(byId("runLoading"), false);
    show(byId("progressWrap"), true);
    show(byId("confirmUpdated"), false);
    show(byId("runDone"), false);
    text("dlgStateLabel", "未完成");
    announce(title + "：" + reason);
  }

  // W319：本次跑完 SUCCESS 也进统一完成态（不再显示「已完成 <asOf> 复盘 · 时间」）
  function renderSuccess() {
    renderComplete();
  }

  function renderAborted() {
    showCompleteChrome(false);
    text("runNoticeTitle", "已回滚");
    text("runNoticeBody", "已回到启动之前：库与产物都还原了，页面马上刷新。");
    show(byId("runNotice"), true);
    show(byId("runError"), false);
    show(byId("runLoading"), false);
    show(byId("runDone"), false);
    show(byId("confirmUpdated"), false);
    text("dlgStateLabel", "已终止");
  }

  function renderUnreachable() {
    showCompleteChrome(false);
    text("runErrorTitle", "没连上看板服务");
    text("runErrorText", "刷新页面再试；一直这样说明看板进程已经不在了。");
    show(byId("runError"), true);
    show(byId("runDone"), false);
    show(byId("confirmUpdated"), false);
    text("dlgStateLabel", "状态未知");
  }

  function setBusy(busy) {
    state.busy = busy;
    var dialogBtn = byId("launchInDlg");
    if (dialogBtn) {
      dialogBtn.disabled = busy || state.running;
    }
    var dockBtn = byId("run-launch");
    if (dockBtn) {
      dockBtn.disabled = busy || state.running;
    }
    var abortBtn = byId("abortBtn");
    if (abortBtn) {
      abortBtn.disabled = false;
      show(abortBtn, state.running);
    }
  }

  function startPolling() {
    if (state.timer) {
      return;
    }
    state.timer = window.setInterval(fetchStatus, POLL_MS);
  }

  function stopPolling() {
    if (state.timer) {
      window.clearInterval(state.timer);
      state.timer = null;
    }
  }

  function applyProgress(prog, overall, asOf) {
    var view = computeView(prog);
    showCompleteChrome(false);
    // W184：一旦有真实进度（运行中/失败/完成/终止），检查态的转圈就收起
    show(byId("runChecking"), false);
    show(byId("runDone"), false);
    show(byId("confirmUpdated"), false);
    renderProgress(view.reached);
    renderStepProgress(prog);
    renderSteps(view);

    var currentIndex = view.reached > 0 ? view.reached - 1 : -1;
    if (currentIndex !== state.lastIndex) {
      state.lastIndex = currentIndex;
      if (currentIndex >= 0) {
        announce("第 " + view.reached + " 阶段：" + STAGES[currentIndex].label);
      }
    }

    if (overall === "FAILED") {
      renderFailure(prog);
      return;
    }
    if (overall === "SUCCESS") {
      renderSuccess(prog, asOf);
      return;
    }
    if (overall === "ABORTED") {
      renderAborted();
      return;
    }
    if (overall === "MALFORMED") {
      text("runErrorTitle", "进度读不出来");
      text("runErrorText", "这次的进度记录坏了，复盘结果不可信，请重新启动一次。");
      show(byId("runError"), true);
      text("dlgStateLabel", "进度异常");
      return;
    }
    show(byId("runError"), false);
    show(byId("runNotice"), false);
    show(byId("runLoading"), false);
    text("dlgStateLabel", overall === "STALLED" ? "进行中（响应慢）" : "进行中");
  }

  function fetchStatus() {
    return fetch("/api/run-status", {
      headers: { Accept: "application/json" },
      cache: "no-store"
    })
      .then(function (res) {
        return res.json();
      })
      .then(function (data) {
        var prog = data.progress || {};
        // 服务端把状态放在顶层 overall_status，progress 是 run_progress.json 原文
        var overall = data.overall_status || "NOT_STARTED";
        var asOf = data.as_of;
        state.running = overall === "RUNNING" || overall === "STALLED";
        setBusy(false);
        if (overall === "NOT_STARTED") {
          showCompleteChrome(false);
          renderProgress(0);
          renderStepProgress(null);
          renderSteps(null);
          // W184：未运行态不展示进度条（点按钮后先出检查态，不显示 0%）
          show(byId("progressWrap"), false);
          show(byId("stepProgressWrap"), false);
          show(byId("runChecking"), false);
          show(byId("runDone"), false);
          show(byId("confirmUpdated"), false);
          show(byId("runLoading"), false);
          text("dlgStateLabel", "未运行");
          stopPolling();
          return;
        }
        // prog 就是 run_progress.json 原文（含 stages[]）；它没有再套一层 progress
        applyProgress(prog, overall, asOf);
        if (overall === "RUNNING" || overall === "STALLED") {
          startPolling();
          return;
        }
        stopPolling();
        if (overall === "SUCCESS") { announce("复盘完成"); }
        // W184：轮询到 SUCCESS 且不是本次 watch → 走「已更新 + 确认」提示，不自动关、不刷新
        if (overall === "SUCCESS" && !state.watched) {
          renderCompleted({ date: data.run_date || data.as_of });
          return;
        }
        // W319：完成态不自动关弹窗、不自动刷新整页（需求 A-02）；只有终止回滚仍自动刷新
        if (overall === "ABORTED") {
          scheduleReload();
        }
      })
      .catch(function () {
        renderUnreachable();
        stopPolling();
      });
  }

  function scheduleReload() {
    // 只有「本页看着它从启动跑到结束」才自动刷新；否则每次打开首页都会
    // 因为读到某个历史日的 SUCCESS 而反复重载。
    if (state.doneTimer || !state.watched) {
      return;
    }
    state.doneTimer = window.setTimeout(function () {
      closeDialogNow();
      window.location.reload();
    }, CLOSE_AFTER_DONE_MS);
  }

  function launch() {
    if (state.busy || state.running || state.pending || state.checking) {
      return;
    }
    state.pending = true;
    state.pendingAbort = false;
    setBusy(true);
    renderLoading();
    announce("正在启动复盘");
    fetch("/api/run", {
      method: "POST",
      headers: { Accept: "application/json" }
    })
      .then(function (res) {
        return res.json().then(function (body) {
          return { status: res.status, body: body };
        });
      })
      .then(function (result) {
        var body = result.body || {};
        var wantAbort = state.pendingAbort;
        state.pending = false;
        state.pendingAbort = false;
        if (wantAbort) {
          // 启动请求还没返回时用户就点了关闭并确认终止：
          // 已经起子进程（202 / started=true）→ 立刻走终止并回滚；
          // 没起来或已完成 → 如实提示「无需回滚」，不谎报已回滚。
          if (body.ok && body.started === true) {
            state.running = true;
            state.watched = true;
            setBusy(false);
            startPolling();
            abortRun();
            return;
          }
          setBusy(false);
          renderNoRunToRollback();
          return;
        }
        if (!body.ok) {
          setBusy(false);
          showCompleteChrome(false);
          text("runErrorTitle", "这次没能启动");
          text(
            "runErrorText",
            "上一轮可能还在跑，或者看板服务状态不对。刷新页面确认没有在跑的复盘后再试。"
          );
          show(byId("runError"), true);
          text("dlgStateLabel", "启动失败");
          return;
        }
        if (body.completed === true) {
          // 今天的数据已经更新过：不重跑，只回一行完成提示
          setBusy(false);
          renderCompleted(body);
          return;
        }
        if (body.started === false) {
          // 该交易日已经跑完、服务端拒绝重跑（不是失败）
          setBusy(false);
          showCompleteChrome(false);
          text("runErrorTitle", "这个交易日已经跑过了");
          text(
            "runErrorText",
            "不重复跑同一天。要重跑请换一个交易日，或让开发手工处理。"
          );
          show(byId("runError"), true);
          text("dlgStateLabel", "未重跑");
          return;
        }
        state.running = true;
        state.watched = true;
        setBusy(false);
        startPolling();
        fetchStatus();
      })
      .catch(function () {
        state.pending = false;
        state.pendingAbort = false;
        setBusy(false);
        renderUnreachable();
      });
  }

  function abortRun() {
    if (!state.running || state.aborting) {
      return;
    }
    state.aborting = true;
    text("dlgStateLabel", "正在终止…");
    announce("正在终止并回滚");
    fetch("/api/run/abort", {
      method: "POST",
      headers: { Accept: "application/json" }
    })
      .then(function (res) {
        return res.json().then(function (body) {
          return { status: res.status, body: body };
        });
      })
      .then(function (result) {
        var body = result.body || {};
        state.aborting = false;
        if (body && body.ok) {
          state.running = false;
          stopPolling();
          renderAborted();
          scheduleReload();
          return;
        }
        // 服务端回 409「没有启动中的复盘」：子进程没起或已自行结束，也如实说
        // 明没有可回滚的东西，并把弹窗收掉，不留在原地假装还在跑。
        if (
          body &&
          body.aborted === false &&
          body.rolled_back === false &&
          body.ok !== true
        ) {
          // W168：两种 409 语义不同，按服务端给的字段区分——
          // 带 exit_code = 子进程已自行结束（本次未做任何回滚）；
          // 不带 = 本次界面没有启动中的复盘（未开始/无可终止）。
          if (Object.prototype.hasOwnProperty.call(body, "exit_code")) {
            renderRunAlreadyExited(body);
          } else {
            renderNoRunToRollback();
          }
          return;
        }
        text("runErrorTitle", "没能终止");
        text("runErrorText", String((body && body.error) || "服务没有接受终止请求。"));
        show(byId("runError"), true);
        text("dlgStateLabel", "进行中");
      })
      .catch(function () {
        state.aborting = false;
        renderUnreachable();
      });
  }

  function confirmNode() {
    return byId("closeConfirm");
  }

  // 「没有可回滚的更新」：先如实提示一句话，再自动关闭弹窗，不静默
  function renderNoRunToRollback() {
    var line = "还没有开始更新，无需回滚";
    clearRunningSteps();
    text("runNoticeTitle", line);
    text("runNoticeBody", "当前没有在运行的更新，弹窗马上关闭。");
    show(byId("runNotice"), true);
    show(byId("runError"), false);
    show(byId("runLoading"), false);
    text("dlgStateLabel", "未运行");
    announce(line);
    window.setTimeout(closeDialogNow, CLOSE_AFTER_NOTICE_MS);
  }

  // W168：子进程已自行结束（服务端 409 带 exit_code）：如实说退出码与「未做任何回滚」，
  // 不得套用「还没有开始更新」的文案（那是另一种 409）。
  function renderRunAlreadyExited(body) {
    var code = body ? body.exit_code : null;
    var title =
      typeof code === "number"
        ? "子进程已自行结束（退出码 " + code + "），本次未做任何回滚"
        : "子进程已自行结束，本次未做任何回滚";
    clearRunningSteps();
    text("runNoticeTitle", title);
    text("runNoticeBody", "当前没有可终止的进程，弹窗马上关闭。");
    show(byId("runNotice"), true);
    show(byId("runError"), false);
    show(byId("runLoading"), false);
    text("dlgStateLabel", "未运行");
    announce(title);
    window.setTimeout(closeDialogNow, CLOSE_AFTER_NOTICE_MS);
  }

  // W168：停掉后立刻清掉「进行中」残留——步骤列表回初始待开始、两根进度条收起、
  // 终止按钮隐藏，不等 1600ms 自动关闭弹窗时才消失。
  function clearRunningSteps() {
    state.running = false;
    stopPolling();
    renderSteps(null);
    show(byId("progressWrap"), false);
    show(byId("stepProgressWrap"), false);
    show(byId("confirmUpdated"), false);
    setBusy(false);
  }

  // 运行中关闭 = 询问是否终止（需求 §一④）：默认「继续运行」，破坏性那个靠右
  // W301：启动请求尚未返回（state.pending / state.busy）同样弹确认，
  // 不再允许「点了更新、请求还在检查」这段被静默关掉。
  function requestClose() {
    if (state.running || state.busy || state.pending) {
      show(confirmNode(), true);
      var stay = byId("confirmStay");
      if (stay) {
        stay.focus();
      }
      return;
    }
    closeDialogNow();
  }

  function closeDialogNow() {
    show(confirmNode(), false);
    // 检查请求还没回来就关掉弹窗：作废这次检查回包，不再拿旧结论改界面
    state.checking = false;
    state.checkSeq += 1;
    var dialog = byId("runDialog");
    if (dialog && typeof dialog.close === "function") {
      dialog.close();
    }
  }

  function openDialog() {
    var dialog = byId("runDialog");
    if (!dialog) {
      return;
    }
    show(confirmNode(), false);
    // W319：每次打开弹窗先恢复常态（标题栏/底栏回来），不残留上次完成态的隐藏
    showCompleteChrome(false);
    if (typeof dialog.showModal === "function" && !dialog.open) {
      dialog.showModal();
    } else if (typeof dialog.show === "function") {
      dialog.show();
    }
  }

  function onLaunchClick() {
    openDialog();
    checkUpdate();
  }

  function bind() {
    var dock = byId("run-launch");
    if (dock) {
      dock.addEventListener("click", onLaunchClick);
    }
    var again = byId("launchInDlg");
    if (again) {
      again.addEventListener("click", launch);
    }
    var abortBtn = byId("abortBtn");
    if (abortBtn) {
      abortBtn.addEventListener("click", abortRun);
    }
    var confirmUpdated = byId("confirmUpdated");
    if (confirmUpdated) {
      // W184：已更新态点「确认」才关弹窗；不自动刷新，页面数字保持
      confirmUpdated.addEventListener("click", function () {
        closeDialogNow();
      });
    }
    var stay = byId("confirmStay");
    if (stay) {
      stay.addEventListener("click", function () {
        show(confirmNode(), false);
        announce("复盘继续运行");
      });
    }
    var leave = byId("confirmClose");
    if (leave) {
      leave.addEventListener("click", function () {
        show(confirmNode(), false);
        // 启动请求还没返回：先记下「用户要终止」，等 /api/run 回包后再按结果处理
        if (state.pending) {
          state.pendingAbort = true;
          text("dlgStateLabel", "正在终止…");
          announce("正在终止并回滚");
          return;
        }
        abortRun();
      });
    }
    var closers = document.querySelectorAll("[data-close-dialog]");
    for (var i = 0; i < closers.length; i += 1) {
      closers[i].addEventListener("click", requestClose);
    }
    var dialog = byId("runDialog");
    if (dialog) {
      // Esc 也走同一条确认路径，不允许绕过
      dialog.addEventListener("cancel", function (event) {
        event.preventDefault();
        requestClose();
      });
    }
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden && state.timer) {
        fetchStatus();
      }
    });
    // 刷新页面时若已有一次运行在跑，直接打开弹窗接着看进度
    fetchStatus().then(function () {
      if (state.running) {
        state.watched = true;
        openDialog();
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})();
