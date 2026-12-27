"""`k1` 命令的八条判据实现（关卡 1 数据入库自证）。

功能：
    逐条实现 `docs/运维/替换顺序表_20261208.md` §3.1 的 K1-1~K1-8，输出
    `PASS`/`WARN`/`FAIL` 三态。**判据阈值与编号逐字取自该文档**，本模块不
    自行放宽、不合并、不增删条目——判据文档是开发经理的文件（团队协作规范
    C-01），发现口径问题只能写进回执交派工方裁定。

    八条的分工是刻意的：
    - **结构类**（K1-1/K1-2/K1-3/K1-4/K1-5）判「行数与日期集合对不对」；
    - **漂移类**（K1-6）判「写死的历史锚点还可靠不可靠」；
    - **性能类**（K1-7）判「上限有没有被突破」；
    - **取值类**（K1-8）判「行数对、内容错」——这是唯一能抓住「600519 的
      640 行 close 全改成 1 分」那类变异的判据，故必须抽样逐根比。

    三态语义：`PASS` 全部达标；`WARN` 达标但余量在收窄（只有 K1-6 会出，
    必须写进判定但不构成失败）；`FAIL` 不达标。

参数：无。
返回：无。
异常：见各函数。
副作用：只读目标库与源目录；K1-5 在临时库上真跑两次灌库（不碰生产库）。

依据：`docs/运维/替换顺序表_20261208.md` §3.1 判据表、§3.1.1 判定口径、§3.1.2 反例自检。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from stockgroup.cli import k1_source as src

if TYPE_CHECKING:  # 类型检查期才需要，运行时零开销
    from pathlib import Path

    from stockgroup.cli.k1_ingest import IngestProbe
    from stockgroup.cli.k1_source import SourceIndex

# ---- 三态字面量。WARN 独立成态：它不是失败，但必须出现在判定里 ----
STATE_PASS = "PASS"
STATE_WARN = "WARN"
STATE_FAIL = "FAIL"

# ---- 判据阈值（逐字取自 §3.1 表，不是某次实测的基线） ----
# K1-7：耗时上限秒数与库体积上限 MB
MAX_INGEST_SEC = 180.0
MAX_DB_MB = 500.0

# K1-6：历史锚点日、锚点行数、窗口容量与告警余量
ANCHOR_DAY = "2026-12-04"
ANCHOR_ROWS = 4602
ANCHOR_CAPACITY = 636
ANCHOR_WARN_MARGIN = 60

# K1-8：固定种子与抽样规模；停牌股与四只固定例外强制入样
SAMPLE_SEED = 20261209
SAMPLE_SIZE = 20
SAMPLE_FORCED = ("002731",)
SAMPLE_EXCEPTIONS = ("002717", "301139", "603213", "603778")

# K1-8 五列名称，顺序与 CSV 的 open/high/low/close/vol 一致
BAR_FIELDS: tuple[str, ...] = (
    "open_cents",
    "high_cents",
    "low_cents",
    "close_cents",
    "vol",
)

# 四个全库值哨兵：SQL 里写死，与判据表 §3.1 的四条逐字对应
SENTINEL_SQL: tuple[tuple[str, str], ...] = (
    ("high_lt_low", "SELECT COUNT(*) FROM bar WHERE high_cents < low_cents"),
    ("close_not_positive", "SELECT COUNT(*) FROM bar WHERE close_cents <= 0"),
    (
        "high_lt_max_open_close",
        (
            "SELECT COUNT(*) FROM bar WHERE high_cents < "
            "(CASE WHEN open_cents > close_cents THEN open_cents ELSE close_cents END)"
        ),
    ),
    (
        "low_gt_min_open_close",
        (
            "SELECT COUNT(*) FROM bar WHERE low_cents > "
            "(CASE WHEN open_cents < close_cents THEN open_cents ELSE close_cents END)"
        ),
    ),
)

# 消息里最多列几只/几天，避免一条 FAIL 把屏幕刷满；总数另用 detail 给出
_MESSAGE_LIMIT = 8


@dataclass
class K1Result:
    """一条判据的结果。

    功能：
        承载判据编号、三态、一行中文结论与机器可读明细。明细用自由字典：
        K1-1 是逐只差异、K1-8 是抽样名单与哨兵行数，硬套统一键会把信息压掉。

    参数：
        label: 判据编号，如 `K1-1`。
        name: 判据短名，如 `per_code_rows_and_days`。
        state: 三态之一。
        message: 一行中文结论，含实测值与判线。
        detail: 机器可读明细。

    返回：无。
    异常：无。
    副作用：无。
    """

    label: str
    name: str
    state: str
    message: str
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        """是否处于 `FAIL` 态。

        功能：
            退出码只看这一位：`WARN` 不构成失败（§3.1.1「WARN 不构成 FAIL，
            但必须写进判定」）。

        参数：无。
        返回：布尔值。
        异常：无。
        副作用：无。
        """
        return self.state == STATE_FAIL


def _result(
    label: str, name: str, bad: int, message: str, detail: dict[str, Any]
) -> K1Result:
    """按「违规计数是否为 0」给出 PASS 或 FAIL。

    功能：
        七条判据都是「违规数 = 0 才达标」的同构形状，抽出来避免八处各写一遍
        同义的比较（口径分叉正是这类判据最容易出错的地方）。

    参数：
        label: 判据编号。
        name: 判据短名。
        bad: 违规计数；`0` 为达标。
        message: 一行结论，无论三态都要有实测值。
        detail: 机器可读明细。

    返回：
        三态的判据结果。

    异常：无。
    副作用：无（纯函数）。
    """
    state = STATE_PASS if bad == 0 else STATE_FAIL
    return K1Result(label=label, name=name, state=state, message=message, detail=detail)


def _join(items: list[str]) -> str:
    """把若干条目标拼成一行，超出上限只列前几条并给总数。

    功能：
        FAIL 时说清「错在哪几处」才有用；但若错 4,612 处，全列出来既刷屏又
        掩盖第一条。故截断到 `_MESSAGE_LIMIT` 条并注明总数。

    参数：
        items: 待拼接的条目描述。

    返回：
        一行文本，空列表时给 `无`。

    异常：无。
    副作用：无（纯函数）。
    """
    if not items:
        return "无"
    head = "、".join(items[:_MESSAGE_LIMIT])
    if len(items) <= _MESSAGE_LIMIT:
        return head
    return f"{head} 等 {len(items)} 处"


def _per_code_diff(
    index: SourceIndex,
    db_rows: dict[tuple[str, str], int],
    db_days: dict[tuple[str, str], frozenset[int]],
) -> list[dict[str, Any]]:
    """逐只比对源与库的行数、交易日集合，只返回不一致的那些。

    功能：
        K1-1 的核心：①行数相等；②交易日集合双向相等（源独有、库独有各算）。
        只比行数会放过「同只换日」（把 `2026-12-08` 改成周六 `2026-12-06`，
        行数不变）——这是 W102 实测放过的变异，故日期集合必须比。

    参数：
        index: 源侧索引。
        db_rows: `(kind, code)` → 库内行数。
        db_days: `(kind, code)` → 库内日期 id 集合。

    返回：
        不一致明细列表，每项含 kind/code/两侧行数/两侧独有日期。

    异常：无。
    副作用：无（纯函数）。
    """
    diffs: list[dict[str, Any]] = []
    for key in sorted(set(index.row_counts) | set(db_rows)):
        src_rows = index.row_counts.get(key, 0)
        got_rows = db_rows.get(key, 0)
        want_days = index.date_ids.get(key, frozenset())
        have_days = db_days.get(key, frozenset())
        if src_rows == got_rows and want_days == have_days:
            continue
        diffs.append(
            {
                "kind": key[0],
                "code": key[1],
                "source_rows": src_rows,
                "db_rows": got_rows,
                "source_only_days": index.decode(want_days - have_days),
                "db_only_days": index.decode(have_days - want_days),
            }
        )
    return diffs


def check_per_code(
    index: SourceIndex,
    db_rows: dict[tuple[str, str], int],
    db_days: dict[tuple[str, str], frozenset[int]],
) -> K1Result:
    """K1-1：逐只双向比对行数与交易日集合。

    功能：
        不一致只数必须为 0。三条计数分别给出：行数不等的只数、源独有日期的
        只数、库独有日期的只数——三者成因不同（源比库新 / 库比源旧 / 窗口
        滑出），混成一个数字会让排查失去方向。

    参数：
        index: 源侧索引。
        db_rows: 库内行数。
        db_days: 库内日期集合。

    返回：
        K1-1 判据结果。

    异常：无。
    副作用：无（纯计算）。
    """
    diffs = _per_code_diff(index, db_rows, db_days)
    row_bad = sum(1 for item in diffs if item["source_rows"] != item["db_rows"])
    src_only = sum(1 for item in diffs if item["source_only_days"])
    db_only = sum(1 for item in diffs if item["db_only_days"])
    samples = [
        f"{item['kind']}/{item['code']}(源{item['source_rows']}库{item['db_rows']}"
        f"{'，源独有' + ','.join(item['source_only_days']) if item['source_only_days'] else ''}"
        f"{'，库独有' + ','.join(item['db_only_days']) if item['db_only_days'] else ''})"
        for item in diffs
    ]
    message = (
        f"不一致 {len(diffs)} 只 = 0（行数不等 {row_bad} 只、"
        f"源独有日期 {src_only} 只、库独有日期 {db_only} 只）"
    )
    if diffs:
        message = f"{message}；例：{_join(samples)}"
    return _result(
        "K1-1",
        "per_code_rows_and_days",
        len(diffs),
        message,
        {
            "mismatched": len(diffs),
            "row_mismatched": row_bad,
            "source_only": src_only,
            "db_only": db_only,
            "examples": diffs[:_MESSAGE_LIMIT],
        },
    )


def check_total_rows(index: SourceIndex, db_total: int) -> K1Result:
    """K1-2：总量比对，`COUNT(*) FROM bar` 必须等于源侧行数合计。

    功能：
        与 K1-1 同源但独立算一遍，防逐只比对本身有漏（例如漏扫了某个类别
        目录）。差值直接给出，正数＝库多、负数＝库少。

    参数：
        index: 源侧索引。
        db_total: 库内 `bar` 总行数。

    返回：
        K1-2 判据结果。

    异常：无。
    副作用：无（纯计算）。
    """
    expected = index.total_rows
    delta = db_total - expected
    return _result(
        "K1-2",
        "total_rows",
        abs(delta),
        f"库 {db_total} − 源 {expected} = {delta}，差值 = 0",
        {"db_total": db_total, "source_total": expected, "delta": delta},
    )


def check_unique(conn: sqlite3.Connection, db_total: int) -> K1Result:
    """K1-3：唯一性，`(code, kind, trade_date)` 重复组数必须为 0。

    功能：
        只描述数据内部自洽，不含任何随时间变的绝对值。除了重复组数，还核对
        「去重后行数 == 总行数」——两者同源但路径不同，一起看能发现索引被人
        删掉后又灌了一遍这类事故。

    参数：
        conn: 只读连接。
        db_total: 库内 `bar` 总行数（与去重行数比对用）。

    返回：
        K1-3 判据结果。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    dup_groups = int(
        conn.execute(
            "SELECT COUNT(*) FROM ("
            "SELECT code, kind, trade_date FROM bar "
            "GROUP BY code, kind, trade_date HAVING COUNT(*) > 1)"
        ).fetchone()[0]
    )
    distinct_rows = int(
        conn.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT code, kind, trade_date FROM bar)"
        ).fetchone()[0]
    )
    bad = dup_groups + (db_total - distinct_rows)
    return _result(
        "K1-3",
        "unique_key",
        bad,
        f"重复组 {dup_groups} = 0；去重行 {distinct_rows}、总行 {db_total}",
        {
            "duplicate_groups": dup_groups,
            "distinct_rows": distinct_rows,
            "db_total": db_total,
        },
    )


