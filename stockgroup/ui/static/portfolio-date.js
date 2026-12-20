/**
 * 首页「持仓情况」按交易日切换（W144）。
 *
 * 功能：
 *   用户在工具条上选一个交易日，前端向只读端点 GET /api/portfolio?date=… 取
 *   当日三个账户的现金、持仓市值、总资产与持仓明细，然后**局部替换**
 *   `#holdingsBody` 里的三块内容——不整页刷新、不改地址栏、不发任何业务写入。
 *   每块标题右侧标出来源：`快照`（当日净值快照）/ `重算`（按流水回放）/
 *   `不可用`（算不出数，三项金额显示破折号，明细写「该日数据不可用」）。
 *
 * 边界：
 *   · 只读：本文件不发 POST，不写库、不写文件；
 *   · 不发业务参数：请求里除 `date` 这个日期本身之外不带任何字段；
 *   · 不用 innerHTML / eval：所有节点用 createElement 拼，文本一律 textContent；
 *   · 失败不弹 alert：在工具条的状态位里写一行人能看懂的原因，并保留原内容。
 *
 * 依据：需求_20261220_首页UI改版 后续口径（开发经理 W144 派工）；
 *      后端只读能力 `stockgroup/ui/sources.py::read_portfolio_on`。
 */

(function () {
  "use strict";

  // 来源 → 徽标（中文三态；页面上不出现英文来源值）
  var BADGES = {
    snapshot: { kind: "ok", text: "快照" },
    replay: { kind: "running", text: "重算" },
    unavailable: { kind: "fail", text: "不可用" }
  };

  // 明细表列头，与服务端渲染逐字一致
  var HEAD = ["代码", "名称", "股数", "成本价", "现价", "市值", "浮盈亏"];
  var NUMERIC_COLS = [2, 3, 4, 5, 6];

  /**
   * 建一个元素。
   *
   * 功能：统一 createElement 写法，可顺手给类名与文本；不碰 innerHTML。
   * 参数：
   *   tag: 标签名。
   *   className: 类名，空串表示不加。
   *   text: 文本内容，undefined 表示不设。
   * 返回：新建的元素。
   * 异常：无。
   * 副作用：无（纯构造）。
   */
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  /**
   * 整数分 → 带千分位的两位小数金额。
   *
   * 功能：全程整数运算，不经浮点累加，避免 199999.99 这类显示误差；
   *       null / 非数字一律返回破折号，绝不用 0 顶替缺数。
   * 参数：
   *   cents: 整数分金额，null 表示该日算不出。
   * 返回：形如 "200,000.00" 的字符串，或 "—"。
   * 异常：无。
   * 副作用：无（纯函数）。
   */
  function money(cents) {
    if (cents === null || cents === undefined || cents === "") {
      return "—";
    }
    var n = Number(cents);
    if (!isFinite(n)) {
      return "—";
    }
    var negative = n < 0;
    var abs = Math.abs(Math.round(n));
    var whole = Math.floor(abs / 100);
    var frac = abs % 100;
    var text = whole.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    if (frac < 10) {
      text += ".0" + frac;
    } else {
      text += "." + frac;
    }
    return negative ? "-" + text : text;
  }

  /**
   * 整数加千分位。
   *
   * 功能：股数一列用；null 返回破折号。
   * 参数：
   *   n: 整数，null 表示无数据。
   * 返回：形如 "3,500" 的字符串，或 "—"。
   * 异常：无。
   * 副作用：无（纯函数）。
   */
  function thousands(n) {
    if (n === null || n === undefined || n === "") {
      return "—";
    }
    var value = Number(n);
    if (!isFinite(value)) {
      return "—";
    }
    return Math.round(value).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  /**
   * 由成本总额与股数反算每股成本（整数分）。
   *
   * 功能：与服务端同一口径——整数除法；股数为 0 或缺失时返回 null。
   * 参数：
   *   row: 明细行。
   * 返回：每股成本（分）或 null。
   * 异常：无。
   * 副作用：无（纯函数）。
   */
  function costPx(row) {
    var qty = Number(row && row.qty);
    var total = Number(row && row.cost_total_cents);
    if (!isFinite(qty) || !isFinite(total) || qty <= 0) {
      return null;
    }
    return Math.floor(total / qty);
  }

  /**
   * 建一张指标卡。
   *
   * 功能：结构对齐服务端的 .metric（标签 / 数值 / 口径脚注）。
   * 参数：
   *   label: 指标名。
   *   cents: 整数分金额，null 显示破折号。
   *   foot: 口径脚注。
   * 返回：div.metric 元素。
   * 异常：无。
   * 副作用：无（纯构造）。
   */
  function metric(label, cents, foot) {
    var box = el("div", "metric");
    box.appendChild(el("div", "metric__label", label));
    var value = el("div", "metric__value");
    var text = money(cents);
    if (text === "—") {
      value.textContent = text;
    } else {
      value.appendChild(el("span", "num", text));
    }
    box.appendChild(value);
    box.appendChild(el("div", "metric__foot", foot));
    return box;
  }

  /**
   * 建一行明细。
   *
   * 功能：7 列与服务端一致；金额列用 is-num，浮盈亏按正负着色。
   * 参数：
   *   row: 明细行。
   * 返回：tr 元素。
   * 异常：无。
   * 副作用：无（纯构造）。
   */
  function detailRow(row) {
    var tr = el("tr", "", null);
    tr.appendChild(el("td", "is-mono", row.code));
    tr.appendChild(el("td", "", row.name));
    tr.appendChild(el("td", "is-num", thousands(row.qty)));
    tr.appendChild(el("td", "is-num", money(costPx(row))));
    tr.appendChild(el("td", "is-num", money(row.last_cents)));
    tr.appendChild(el("td", "is-num", money(row.market_value_cents)));
    var profit = row.profit_cents;
    var cls = "is-num";
    if (profit !== null && profit !== undefined && Number(profit) > 0) {
      cls = "is-num up";
    } else if (profit !== null && profit !== undefined && Number(profit) < 0) {
      cls = "is-num down";
    }
    tr.appendChild(el("td", cls, money(profit)));
    return tr;
  }

  /**
   * 建明细表。
   *
   * 功能：结构对齐服务端 .tablewrap + table.data（含 caption），空明细返回 null。
   * 参数：
   *   rows: 明细行数组。
   * 返回：div.tablewrap 元素，或 null。
   * 异常：无。
   * 副作用：无（纯构造）。
   */
  function detailTable(rows) {
    if (!rows || !rows.length) {
      return null;
    }
    var wrap = el("div", "tablewrap");
    var table = el("table", "data");
    var caption = el("caption", "", "来源：该交易日资产与持仓报表 · 浮盈亏＝市值−成本总额");
    table.appendChild(caption);
    var thead = el("thead");
    var headRow = el("tr");
    HEAD.forEach(function (text, index) {
      headRow.appendChild(el("th", NUMERIC_COLS.indexOf(index) >= 0 ? "is-num" : "", text));
    });
    thead.appendChild(headRow);
    table.appendChild(thead);
    var tbody = el("tbody");
    rows.forEach(function (row) {
      tbody.appendChild(detailRow(row));
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  /**
   * 建一位交易员的「按交易日」块。
   *
   * 功能：标题 + 来源徽标 + 三个指标 + 可选说明 + 明细/空态；
   *       不可用账户三项显示破折号、明细写「该日数据不可用」，绝不显示 0。
   * 参数：
   *   account: 报表 accounts 里的一项。
   *   rows: 该账户明细数组。
   * 返回：article.trader-block 元素。
   * 异常：无。
   * 副作用：无（纯构造）。
   */
  function traderBlock(account, rows) {
    var source = String((account && account.source) || "");
    var usable = source === "snapshot" || source === "replay";
    var article = el("article", "trader-block");
    article.setAttribute("data-account", String((account && account.account_id) || ""));

    var head = el("div", "trader-block__head");
    head.appendChild(el("h3", "trader-block__title", (account && account.trader) || ""));
    var badge = BADGES[source];
    if (badge) {
      head.appendChild(el("span", "badge badge--" + badge.kind, badge.text));
    }
    article.appendChild(head);

    var metrics = el("div", "metrics metrics--trio");
    metrics.appendChild(metric("资产总额", usable ? account.total_asset_cents : null, "现金 + 持仓市值"));
    metrics.appendChild(metric("持仓总额", usable ? account.market_value_cents : null, "Σ 持仓市值（数量×当日收盘价）"));
    metrics.appendChild(metric("现金", usable ? account.cash_cents : null, "账户表现金"));
    article.appendChild(metrics);

    var reason = String((account && account.reason) || "").trim();
    if (reason) {
      var warn = el("p", "trader-block__warn", reason);
      warn.setAttribute("role", "status");
      article.appendChild(warn);
    }

    if (!usable) {
      article.appendChild(el("p", "trader-block__empty", "该日数据不可用"));
    } else {
      var table = detailTable(rows);
      if (table) {
        article.appendChild(table);
      } else {
        article.appendChild(el("p", "trader-block__empty", "空仓"));
      }
    }
    return article;
  }

  /**
   * 把报表渲染成持仓区块。
   *
   * 功能：按账户 id 升序一块一位交易员（与服务端出块顺序一致，切换日期时
   *       块的先后不会跳动），明细按 account_id 分组；没有账户时给一行空态，
   *       不画示例数据。
   * 参数：
   *   payload: /api/portfolio 的返回体。
   * 返回：div.trader-blocks 元素。
   * 异常：无。
   * 副作用：无（纯构造）。
   */
  function tradersBox(payload) {
    var box = el("div", "trader-blocks");
    var accounts = ((payload && payload.accounts) || []).slice().sort(function (a, b) {
      return String(a && a.account_id) < String(b && b.account_id) ? -1 : 1;
    });
    if (!accounts.length) {
      var empty = el("div", "empty-state");
      empty.appendChild(el("div", "empty-state__title", "数据未接入 · 持仓为空"));
      empty.appendChild(el("p", "empty-state__body", "该交易日的资产与持仓报表没有账户行，按空态呈现。"));
      box.appendChild(empty);
      return box;
    }
    var grouped = {};
    ((payload && payload.holdings) || []).forEach(function (row) {
      var key = String(row && row.account_id);
      if (!grouped[key]) {
        grouped[key] = [];
      }
      grouped[key].push(row);
    });
    accounts.forEach(function (account) {
      var key = String(account && account.account_id);
      box.appendChild(traderBlock(account, grouped[key] || []));
    });
    return box;
  }

  /**
   * 局部替换 #holdingsBody 的内容。
   *
   * 功能：先清空再挂新节点（不用 innerHTML），切换后把焦点留在下拉上。
   * 参数：
   *   host: #holdingsBody 元素。
   *   payload: 报表返回体。
   * 返回：无。
   * 异常：无。
   * 副作用：改动页面节点。
   */
  function renderInto(host, payload) {
    while (host.firstChild) {
      host.removeChild(host.firstChild);
    }
    host.appendChild(tradersBox(payload));
  }

  /**
   * 更新工具条状态位。
   *
   * 功能：成功/失败都只写一行文字；失败时加 is-error 类以便配色，并保留原内容。
   * 参数：
   *   status: #dateStatus 元素（可能为 null）。
   *   text: 一行说明，空串表示清空。
   *   isError: 是否为错误态。
   * 返回：无。
   * 异常：无。
   * 副作用：改动页面节点属性与文本。
   */
  function setStatus(status, text, isError) {
    if (!status) {
      return;
    }
    status.textContent = text || "";
    status.className = isError ? "date-filter__status is-error" : "date-filter__status";
  }

  /**
   * 取某交易日的资产与持仓并替换页面内容。
   *
   * 功能：唯一一处网络请求——GET /api/portfolio?date=…；请求期间禁用下拉并
   *       在状态位写「正在读取」，成功替换内容并更新区块说明，失败写一行原因
   *       并把下拉回退到切换前的值（页面继续显示旧数据，不给假数据）。
   * 参数：
   *   select: #dateFilter 元素。
   *   host: #holdingsBody 元素。
   *   status: #dateStatus 元素。
   *   requested: 目标交易日（YYYY-MM-DD）。
   *   onSettled: 结束回调（用于恢复下拉可用）。
   * 返回：无（异步）。
   * 异常：网络错误被 catch，转成一行可读原因；不弹 alert。
   * 副作用：发一次只读 GET，改动页面节点。
   */
  function loadDate(select, host, status, requested, onSettled) {
    var previous = select.getAttribute("data-current") || "";
    select.disabled = true;
    host.setAttribute("aria-busy", "true");
    setStatus(status, "正在读取 " + requested + " 的资产与持仓…", false);

    fetch("/api/portfolio?date=" + encodeURIComponent(requested), {
      method: "GET",
      headers: { Accept: "application/json" }
    })
      .then(function (response) {
        return response.text().then(function (text) {
          var body = null;
          try {
            body = JSON.parse(text);
          } catch (err) {
            body = null;
          }
          if (!response.ok || !body || body.ok !== true) {
            var reason = (body && body.error) || ("HTTP " + response.status);
            throw new Error(reason);
          }
          return body;
        });
      })
      .then(function (body) {
        renderInto(host, body);
        select.setAttribute("data-current", requested);
        var note = document.querySelector('[aria-labelledby="holdings"] .section__note');
        if (note) {
          note.textContent = "所选交易日 " + (body.date || requested);
        }
        setStatus(status, "已显示 " + (body.date || requested) + " 的资产与持仓", false);
      })
      .catch(function (err) {
        select.value = previous;
        setStatus(status, "读取 " + requested + " 失败：" + err.message + "（页面仍是上一次的数据）", true);
      })
      .then(function () {
        host.setAttribute("aria-busy", "false");
        select.disabled = false;
        onSettled();
      });
  }

  /**
   * 绑定交易日下拉（首页才有这个控件）。
   *
   * 功能：找不到控件就直接返回（其余两页无需本脚本行为）；绑定 change 即取数替换。
   * 参数：无。
   * 返回：无。
   * 异常：无。
   * 副作用：绑定事件监听。
   */
  function bind() {
    var select = document.getElementById("dateFilter");
    var host = document.getElementById("holdingsBody");
    var status = document.getElementById("dateStatus");
    if (!select || !host) {
      return;
    }
    select.setAttribute("data-current", select.value || "");
    select.addEventListener("change", function () {
      var requested = select.value;
      if (!requested || requested === select.getAttribute("data-current")) {
        return;
      }
      loadDate(select, host, status, requested, function () {});
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})();
