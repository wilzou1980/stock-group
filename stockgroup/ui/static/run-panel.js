/* ============================================================================
   stockgroup 看板 · 启动复盘弹窗（视图层唯一前端脚本）
   ----------------------------------------------------------------------------
   职责：把首页「启动复盘」按钮接到真实写入口 `POST /api/run`，
         并在弹窗里轮询只读端点 `GET /api/run-status` 展示七阶段进度。
   边界（宪章 v1.2 第五条）：
     · 不引框架、不引第三方库、无构建步骤、纯原生 JS；
     · 只管视图：不发任何业务参数，不直接写库（落库由 CLI 子进程按 --commit 完成）、不删锁、不自动重跑；
     · 所有显示文字来自服务端响应（响应体字段或错误原文），不编造数字；
     · 轮询间隔 1 秒，页面隐藏（visibilitychange）时暂停、回来立即续上；
     · 弹窗关闭不影响已起的 CLI 子进程（重开页面仍按 run_progress.json 显示）。
   ========================================================================== */
(function () {
  "use strict";

  var POLL_MS = 1000;
  var STAGE_TOTAL = 7;
  // 启动请求受理后，进度文件可能还没落盘；这段宽限期内继续轮询而不是判「未运行」
  var START_GRACE_MS = 15000;

  // 阶段状态枚举（逐字取 cli-contracts.md §9.1）
  var BADGE_CLASS = {
    PENDING: "badge--pending",
    RUNNING: "badge--running",
    OK: "badge--ok",
    FAIL: "badge--fail",
    SKIP: "badge--skip"
  };
  var BADGE_LABEL = {
    PENDING: "待运行",
    RUNNING: "进行中",
    OK: "完成",
    FAIL: "失败",
    // SKIP 只表示「按参数本就不该跑」；文案逐字取契约 §9.1 与设计方案 §3A
    SKIP: "已跳过（未要求发信）"
  };
  var OVERALL_LABEL = {
    NOT_STARTED: "未运行",
    RUNNING: "运行中",
    STALLED: "疑似中断",
    SUCCESS: "已完成",
    FAILED: "失败",
    MALFORMED: "进度文件异常"
  };

  // 阶段说明（按阶段名查表，查不到就不显示；不是契约字段，不含任何数字承诺）
  var STEP_DESC = {
    "采集行情": "拉取当日全池行情与前复权日 K",
    "数据门禁": "派生层断言与价对账 mismatch/gaps",
    "选股": "全池分档与观察名单",
    "交易员决策": "各账户当日买卖决策",
    "全轮校验": "平衡等式与漏斗闭合",
    "报告": "渲染简报与附件指纹",
    "邮件": "未要求发信时跳过"
  };

  var state = {
    pollTimer: 0,
    launching: false,   // POST /api/run 尚未返回
    graceUntil: 0,      // 202 受理后的轮询宽限期（毫秒时间戳）
    reject: null,       // 最近一次启动被拒：{status, reason}
    completed: null,    // 最近一次启动被受理为「该交易日已完成，未重跑」：{date, reason}
    lastOverall: ""     // 上一次应用的整体状态（用于读屏播报只在状态变化时响）
  };

  // ---------- DOM 小工具 ----------

  function $(id) {
    return document.getElementById(id);
  }

  function show(el, visible) {
    if (!el) { return; }
    if (visible) {
      el.removeAttribute("hidden");
    } else {
      el.setAttribute("hidden", "");
    }
  }

  function clear(el) {
    while (el && el.firstChild) {
      el.removeChild(el.firstChild);
    }
  }

  function mk(tag, cls, text) {
    var el = document.createElement(tag);
    if (cls) { el.className = cls; }
    if (text !== undefined && text !== null) { el.textContent = String(text); }
    return el;
  }

  function isStarting() {
    return state.launching || (state.graceUntil > 0 && Date.now() < state.graceUntil);
  }

  // ---------- 渲染 ----------

  function renderNotice(kind, title, body) {
    var box = $("runNotice");
    if (!box) { return; }
    if (!kind) {
      show(box, false);
      return;
    }
    // kind: "idle" 中性 / "info" 蓝 / "warn" 琥珀（对应 app.css 的 run-notice--*）
    box.className = "run-notice run-notice--" + kind;
    $("runNoticeTitle").textContent = title || "";
    $("runNoticeBody").textContent = body || "";
    show(box, true);
  }

  function renderProgress(prog) {
    var wrap = $("progressWrap");
    if (!wrap) { return; }
    show(wrap, true);
    var stages = (prog && Array.isArray(prog.stages)) ? prog.stages : [];
    var done = 0;
    var hasFail = false;
    var overall = prog ? String(prog.overall_status || "") : "";
    var i;
    for (i = 0; i < stages.length; i += 1) {
      var st = String(stages[i].status || "PENDING");
      if (st === "OK" || st === "SKIP") { done += 1; }
      if (st === "FAIL") { hasFail = true; }
    }
    var pct = Math.round(done / STAGE_TOTAL * 100);
    $("progressText").textContent = "整体进度 " + done + " / " + STAGE_TOTAL;
    $("progressPct").textContent = pct + "%";
    var bar = $("progressBar");
    bar.setAttribute("aria-valuemax", String(STAGE_TOTAL));
    bar.setAttribute("aria-valuenow", String(done));
    var fill = $("progressFill");
    fill.style.width = pct + "%";
    var fillCls = "progress__bar";
    if (overall === "SUCCESS") {
      fillCls += " progress__bar--done";
    } else if (overall === "FAILED" || overall === "STALLED" || hasFail) {
      fillCls += " progress__bar--fail";
    }
    fill.className = fillCls;
  }

  function renderSteps(prog) {
    var list = $("stepList");
    if (!list) { return; }
    clear(list);
    var stages = (prog && Array.isArray(prog.stages)) ? prog.stages : [];
    var i;
    for (i = 0; i < stages.length; i += 1) {
      var s = stages[i] || {};
      var st = String(s.status || "PENDING");
      var rowCls = "step";
      if (st === "RUNNING") { rowCls += " step--active"; }
      if (st === "FAIL") { rowCls += " step--fail"; }
      if (st === "SKIP") { rowCls += " step--skip"; }
      var row = mk("div", rowCls);
      row.setAttribute("role", "listitem");
      row.appendChild(mk("span", "step__idx", (i + 1 < 10 ? "0" : "") + (i + 1)));

      var main = mk("div", "step__main");
      main.appendChild(mk("div", "step__name", s.name || ("阶段 " + (i + 1))));
      var desc = STEP_DESC[s.name];
      if (desc) { main.appendChild(mk("div", "step__desc", desc)); }
      row.appendChild(main);

      var meta = mk("div", "step__meta");
      meta.appendChild(mk("span", "badge " + (BADGE_CLASS[st] || "badge--none"),
        BADGE_LABEL[st] || st));
      var elapsed = s.elapsed_sec;
      meta.appendChild(mk("span", "step__time",
        (elapsed === null || elapsed === undefined) ? "—" : Number(elapsed).toFixed(1) + "s"));
      if (s.message) { meta.appendChild(mk("div", "step__msg", s.message)); }
      row.appendChild(meta);
      list.appendChild(row);
    }
  }

  function renderError(prog, overall) {
    var box = $("runError");
    if (!box) { return; }
    var err = prog && prog.error;
    if (err && typeof err === "object" && !Array.isArray(err)) {
      // 错误原文照显示，不改写、不吞掉
      // exit_code 只信进度文件；文件没给就不括注，不自行推算（契约 §9.1）
      var exitCode = prog.exit_code;
      var codeNote = (typeof exitCode === "number") ? "（exit_code=" + exitCode + "）" : "";
      $("runErrorTitle").textContent =
        "失败于「" + String(err.stage || "") + "」" + codeNote;
      $("runErrorText").textContent =
        "code = " + String(err.code || "") + "\nmessage = " + String(err.message || "");
      show(box, true);
      return;
    }
    if (overall === "MALFORMED") {
      $("runErrorTitle").textContent = "进度文件无法解析";
      $("runErrorText").textContent = "data/outputs/<跑批日>/run_progress.json 不是合法 JSON，无法读取进度。";
      show(box, true);
      return;
    }
    show(box, false);
  }

  // 失败所属的阶段序号（1 起），阶段名不在 stages 里时返回 0（不显示序号）
  function stageIndex(prog, name) {
    var stages = (prog && Array.isArray(prog.stages)) ? prog.stages : [];
    var i;
    for (i = 0; i < stages.length; i += 1) {
      if (stages[i] && String(stages[i].name || "") === String(name)) {
        return i + 1;
      }
    }
    return 0;
  }

  // 完成态标题：只从进度文件的 finished_at 取 hh:mm:ss，解析不了就只写「已完成」
  function successLabel(prog) {
    var finished = (prog && typeof prog.finished_at === "string") ? prog.finished_at : "";
    var m = /(?:^|[^0-9])(\d{2}:\d{2}:\d{2})/.exec(finished);
    return m ? ("已完成 " + m[1]) : "已完成";
  }

  function renderSource(status) {
    var note = $("sourceNote");
    if (!note) { return; }
    note.textContent =
      "进度数据来源：data/outputs/" + String(status.run_date_compact || "") +
      "/run_progress.json（跑批日 " + String(status.run_date || "—") +
      "）。本弹窗每 " + (POLL_MS / 1000) +
      " 秒只读该文件，不读 SQLite、不写不删任何文件。数据日 " +
      String(status.as_of || "—") + "（来源 " + String(status.as_of_source || "—") + "）。";
  }

  // 打开弹窗后、首个 /api/run-status 响应回来之前（实测约 1 秒）的过渡态：
  // 弹窗不能是空白，也不能先冒充「未运行」；如实说正在读取。
  function renderLoading() {
    var label = $("dlgStateLabel");
    if (label) { label.textContent = "读取中"; }
    show($("progressWrap"), false);
    clear($("stepList"));
    show($("runError"), false);
    show($("runLoading"), true);
    renderNotice(null);
  }

  // 给读屏软件的事态播报（视觉隐藏，不重复朗读步骤列表）
  function announce(text) {
    var el = $("runAnnounce");
    if (el) { el.textContent = String(text || ""); }
  }

  // 把 /api/run-status 的整包结果画到弹窗里（适配全部状态）
  function applyStatus(status) {
    if (!status || typeof status !== "object") { return; }
    var overall = String(status.overall_status || "NOT_STARTED");
    var prog = status.progress || null;
    var starting = isStarting();
    var wasOverall = state.lastOverall;
    state.lastOverall = overall;

    var label = $("dlgStateLabel");
    if (label) {
      if (starting && overall === "NOT_STARTED") {
        label.textContent = "正在启动";
      } else if (overall === "SUCCESS") {
        label.textContent = successLabel(prog);
      } else {
        label.textContent = OVERALL_LABEL[overall] || overall;
      }
    }
    renderSource(status);
    renderError(prog, overall);

    if (overall === "NOT_STARTED") {
      show($("progressWrap"), false);
      clear($("stepList"));
      if (starting) {
        show($("runLoading"), true);
        renderNotice("idle", "正在启动复盘",
          "启动请求已受理，等待进度文件 data/outputs/" +
          String(status.run_date_compact || "") + "/run_progress.json 出现…");
      } else if (state.reject) {
        show($("runLoading"), false);
        renderNotice("warn", "启动请求未成功（HTTP " + state.reject.status + "）",
          state.reject.reason);
      } else if (state.completed) {
        show($("runLoading"), false);
        renderNotice("info", "该交易日已完成，未重跑", state.completed.reason || "");
      } else {
        show($("runLoading"), false);
        renderNotice("idle", "未运行",
          "当日进度文件不存在，尚未启动复盘。点击「启动复盘」开始。");
      }
    } else {
      show($("runLoading"), false);
      if (overall === "STALLED") {
        renderNotice("info", "疑似中断（超 30 分钟无更新）",
          "overall_status=RUNNING 且 updated_at 距今 > 1800 秒。请到终端查看，本弹窗不改文件、不删锁、不自动重跑。");
      } else if (overall === "FAILED" && prog && prog.error && prog.error.code === "data_missing") {
        var st = String((prog.error && prog.error.stage) || "数据门禁");
        var stIdx = stageIndex(prog, st);
        renderNotice("warn",
          (stIdx > 0 ? "阶段 " + stIdx + " " : "") + "「" + st + "」失败 · 派生层未就绪，请先让数据整理员出数",
          "error.code = data_missing：采集到的行情与本仓库派生层不是同一份数据；当日 data_hub 未产出。这不是程序故障，重跑采集无用。");
      } else if (state.completed) {
        renderNotice("info", "该交易日已完成，未重跑",
          state.completed.reason || "");
      } else {
        renderNotice(null);
      }
      renderProgress(prog);
      renderSteps(prog);
    }

    if (overall !== wasOverall) {
      if (overall === "SUCCESS") { announce("复盘完成"); }
      else if (overall === "FAILED") {
        announce("复盘失败于「" + String((prog && prog.error && prog.error.stage) || "未知阶段") + "」");
      } else if (overall === "STALLED") { announce("疑似中断，超过 30 分钟无更新"); }
      else if (overall === "RUNNING") { announce("复盘运行中"); }
      else if (overall === "NOT_STARTED" && !starting) { announce("复盘未运行"); }
    }

    // 按钮状态
    var launchInDlg = $("launchInDlg");
    var viewResult = $("viewResultBtn");
    var pageLaunch = $("launchBtn");
    if (launchInDlg) { show(launchInDlg, overall === "NOT_STARTED" && !starting); }
    if (viewResult) { show(viewResult, overall === "SUCCESS"); }
    if (pageLaunch) {
      // 已到终态（SUCCESS/FAILED）就立刻解除禁用，不等启动宽限期结束
      pageLaunch.disabled = (overall === "RUNNING" || overall === "STALLED"
        || state.launching || (starting && overall === "NOT_STARTED"));
    }
    // RUNNING / STALLED 继续每秒只读轮询（中断后若恢复可自动续上）；
    // 受理宽限期内进度文件还没出现时也继续等；终态一律停止轮询。
    if (overall === "RUNNING" || overall === "STALLED"
      || (starting && overall === "NOT_STARTED")) {
      scheduleNextPoll();
    } else {
      stopPolling();
    }
  }

  // ---------- 轮询 ----------

  function stopPolling() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = 0;
    }
  }

  function scheduleNextPoll() {
    stopPolling();
    if (document.hidden) { return; }   // 页面不可见时暂停，回来再续
    state.pollTimer = setTimeout(function () {
      state.pollTimer = 0;
      poll();
    }, POLL_MS);
  }

  function fetchStatus() {
    return fetch("/api/run-status", { cache: "no-store", credentials: "same-origin" })
      .then(function (resp) {
        if (!resp.ok) {
          throw new Error("HTTP " + resp.status + " " + resp.statusText);
        }
        return resp.json();
      });
  }

  function renderFetchError(err) {
    show($("runLoading"), false);
    var box = $("runError");
    if (!box) { return; }
    $("runErrorTitle").textContent = "读取进度失败";
    $("runErrorText").textContent = "GET /api/run-status 未成功：" +
      String(err && err.message ? err.message : err);
    show(box, true);
    // 服务暂时不可达时继续按秒重试，恢复后自动续上
    if (isStarting()) { scheduleNextPoll(); }
  }

  function poll() {
    if (state.launching) {
      scheduleNextPoll();
      return;
    }
    fetchStatus().then(function (status) {
      applyStatus(status);
    }).catch(function (err) {
      renderFetchError(err);
    });
  }

  // ---------- 启动 ----------

  function startRun() {
    if (state.launching || isStarting()) { return; }
    state.launching = true;
    state.reject = null;
    state.completed = null;
    state.graceUntil = 0;

    var label = $("dlgStateLabel");
    if (label) { label.textContent = "正在启动"; }
    show($("progressWrap"), false);
    clear($("stepList"));
    show($("runError"), false);
    show($("runLoading"), true);
    renderNotice("idle", "正在启动复盘", "正在发送启动请求 POST /api/run…");
    var launchInDlg = $("launchInDlg");
    if (launchInDlg) { launchInDlg.disabled = true; }

    fetch("/api/run", {
      method: "POST",
      cache: "no-store",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: "{}"
    }).then(function (resp) {
      return resp.json().then(function (data) {
        return { status: resp.status, data: data };
      }).catch(function () {
        return { status: resp.status, data: null };
      });
    }).then(function (result) {
      state.launching = false;
      if (launchInDlg) { launchInDlg.disabled = false; }
      var data = result.data || {};
      if (result.status === 202 && data.started === true) {
        // 受理：进入宽限期，按 1 秒轮询真实进度文件
        state.graceUntil = Date.now() + START_GRACE_MS;
        state.completed = null;
        poll();
        return;
      }
      if (result.status === 200 && data.completed === true) {
        // 该交易日已完成（CLI 遇 skip flag 退出，进度文件确认为 SUCCESS）：
        // 不是启动失败，如实显示已完成、不重跑，并继续读取真实进度。
        state.completed = { date: data.date, reason: data.reason || "" };
        state.reject = null;
        state.graceUntil = 0;
        poll();
        return;
      }
      // 被拒（409/500 等）：把服务端 reason 原文摆出来，不伪装成流水线失败
      var reason = typeof data.reason === "string" && data.reason
        ? data.reason
        : ("HTTP " + result.status + "：" + (data && data.error ? String(data.error) : "响应无法解析"));
      state.reject = { status: result.status, reason: reason };
      state.graceUntil = 0;
      // 刷新一次真实进度状态：若确有他人在跑则显示运行中，否则显示未运行 + 拒绝原因
      poll();
    }).catch(function (err) {
      state.launching = false;
      state.graceUntil = 0;
      if (launchInDlg) { launchInDlg.disabled = false; }
      show($("runLoading"), false);
      state.reject = { status: 0, reason: "POST /api/run 未成功：" +
        String(err && err.message ? err.message : err) };
      renderNotice("warn", "启动请求失败", state.reject.reason);
    });
  }

  // ---------- 弹窗 ----------

  function openDialog() {
    var dlg = $("runDialog");
    if (!dlg) { return; }
    if (typeof dlg.showModal === "function") {
      if (!dlg.open) { dlg.showModal(); }
    } else {
      dlg.setAttribute("open", "");
    }
  }

  function closeDialog() {
    var dlg = $("runDialog");
    if (!dlg) { return; }
    if (typeof dlg.close === "function" && dlg.open) { dlg.close(); }
    else { dlg.removeAttribute("open"); }
    stopPolling();
  }

  function init() {
    var dlg = $("runDialog");
    if (!dlg) { return; }
    var pageLaunch = $("launchBtn");
    if (pageLaunch) {
      pageLaunch.addEventListener("click", function () {
        if (pageLaunch.disabled) { return; }
        openDialog();
        renderLoading();
        poll();
      });
    }
    var launchInDlg = $("launchInDlg");
    if (launchInDlg) {
      launchInDlg.addEventListener("click", startRun);
    }
    var viewResult = $("viewResultBtn");
    if (viewResult) {
      viewResult.addEventListener("click", function () {
        closeDialog();
        // 结果在服务端首页渲染里，SUCCESS 后刷新页面才能呈现新的持仓/曲线
        window.location.reload();
      });
    }
    var closers = dlg.querySelectorAll("[data-close-dialog]");
    var i;
    for (i = 0; i < closers.length; i += 1) {
      closers[i].addEventListener("click", closeDialog);
    }
    dlg.addEventListener("close", stopPolling);
    dlg.addEventListener("cancel", stopPolling);

    // 页面加载时取一次真实状态：RUNNING/STALLED 时禁用页面的启动按钮
    fetchStatus().then(function (status) {
      var overall = String(status.overall_status || "NOT_STARTED");
      if (pageLaunch) {
        pageLaunch.disabled = (overall === "RUNNING" || overall === "STALLED");
      }
    }).catch(function () {
      // 初始化取状态失败不打断页面；点按钮时还会再请求并显示错误原文
    });

    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        stopPolling();
      } else if (dlg.open) {
        poll();
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