def check_day_coverage(index: SourceIndex, db_day_ids: frozenset[int]) -> K1Result:
    """K1-4：交易日覆盖双向比对。

    功能：
        `DISTINCT trade_date` 集合必须与源 CSV 出现过的全部日期集合等价，
        **缺失 = 0 且多余 = 0**。只判缺失会放过「12-08 改 12-06」那类变异
        （§3.1 表已注明 2026-12-14 补「多余 = 0」）。

    参数：
        index: 源侧索引。
        db_day_ids: 库内 `DISTINCT trade_date` 对应的日期 id 集合。

    返回：
        K1-4 判据结果。

    异常：无。
    副作用：无（纯计算）。
    """
    missing = index.source_ids - db_day_ids
    extra = db_day_ids - index.source_ids
    return _result(
        "K1-4",
        "day_coverage",
        len(missing) + len(extra),
        f"缺失 {len(missing)} = 0、多余 {len(extra)} = 0"
        f"（源 {len(index.source_ids)} 日、库 {len(db_day_ids)} 日）",
        {
            "missing": index.decode(missing),
            "extra": index.decode(extra),
            "source_days": len(index.source_ids),
            "db_days": len(db_day_ids),
        },
    )


def check_anchor(conn: sqlite3.Connection, index: SourceIndex) -> K1Result:
    """K1-6：历史锚点与失效余量。

    功能：
        锚点是**慢漂判据**：日 K 是 640 根滚动窗口，右端随每只证券的最后交易日
        推进，`2026-12-04` 沿窗左滑，滑出左端就整批消失。故判据不能只查
        「锚点行数是否为 4,602」，还要现算余量 = `636 −（源最新交易日与锚点日
        之间的交易日数）`：

        - 余量 > 60 → `PASS`；
        - 余量 ∈ (0, 60] → `PASS` + 必须打印 `WARN 锚点即将失效`；
        - 余量 ≤ 0 → `FAIL`，必须重设锚点日。

        余量用**源**的交易日历算，不用库：库若停在旧日期，用它算出的余量会
        偏大，等库一刷新就直接掉到 0，告警就失去预警作用。

    参数：
        conn: 只读连接。
        index: 源侧索引。

    返回：
        K1-6 判据结果（三态含 WARN）。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    rows = int(
        conn.execute(
            "SELECT COUNT(*) FROM bar WHERE kind = 'daily' AND trade_date = ?",
            (ANCHOR_DAY,),
        ).fetchone()[0]
    )
    advanced = sum(1 for day in index.applied_days if day > ANCHOR_DAY)
    margin = ANCHOR_CAPACITY - advanced
    detail = {
        "anchor_day": ANCHOR_DAY,
        "anchor_rows": rows,
        "expect_rows": ANCHOR_ROWS,
        "advanced_days": advanced,
        "margin": margin,
        "capacity": ANCHOR_CAPACITY,
        "source_latest_day": index.applied_days[-1] if index.applied_days else None,
    }
    base = f"锚点 {ANCHOR_DAY} 行数 {rows} = {ANCHOR_ROWS}，余量 {margin} 格（窗口 {ANCHOR_CAPACITY}）"
    state, suffix = _anchor_verdict(rows, margin)
    return K1Result("K1-6", "history_anchor", state, f"{base}{suffix}", detail)


def _anchor_verdict(rows: int, margin: int) -> tuple[str, str]:
    """按「锚点行数」与「失效余量」给出 K1-6 的三态与后缀文案。

    功能：
        判定逻辑与取数分离，`check_anchor` 才不超 60 行。**行数不符优先于余量**：
        行数不符是「现在就不对了」，余量只是「将来会不对」，前者更该先报。
        余量判线严格按 §3.1：`<=0` FAIL、`(0, 60]` WARN、`>60` PASS。

    参数：
        rows: 锚点日的库内 daily 行数。
        margin: 失效余量（`ANCHOR_CAPACITY - 已推进交易日数`）。

    返回：
        `(三态, 追加到结论行末尾的后缀)`。

    异常：无。
    副作用：无（纯函数）。
    """
    if rows != ANCHOR_ROWS:
        return STATE_FAIL, "；锚点行数不符"
    if margin <= 0:
        return STATE_FAIL, "；余量已耗尽，必须重设锚点日"
    if margin <= ANCHOR_WARN_MARGIN:
        return STATE_WARN, "；WARN 锚点即将失效"
    return STATE_PASS, f" > 判线 {ANCHOR_WARN_MARGIN}"


def _sample_keys(index: SourceIndex) -> list[tuple[str, str]]:
    """给出 K1-8 要逐根验值的抽样名单。

    功能：
        固定种子 `random.Random(20261209)` 从**全部** `(kind, code)` 对里抽 20 只，
        再把停牌股 `002731` 与四只固定例外并进去。用对而不是裸代码：`000001`
        同时是平安银行（daily）与上证指数（index），裸代码无法指定比哪一类。

    参数：
        index: 源侧索引（只用它的键）。

    返回：
        抽样键列表（同一份源恒得同一份名单）。

    异常：无。
    副作用：无（随机数发生器是局部实例，不污染全局状态）。
    """
    import random  # 局部导入：只有本判据需要，不污染模块顶层

    pool = sorted(index.row_counts)
    sample = random.Random(SAMPLE_SEED).sample(pool, min(SAMPLE_SIZE, len(pool)))
    chosen = set(sample)
    for code in (*SAMPLE_FORCED, *SAMPLE_EXCEPTIONS):
        chosen.add(("daily", code))
    return sorted(chosen)


def _compare_bars(
    want: Mapping[str, tuple[int, ...]], have: Mapping[str, tuple[int, ...]]
) -> list[str]:
    """逐根比对五列，返回不一致的行描述。

    功能：
        K1-8 的核心。只比出现过的日期：源独有/库独有的日期已由 K1-1 抓，
        这里判的是「同一天五列值是否一致」。

    参数：
        want: 源侧 `{交易日: 五列}`。
        have: 库侧 `{交易日: 五列}`。

    返回：
        不一致行描述列表（最多若干个，供消息展示）。

    异常：无。
    副作用：无（纯函数）。
    """
    problems: list[str] = []
    for day in sorted(set(want) & set(have)):
        if want[day] != have[day]:
            pairs = [
                f"{name}:{got}≠{exp}"
                for name, exp, got in zip(BAR_FIELDS, want[day], have[day], strict=True)
                if exp != got
            ]
            problems.append(f"{day}({','.join(pairs)})")
    return problems


def _read_db_bars(
    conn: sqlite3.Connection, kind: str, code: str
) -> dict[str, tuple[int, ...]]:
    """读库里单只证券的全部 K 线五列。

    功能：
        K1-8 的库侧取值。列序固定取 `BAR_FIELDS`，与源侧元组逐位对齐。

    参数：
        conn: 只读连接。
        kind: 类别名。
        code: 6 位证券代码。

    返回：
        `{交易日: (开, 高, 低, 收, 量)}`。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    bars: dict[str, tuple[int, ...]] = {}
    sql = (
        "SELECT trade_date, open_cents, high_cents, low_cents, close_cents, vol "
        "FROM bar WHERE code = ? AND kind = ?"
    )
    for row in conn.execute(sql, (code, kind)):
        bars[str(row["trade_date"])] = tuple(int(row[name]) for name in BAR_FIELDS)
    return bars


