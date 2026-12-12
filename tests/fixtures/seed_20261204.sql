-- 2026-12-04 账户样本种子（W163）。判据：该日按生产链路重放 == tests/golden/golden_20261204.json。
-- 本文件只含 INSERT / UPDATE，不含建表；建表由 stockgroup/data/migrations/001,002,003,005,006 完成。
-- 金额一律整数分。每条 INSERT 上方注明源头 BOT 文件:行号（只读区，仅作出处，不作交付物）。
-- 源头目录：D:\AI文档\BOT\groups\股票投资组\（下称 BOT/）。
--
-- 编码约定（关键，务必先读）：
--   1) trader_run.cash_as_of() 只按 cost_total_cents(买) / net_proceeds_cents(卖) 计现金；
--      trader_run.replay_holdings() 只按 side+qty 计持仓。两者都不读 holding 表。
--   2) 「右长 2 笔作废」在原文是已清仓附表的作废记录，按用户指示不进账。
--      本种子以「买入+卖出成对、数量相等、金额列 NULL」编码：cash_as_of 遇 NULL 跳过，
--      replay_holdings 一买一卖净变化 0，故对总资产完全 inert（见右长 id=1,2,6,7）。
--   3) price_raw_cents / fee_cents / tax_cents 不参与现金与总资产重放，按 0 占位；
--      真实值见源头行，如需核对请读 BOT 原文，勿据此列反推盈亏。
--   4) holding / ratchet / stopcount 三表不参与 total_asset 计算，仅为覆盖账户状态全貌而种，
--      其中小数金额（如吊灯 102.2054 元）转整数分四舍五入，误差不进判据。

-- ===== account：三账户，本金一律 20000000 分；cash 列填当日快照值（重放时由流水重算，不读此列） =====
-- 出处：BOT/右侧长期持有交易员/output/右侧长期持有_复盘与挂单_20261204.md:14（总资产 205,173.27）、:87（现金 9,265.27）
UPDATE account SET cash_cents = 926527 WHERE id = 'rightlong';
-- 出处：BOT/左侧长期持有交易员/output/左侧长期持有_复盘_20261204.md:17（现金 811.75）、:21
UPDATE account SET cash_cents = 81175 WHERE id = 'leftlong';
-- 出处：BOT/Chief/output/复盘简报_20261204.md:108（右侧交易员 可用资金 200,000.00、空仓）
UPDATE account SET cash_cents = 20000000 WHERE id = 'right';

-- ===== bar：12-04 收盘价（分），市值唯一来源；并留 12-03 一行供 prev_trading_day 取前一交易日 =====
-- 出处：右长复盘 :89 四价（C103.51 / C42.18 / C9.16）
INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, low_cents, close_cents, vol, created_at, updated_at)
VALUES ('600941', 'daily', '2026-12-04', 10379, 10392, 10135, 10351, 0, '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, low_cents, close_cents, vol, created_at, updated_at)
VALUES ('600036', 'daily', '2026-12-04', 4210, 4235, 4143, 4218, 0, '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, low_cents, close_cents, vol, created_at, updated_at)
VALUES ('601398', 'daily', '2026-12-04', 907, 919, 893, 916, 0, '2026-12-04 12:00:00', '2026-12-04 12:00:00');
-- 出处：左长复盘 :48 600362 C28.96、:49 002155 C17.25、:50 603659 C17.46
INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, low_cents, close_cents, vol, created_at, updated_at)
VALUES ('600362', 'daily', '2026-12-04', 3060, 3060, 2881, 2896, 0, '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, low_cents, close_cents, vol, created_at, updated_at)
VALUES ('002155', 'daily', '2026-12-04', 1834, 1836, 1718, 1725, 0, '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, low_cents, close_cents, vol, created_at, updated_at)
VALUES ('603659', 'daily', '2026-12-04', 1830, 1852, 1746, 1746, 0, '2026-12-04 12:00:00', '2026-12-04 12:00:00');
-- 出处：右长复盘 :88 前一交易日为 2026-12-03；此处只提供日历行，令 prev_trading_day 取到正确日期。
INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, low_cents, close_cents, vol, created_at, updated_at)
VALUES ('000000', 'daily', '2026-12-03', 0, 0, 0, 0, 0, '2026-12-03 12:00:00', '2026-12-03 12:00:00');

-- ===== trade：右长（2 作废 + 3 笔当前持仓买入） =====
-- 作废·买 600941 600股：出处 右长复盘 :74（作废，买入成本 61,470.44、数量 600）。金额列 NULL → 不进现金。
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (1, 'rightlong', '600941', '中国移动', '买入', 600, 0, NULL, NULL, 0, 0, '2026-10-20', '买入', '作废·按用户2026-11-15指示改持有，不计入现金与持仓（右长复盘:74）', '2026-10-20 12:00:00', '2026-10-20 12:00:00');
-- 作废·买 600036 1500股：出处 右长复盘 :75（作废，买入成本 64,594.37、数量 1,500）。金额列 NULL。
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (2, 'rightlong', '600036', '招商银行', '买入', 1500, 0, NULL, NULL, 0, 0, '2026-10-20', '买入', '作废·新规下未触发，现持有，不计入现金与持仓（右长复盘:75）', '2026-10-20 12:00:00', '2026-10-20 12:00:00');
-- 当前持仓买入 600941 600股 含费 6,121,836 分：出处 右长复盘 :87 等式④「61,218.36」、:35 含费成本 102.0306×600
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (3, 'rightlong', '600941', '中国移动', '买入', 600, 10203, 6121836, NULL, 0, 0, '2026-10-20', '买入', '当前持仓建仓，含费成本 61,218.36 元（右长复盘:35/:87）', '2026-10-20 12:00:00', '2026-10-20 12:00:00');
-- 当前持仓买入 600036 1500股 含费 6,459,437 分：出处 右长复盘 :87 等式④「64,594.37」、:36 含费成本 43.0629×1500
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (4, 'rightlong', '600036', '招商银行', '买入', 1500, 4306, 6459437, NULL, 0, 0, '2026-10-20', '买入', '当前持仓建仓，含费成本 64,594.37 元（右长复盘:36/:87）', '2026-10-20 12:00:00', '2026-10-20 12:00:00');
-- 当前持仓买入 601398 7700股 含费 6,492,200 分：出处 右长复盘 :87 等式④「64,922.00」、:37 含费成本 8.4314×7700
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (5, 'rightlong', '601398', '工商银行', '买入', 7700, 843, 6492200, NULL, 0, 0, '2026-10-21', '买入', '当前持仓建仓，含费成本 64,922.00 元（右长复盘:37/:87）', '2026-10-21 12:00:00', '2026-10-21 12:00:00');
-- 作废·卖 600941 600股：出处 右长复盘 :74（卖出价 97.3282、数量 600）。金额列 NULL；与上面对应作废买配对，持仓净变化 0。
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (6, 'rightlong', '600941', '中国移动', '卖出', 600, 9733, NULL, NULL, 0, 0, '2026-10-21', '止损', '作废·不计入现金与持仓（右长复盘:74）', '2026-10-21 12:00:00', '2026-10-21 12:00:00');
-- 作废·卖 600036 1500股：出处 右长复盘 :75（卖出价 41.5000、数量 1,500）。金额列 NULL；配对归零。
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (7, 'rightlong', '600036', '招商银行', '卖出', 1500, 4150, NULL, NULL, 0, 0, '2026-10-22', '止损', '作废·不计入现金与持仓（右长复盘:75）', '2026-10-22 12:00:00', '2026-10-22 12:00:00');

-- ===== trade：左长（7 笔已清仓各买+卖，3 笔当前持仓买入） =====
-- 以下买入成本 / 卖出净得逐笔出处：左长复盘 :222~:228；合计行 :229（买 438,230.43 / 卖 413,972.64）
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (100, 'leftlong', '000807', '云铝股份', '买入', 2600, 2488, 6468140, NULL, 0, 0, '2026-11-10', '买入', '已清仓·买（左长复盘:222）', '2026-11-10 12:00:00', '2026-11-10 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (101, 'leftlong', '000807', '云铝股份', '卖出', 2600, 2327, NULL, 6050555, 0, 0, '2026-11-11', '止损', '已清仓·卖（左长复盘:222）', '2026-11-11 12:00:00', '2026-11-11 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (102, 'leftlong', '300975', '商络电子', '买入', 3400, 1901, 6461938, NULL, 0, 0, '2026-11-11', '买入', '已清仓·买（左长复盘:223）', '2026-11-11 12:00:00', '2026-11-11 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (103, 'leftlong', '300975', '商络电子', '卖出', 3400, 1789, NULL, 6081131, 0, 0, '2026-11-16', '止损', '已清仓·卖（左长复盘:223）', '2026-11-16 12:00:00', '2026-11-16 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (104, 'leftlong', '600345', '长江通信', '买入', 1500, 4041, 6061818, NULL, 0, 0, '2026-11-12', '买入', '已清仓·买（左长复盘:224）', '2026-11-12 12:00:00', '2026-11-12 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (105, 'leftlong', '600345', '长江通信', '卖出', 1500, 3800, NULL, 5699937, 0, 0, '2026-11-16', '止损', '已清仓·卖（左长复盘:224）', '2026-11-16 12:00:00', '2026-11-16 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (106, 'leftlong', '600909', '华安证券', '买入', 9700, 686, 6656196, NULL, 0, 0, '2026-11-09', '买入', '已清仓·买（左长复盘:225）', '2026-11-09 12:00:00', '2026-11-09 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (107, 'leftlong', '600909', '华安证券', '卖出', 9700, 651, NULL, 6318327, 0, 0, '2026-11-18', '止损', '已清仓·卖（左长复盘:225）', '2026-11-18 12:00:00', '2026-11-18 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (108, 'leftlong', '002273', '水晶光电', '买入', 2700, 2276, 6144343, NULL, 0, 0, '2026-11-17', '买入', '已清仓·买（左长复盘:226）', '2026-11-17 12:00:00', '2026-11-17 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (109, 'leftlong', '002273', '水晶光电', '卖出', 2700, 2160, NULL, 5832456, 0, 0, '2026-11-18', '止损', '已清仓·卖（左长复盘:226）', '2026-11-18 12:00:00', '2026-11-18 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (110, 'leftlong', '601600', '中国铝业', '买入', 7700, 785, 6046313, NULL, 0, 0, '2026-11-24', '买入', '已清仓·买（左长复盘:227）', '2026-11-24 12:00:00', '2026-11-24 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (111, 'leftlong', '601600', '中国铝业', '卖出', 7700, 745, NULL, 5739402, 0, 0, '2026-11-25', '止损', '已清仓·卖（左长复盘:227）', '2026-11-25 12:00:00', '2026-11-25 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (112, 'leftlong', '002709', '天赐材料', '买入', 2500, 2394, 5984295, NULL, 0, 0, '2026-11-25', '买入', '已清仓·买（左长复盘:228）', '2026-11-25 12:00:00', '2026-11-25 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (113, 'leftlong', '002709', '天赐材料', '卖出', 2500, 2270, NULL, 5675456, 0, 0, '2026-11-26', '止损', '已清仓·卖（左长复盘:228）', '2026-11-26 12:00:00', '2026-11-26 12:00:00');
-- 当前持仓 3 笔开仓：出处 左长复盘 :53（58,523.55 / 58,012.40 / 58,394.51）、:41~:43（建仓日）
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (114, 'leftlong', '600362', '江西铜业', '买入', 2100, 2787, 5852355, NULL, 0, 0, '2026-11-27', '买入', '当前持仓建仓，含费成本 58,523.55 元（左长复盘:53）', '2026-11-27 12:00:00', '2026-11-27 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (115, 'leftlong', '002155', '湖南黄金', '买入', 3500, 1657, 5801240, NULL, 0, 0, '2026-11-27', '买入', '当前持仓建仓，含费成本 58,012.40 元（左长复盘:53）', '2026-11-27 12:00:00', '2026-11-27 12:00:00');
INSERT INTO trade (id, account_id, code, name, side, qty, price_raw_cents, cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)
VALUES (116, 'leftlong', '603659', '璞泰来', '买入', 3300, 1770, 5839451, NULL, 0, 0, '2026-11-30', '买入', '当前持仓建仓，含费成本 58,394.51 元（左长复盘:53）', '2026-11-30 12:00:00', '2026-11-30 12:00:00');

-- ===== holding：仅覆盖状态，不参与 total_asset；cost_px_cents 整数分四舍五入 =====
-- 出处：右长复盘 :35~:37（含费成本价、止损价、建仓日）
INSERT INTO holding (account_id, code, name, qty, cost_total_cents, cost_px_cents, stop_price_cents, buy_date, neckline_cents, created_at, updated_at)
VALUES ('rightlong', '600941', '中国移动', 600, 6121836, 10203, 9780, '2026-10-20', 10028, '2026-10-20 12:00:00', '2026-12-04 12:00:00');
INSERT INTO holding (account_id, code, name, qty, cost_total_cents, cost_px_cents, stop_price_cents, buy_date, neckline_cents, created_at, updated_at)
VALUES ('rightlong', '600036', '招商银行', 1500, 6459437, 4306, 4150, '2026-10-20', 4220, '2026-10-20 12:00:00', '2026-12-04 12:00:00');
INSERT INTO holding (account_id, code, name, qty, cost_total_cents, cost_px_cents, stop_price_cents, buy_date, neckline_cents, created_at, updated_at)
VALUES ('rightlong', '601398', '工商银行', 7700, 6492200, 843, 815, '2026-10-21', 849, '2026-10-21 12:00:00', '2026-12-04 12:00:00');
-- 出处：左长复盘 :41~:43（含费成本价、结构止损、建仓日）、:50（颈线）
INSERT INTO holding (account_id, code, name, qty, cost_total_cents, cost_px_cents, stop_price_cents, buy_date, neckline_cents, created_at, updated_at)
VALUES ('leftlong', '600362', '江西铜业', 2100, 5852355, 2787, 2731, '2026-11-27', 2713, '2026-11-27 12:00:00', '2026-12-04 12:00:00');
INSERT INTO holding (account_id, code, name, qty, cost_total_cents, cost_px_cents, stop_price_cents, buy_date, neckline_cents, created_at, updated_at)
VALUES ('leftlong', '002155', '湖南黄金', 3500, 5801240, 1657, 1610, '2026-11-27', 1593, '2026-11-27 12:00:00', '2026-12-04 12:00:00');
INSERT INTO holding (account_id, code, name, qty, cost_total_cents, cost_px_cents, stop_price_cents, buy_date, neckline_cents, created_at, updated_at)
VALUES ('leftlong', '603659', '璞泰来', 3300, 5839451, 1770, 1674, '2026-11-30', 1676, '2026-11-30 12:00:00', '2026-12-04 12:00:00');

-- ===== ratchet：吊灯棘轮值（不参与 total_asset） =====
-- 出处：右长复盘 :35~:37 与 :84（吊灯 102.2054 / 41.5987 / 8.7660，峰值收盘 109.68/44.00/9.40）
INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date, chandelier_cents, created_at, updated_at)
VALUES ('600941', 'rightlong', 10968, '2026-11-26', 10220, '2026-11-26 12:00:00', '2026-12-04 12:00:00');
INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date, chandelier_cents, created_at, updated_at)
VALUES ('600036', 'rightlong', 4400, '2026-11-20', 4160, '2026-11-20 12:00:00', '2026-12-04 12:00:00');
INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date, chandelier_cents, created_at, updated_at)
VALUES ('601398', 'rightlong', 940, '2026-11-20', 877, '2026-11-20 12:00:00', '2026-12-04 12:00:00');
-- 出处：左长复盘 :20 与 :208（吊灯 26.5489 / 15.4882 / 15.9359，峰值 30.38/18.00/18.27）
INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date, chandelier_cents, created_at, updated_at)
VALUES ('600362', 'leftlong', 3038, '2026-12-03', 2655, '2026-12-03 12:00:00', '2026-12-04 12:00:00');
INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date, chandelier_cents, created_at, updated_at)
VALUES ('002155', 'leftlong', 1800, '2026-12-03', 1549, '2026-12-03 12:00:00', '2026-12-04 12:00:00');
INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date, chandelier_cents, created_at, updated_at)
VALUES ('603659', 'leftlong', 1827, '2026-12-01', 1594, '2026-12-01 12:00:00', '2026-12-04 12:00:00');

-- ===== stopcount：12-04 三条线连续计数（不参与 total_asset） =====
-- 出处：右长复盘 :82（600036 颈线甲 3/3 确认；止损 0/3）、:83（600941 吊灯 0/3）、:85（601398 三线未触发）
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('600941', 'rightlong', '止损价', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('600941', 'rightlong', '颈线', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('600941', 'rightlong', '吊灯', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('600036', 'rightlong', '止损价', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('600036', 'rightlong', '颈线', 3, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('600036', 'rightlong', '吊灯', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('601398', 'rightlong', '止损价', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('601398', 'rightlong', '颈线', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('601398', 'rightlong', '吊灯', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
-- 出处：左长复盘 :48~:50（三只 0/3，乙未触发）
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('600362', 'leftlong', '止损价', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('600362', 'leftlong', '颈线', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('600362', 'leftlong', '吊灯', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('002155', 'leftlong', '止损价', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('002155', 'leftlong', '颈线', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('002155', 'leftlong', '吊灯', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('603659', 'leftlong', '止损价', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('603659', 'leftlong', '颈线', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
INSERT INTO stopcount (code, account_id, line_type, below_days, last_date, created_at, updated_at)
VALUES ('603659', 'leftlong', '吊灯', 0, '2026-12-04', '2026-12-04 12:00:00', '2026-12-04 12:00:00');