def _sentinel_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """跑四条全库值哨兵，各返回违规行数。

    功能：
        抽样只覆盖二十来只，抓不住抽样之外的坏值；四条哨兵扫全库，判的是
        「结构上不可能成立的值」——最高价低于最低价、收盘价非正、最高价低于
        开收较大者、最低价高于开收较小者。W102 把 600519 全部 640 行
        `close_cents` 改成 1 分后，`low_gt_min_open_close` 会报 640 行，
        这条就是抓它的实际路径（抽样命中只是理论路径，实测固定种子抽不到
        600519——已写进回执交派工方裁定）。

    参数：
        conn: 只读连接。

    返回：
        `{哨兵名: 违规行数}`。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    return {name: int(conn.execute(sql).fetchone()[0]) for name, sql in SENTINEL_SQL}


def check_sample_values(
    conn: sqlite3.Connection, src_root: Path, index: SourceIndex
) -> K1Result:
    """K1-8：关键字段抽样验值 + 全库值哨兵。

    功能：
        K1-1~K1-7 全是行数与结构判据，「行数对、内容错」一条都抓不住。本判据
        两头下手：

        ①固定种子抽 20 只（强制并入停牌股 `002731` 与四只固定例外），逐根比对
          五列，不一致根数必须为 0；
        ②四条全库哨兵，违规行数必须全为 0。

    参数：
        conn: 只读连接。
        src_root: 源根目录。
        index: 源侧索引（取抽样池与日期字典）。

    返回：
        K1-8 判据结果。

    异常：
        `ContractError`: 源文件表头或数值无法换算时抛出。
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读库与源文件。
    """
    sample = _sample_keys(index)
    total_rows, bad_rows, per_code = _compare_sample(conn, src_root, sample)
    sentinels = _sentinel_counts(conn)
    sentinel_bad = sum(sentinels.values())
    sample_text = ",".join(f"{kind}/{code}" for kind, code in sample)
    message = _sample_message(
        len(sample), total_rows, bad_rows, per_code, sentinels, sentinel_bad
    )
    return _result(
        "K1-8",
        "sample_values",
        bad_rows + sentinel_bad,
        message,
        {
            "sample": sample_text,
            "sample_count": len(sample),
            "compared_rows": total_rows,
            "bad_rows": bad_rows,
            "bad_detail": per_code,
            "sentinels": sentinels,
            "sentinel_bad": sentinel_bad,
        },
    )


def _compare_sample(
    conn: sqlite3.Connection, src_root: Path, sample: list[tuple[str, str]]
) -> tuple[int, int, list[dict[str, Any]]]:
    """把抽样名单逐只与库比五列，返回三组累计量。

    功能：
        K1-8 的取数与比对循环。与结论文案分开，两个函数各自都不超 60 行。

    参数：
        conn: 只读连接。
        src_root: 源根目录。
        sample: 抽样键列表。

    返回：
        `(比对的源侧根数合计, 不一致根数合计, 逐只不一致明细)`。

    异常：
        `ContractError`: 源文件表头或数值无法换算时抛出。
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读库与源文件。
    """
    total_rows = 0
    bad_rows = 0
    per_code: list[dict[str, Any]] = []
    for kind, code in sample:
        want = src.read_source_bars(src_root, kind, code)
        have = _read_db_bars(conn, kind, code)
        problems = _compare_bars(want, have)
        total_rows += len(want)
        bad_rows += len(problems)
        if problems:
            per_code.append(
                {
                    "kind": kind,
                    "code": code,
                    "bad_rows": len(problems),
                    "examples": problems[:3],
                }
            )
    return total_rows, bad_rows, per_code


def _sample_message(
    sample_count: int,
    total_rows: int,
    bad_rows: int,
    per_code: list[dict[str, Any]],
    sentinels: dict[str, int],
    sentinel_bad: int,
) -> str:
    """装配 K1-8 的一行结论，把两路失败分别点名。

    功能：
        「不一致 0 根」与「由哨兵捕获」并存时，前半句极易被读成值比对通过，
        故第三种情形必补一句点明失败来自哪一路。

    参数：
        sample_count: 抽样只数。
        total_rows: 比对的源侧根数合计。
        bad_rows: 不一致根数合计。
        per_code: 逐只不一致明细。
        sentinels: 四条哨兵各自的违规行数。
        sentinel_bad: 哨兵违规行数合计。

    返回：
        一行结论文本。

    异常：无。
    副作用：无（纯函数）。
    """
    message = (
        f"抽样 {sample_count} 只逐根比五列，不一致 {bad_rows} 根 = 0（共 {total_rows} 根）；"
        f"哨兵违规 {sentinel_bad} 行 = 0"
    )
    if bad_rows:
        shown = [
            f"{item['kind']}/{item['code']} {item['bad_rows']} 根" for item in per_code
        ]
        message = f"{message}；值不符：{_join(shown)}"
    if sentinel_bad:
        fired = [f"{name} {count} 行" for name, count in sentinels.items() if count]
        message = f"{message}；哨兵：{'、'.join(fired)}"
    # 抽样没命中、但哨兵抓到时，前半句「不一致 0 根」容易被读成值比对通过。
    # 补一句点明失败来自哪一路，免得读者误判成整条通过
    if not bad_rows and sentinel_bad:
        message = f"{message}（值比对未命中，本条 FAIL 由全库哨兵捕获）"
    return message


def check_idempotent(probe: IngestProbe | None, skip_reason: str | None) -> K1Result:
    """K1-5：同一源连跑两次 `ingest --all` 的幂等性。

    功能：
        两次 `COUNT(*)` 必须相同，且两次的重复组数仍为 0。实测发生在临时库上
        （见 `k1_ingest.py`），生产库不被写入。

        源目录被 `--src` 覆盖、而 `store.ingest_all()` 只认缺省源时，如实记
        `WARN` 并写明原因：那意味着「本次没验」，不是「验过且通过」。

    参数：
        probe: 连灌两遍的实测结果；None 表示没跑。
        skip_reason: 没跑的原因；跑过时为 None。

    返回：
        K1-5 判据结果。

    异常：无。
    副作用：无（纯计算）。
    """
    if probe is None:
        return K1Result(
            "K1-5",
            "idempotent",
            STATE_WARN,
            f"未实测：{skip_reason or '原因未知'}",
            {"ran": False, "reason": skip_reason},
        )
    same = probe.first_rows == probe.second_rows
    clean = probe.first_dup == 0 and probe.second_dup == 0
    bad = 0 if (same and clean) else 1
    return _result(
        "K1-5",
        "idempotent",
        bad,
        f"两次 COUNT 均 {probe.first_rows}（相同 {same}）；"
        f"重复组 {probe.first_dup}/{probe.second_dup} 均 0（临时库实测）",
        {
            "ran": True,
            "first_rows": probe.first_rows,
            "second_rows": probe.second_rows,
            "first_dup": probe.first_dup,
            "second_dup": probe.second_dup,
            "temp_db_mb": probe.temp_db_mb,
        },
    )


def check_performance(
    probe: IngestProbe | None, db_mb: float, skip_reason: str | None
) -> K1Result:
    """K1-7：性能上限——灌库耗时与库体积。

    功能：
        耗时 < 180 s、库 < 500 MB。两条都是上限型判据，不随数据漂移恶化。
        库体积现量 `--db` 指向的库（主库 + `-wal`，不计 `-shm`）；耗时取临时库
        的第一次全量灌库实测——写这个库的那一轮若含历史补写，就不代表
        「全量灌库」的耗时。

        耗时测不到时（源被覆盖而灌库不支持换源）仍判体积，并把耗时记为未测：
        体积是当前库的事实，不该因为耗时没测到就连带记 WARN；但整条判据要
        标 `WARN` 说明耗时分项缺失，不能默认通过。

    参数：
        probe: 灌库实测结果；None 表示没跑。
        db_mb: 目标库体积（兆字节）。
        skip_reason: 耗时未测的原因；测到时为 None。

    返回：
        K1-7 判据结果。

    异常：无。
    副作用：无（纯计算）。
    """
    size_ok = db_mb < MAX_DB_MB
    size_text = f"库 {db_mb:.1f} MB < {MAX_DB_MB:.0f} MB（{size_ok}）"
    detail: dict[str, Any] = {
        "db_mb": db_mb,
        "size_ok": size_ok,
        "max_db_mb": MAX_DB_MB,
    }
    if probe is None:
        state = STATE_FAIL if not size_ok else STATE_WARN
        return K1Result(
            "K1-7",
            "performance",
            state,
            f"{size_text}；耗时未实测：{skip_reason or '原因未知'}",
            {**detail, "elapsed_sec": None, "reason": skip_reason},
        )
    elapsed_ok = probe.elapsed_sec < MAX_INGEST_SEC
    detail.update(
        {
            "elapsed_sec": round(probe.elapsed_sec, 2),
            "elapsed_ok": elapsed_ok,
            "max_ingest_sec": MAX_INGEST_SEC,
            "temp_db_mb": probe.temp_db_mb,
        }
    )
    message = f"耗时 {probe.elapsed_sec:.2f} s < {MAX_INGEST_SEC:.0f} s（{elapsed_ok}）；{size_text}"
    return _result(
        "K1-7", "performance", 0 if (size_ok and elapsed_ok) else 1, message, detail
    )
