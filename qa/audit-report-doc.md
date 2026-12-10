# 《开发文档》v1.0.6 逻辑审计报告

> 审计对象：`开发文档.md`（668 行，v1.0.6 定稿终审版）
> 审计方式：全文逐节通读 + 与币安官方文档交叉核对 + 关键逻辑用真实 Python/sqlite3 复现
> 审计员：逻辑红队审查员（qa）
> 审计时间：2026-12-10
> 结论口径：`通过` = 未发现问题；`有问题` = 会导致实现错误/运行故障；`有疑问` = 表述歧义或需负责人拍板，未定性为缺陷。

---

## 0. 总表

| 编号 | 检查项 | 结论 | 严重度 | 证据行号（开发文档.md） |
| :--- | :--- | :--- | :--- | :--- |
| A | 单位一致性（百分比 / ×100 只在适配层） | 通过 | — | 21, 65, 368-372, 481 |
| B | funding_time 口径（一律用原始 `T`） | 通过 | — | 145, 246, 376, 488 |
| C | 告警状态机（同周期1次/恢复2帧/跨周期） | **有问题** | **P1** | 379-383, 333 |
| D | FlashDuty 20s 补 Ok 的 CAS 防双发 | **有问题** | **P1** | 412-413, 416 |
| E | 免打扰跨零点判定 | **有疑问** | **P2** | 389, 390 |
| F | 币安接口口径（fundingInfo/positionRisk/userTrades/apiRestrictions） | **有问题** | **P1** | 487-493, 348, 617 |
| G | SQLite 并发（单写队列/事务边界/WAL） | **有问题** | **P2** | 87-90, 412 |
| H | 权限判据（enableReading/Futures/Withdrawals） | 通过 | — | 611-613 |
| I | 数据保留口径（90/14/7 + alert_state 7天 + checkpoint） | **有问题** | **P1** | 593, 243-253, 596 |
| J | WebSocket 契约字段与 DB 列一致性 | **有疑问** | **P2** | 459, 462-479 |
| K | 首启 seed（`INSERT OR IGNORE` 与密码覆盖） | **有问题** | **P0** | 92-98, 169, 195 |
| L | 文档自洽性（章节引用/表数/版本/ADR） | 通过 | — | 62, 154, 648, 653, 665-666 |

> 一票否决项仅 1 个：**K 为首启 seed 会造成 `users` 表为空 → 装完永久无法登录**（已在真实 sqlite3 复现）。

---

## 1. 逐项展开（仅展开「有问题 / 有疑问」）

### K. 首启 seed —— **P0 阻断**（真实复现）

**现象**
`§2.3 第6条`（开发文档.md:92-98）给出的首启 seed SQL：
```sql
INSERT OR IGNORE INTO users(id, username, password_hash)
  VALUES (1, :WEB_USER, :WEB_PASS_HASH);   -- 取自 .env
```
而 `users` 表 DDL（开发文档.md:165-170）中：
```sql
updated_at INTEGER NOT NULL          -- 开发文档.md:169，无 DEFAULT
```
这条 INSERT **没有提供 `updated_at`**。

**为什么是问题**
SQLite 的 `INSERT OR IGNORE` 对 **NOT NULL 约束违反**同样走 IGNORE 分辨率——**静默跳过该行、不报错**。于是每次启动这条 SQL 都"成功执行"但插入 0 行，`users` 表永远为空，**登录永远失败**。这恰恰是该条声称要修复的故障本身（原文："缺此步则 `users` 表为空 → 登录永远失败"，结果这条 seed 自己就制造了该空表）。同类问题 `settings` 不存在，因为它的 INSERT 显式带了 `updated_at`（开发文档.md:96）。

**真实复现（sqlite3 3.49.1）**
```
CREATE TABLE users(id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL,
                   password_hash TEXT NOT NULL, updated_at INTEGER NOT NULL);
INSERT OR IGNORE INTO users(id,username,password_hash) VALUES (1,'admin','hash');
→ users 行数 = 0 -> []             # 静默忽略，表为空
普通 INSERT 缺 updated_at → IntegrityError: NOT NULL constraint failed: users.updated_at
补 updated_at 后 → 行数 = 1         # 加列即修复
```

**建议改法（具体文案）**
```sql
INSERT OR IGNORE INTO users(id, username, password_hash, updated_at)
  VALUES (1, :WEB_USER, :WEB_PASS_HASH, :now);   -- 补 updated_at（必填 NOT NULL）
INSERT OR IGNORE INTO settings(id, updated_at) VALUES (1, :now);
```
并补一条验收：启动后断言 `SELECT COUNT(*) FROM users WHERE id=1` == 1，否则 `FATAL` 退出（比"装完登录不了"早暴露）。同时把这条加进 `§12` 单测（见下 K 补充）。

**关于"密码会不会被 .env 覆盖"（检查表 K 第二问）**
- 结论：**在 P0 修复后是安全的**。`INSERT OR IGNORE` 遇到主键 `id=1` 已存在即忽略整行，重启/升级不会覆盖用户通过 `PUT /api/auth/password`（开发文档.md:438）改过的密码。**当前唯一的坑是上面的 NOT NULL**——行根本没建成，安全保护无从谈起。
- 建议：在 `§2.3` 补一句明确"seed 只在行不存在时插入，已有行（含用户改过的密码）永不覆盖"，避免后续维护者误加 `INSERT OR REPLACE`（那会覆盖密码）。

---

### C. 告警状态机 —— **P1**（含 3 组边界序列的实测）

引擎已按 §6.1/§6.2 实现于 `qa/replay_rules.py`，下列结论均由该回放器实测（见 §4 输出）。

**C-1（P1）同周期"恢复后再越线"落入死区：既不告警也不在总览显示。**
- 现象：`§6.2 第2步`（开发文档.md:379-380）判据是"查询 `alert_state` 是否**已存在** `(symbol,kind,funding_time)`：已存在 → 静默冷却跳过"。该判据**不区分 status**。序列「越线→连续2帧恢复(status=recovered)→同周期更深越线」时，记录已存在 → 直接冷却跳过，**不再发任何 TG/FlashDuty**。
- 叠加 `§5.3`（开发文档.md:333）：总览"已触发告警"卡只取 `status='breached'`，而该记录此时是 `recovered` → **卡片也不显示**。
- 结果：同周期内一次深度再越线，用户**既无提醒、界面也看不到**，形成监控死区。
- 建议：二选一并写进文档——(a) 保持"每周期 1 次"但把 `status` 从 `recovered` 允许回切 `breached` 并在 `§5.3` 里显示 `breached OR (recovered 且当前仍越线)`；或 (b) 明确"同周期恢复后不再报、也不显示"为**已接受的业务取舍**并写入 ADR，避免被当成 bug。推荐 (a) 更符合"资金费率监控"语义。

**C-2（P2）总览"已触发告警"查询未规定按当前 `T` 过滤，旧周期 `breached` 行会残留。**
- `§5.3`（:333）称"进入新 `funding_time`（T 变化）后自动消失"，但若后端只写 `WHERE status='breached'` 而不与"该 symbol 当前 `T`"关联，**上一周期的 breached 行会永远显示**（因为它从未被标 recovered，见 C-3）。需在文档明确：查询须 join 当前每个 symbol 的最新 `funding_time`。
- 建议文案："总览取数：对每个 symbol 取其 WS 当前 `T`，匹配 `alert_state(symbol, kind, funding_time=当前T) AND status='breached'`。"

**C-3（P2）跨周期时旧周期的 `breached` 记录无收尾，长期累积。**
- 序列「T0 越线→直接跨到 T1（中间没恢复）」：T0 的 `alert_state` 永远停在 `breached`，`recovered_at` 为 NULL。`:333` 说不显示尚可，但表会越积越多、且语义不清（到底恢复没恢复）。
- 建议：T 变化时把上一周期 `status='breached'` 的记录批量置为 `recovered`（或新增 `superseded` 状态）并记 `recovered_at`，与 housekeeping 口径统一。

**实测边界序列（qa/replay_rules.py --selftest 全 PASS）**

| 序列 | 帧（rate%, T） | 引擎判定 | 是否符合预期 |
| :--- | :--- | :--- | :--- |
| 越线→恢复1帧→再越线→恢复2帧 | -2.15,-1.40,-2.50,-1.40,-1.40 | BREACH → RECOVER_WAIT → STREAK_RESET → RECOVER_WAIT → RECOVER | ✅ 计数正确清零 |
| 越线→T变化 | -2.15(T0),-2.40(T0),-2.15(T1),-2.40(T1) | BREACH → COOLDOWN → BREACH → COOLDOWN | ✅ 跨周期重报、周期内冷却 |
| 越线→恢复→同周期再越线 | -2.15,-1.40,-1.40,-2.60,-1.40 | BREACH → RECOVER_WAIT → RECOVER → **SKIP_EXISTS** | ⚠ 命中 C-1 死区（见上） |

---

### D. FlashDuty 20 秒补 Ok —— **P1**（防双发 OK，防"长亮灯"不 OK）

**D-1（通过）原子 CAS 防双发：成立。**
`§7.3`（开发文档.md:412）用 `UPDATE ... SET ok_sent=1 WHERE ... AND ok_sent=0`，且两步（20s 任务 / 启动补扫）都经**同一串行写队列**执行 → 单一写者，CAS 天然串行，先到者 `rowcount==1` 发 Ok、后到者 `rowcount==0` 跳过 → **并发双发已被杜绝**。这一条通过。

**D-2（P1）`ok_sent=1` 在"发送成功前"就落库，发送失败/进程崩溃后无法再补 → 电话长亮灯。**
- 现象：`:412` 的 CAS 先把 `ok_sent` 置 1，**然后**才去调 FlashDuty `Ok`（网络请求）。若此时 `Ok` 请求失败、或进程在 CAS 后、`Ok` 前崩溃，`ok_sent` 已是 1；后续任何补扫都以 `ok_sent==0` 为条件（`:413`），**再也扫不到它** → 平台侧 `Critical` 永不关灯，电话/看板长亮。
- 这是"抢占标记"与"投递成功"被混为一谈的经典缺陷。`§7.3` 只说 `429/5xx` 重试（:416），但重试发生在**同一任务内**，进程一挂就断。
- 建议：把 `ok_sent` 拆成两态（或加列 `ok_claimed_at` / `ok_delivered_at`）：
  ```sql
  -- 抢占：SET ok_claimed_at=now WHERE ok_sent=0 且 ok_claimed_at IS NULL（行锁定 5 分钟）
  -- 发送成功后再 SET ok_sent=1, ok_delivered_at=now
  -- 补扫条件改为：ok_sent=0 AND (ok_claimed_at IS NULL OR ok_claimed_at < now-5min)  -- 允许超时重抢
  ```
  或最小改动：CAS 只做"认领"，发送成功后才置 `ok_sent=1`；认领带超时可重入。

**D-3（P1）启动补扫"最近 10 分钟"窗口与"彻底杜绝长亮灯"的承诺矛盾。**
- `§7.3`（:413）："先扫描**最近 10 分钟内** `ok_sent==0` 且已发 Critical 的记录补发 Ok"。若进程停机 > 10 分钟后重启（升级、崩溃、断电），期间该 `Critical` 早超窗口 → **扫不到 → 长亮灯**。与同句"彻底杜绝…长亮灯"直接矛盾。
- 建议：补扫不要限 10 分钟，而是扫"所有 `ok_sent=0` 且处于 `breached` 的记录"（配合 D-2 的认领超时）；或明确 10 分钟窗口是"尽力而为"，删掉"彻底杜绝"的绝对表述。

**D-4（P2）补扫如何判定"已发过 Critical"未定义。**
- `:413` 要扫"已发 FlashDuty Critical 的记录"，但 `alert_state` 无 `critical_sent` 列（DDL 243-253 只有 `ok_sent`）。若用户当时处于**免打扰**（`muted_dnd`，不发 Critical，`:390`），该 breach 行 `ok_sent=0` 且从未发过 Critical，补扫会**误发一个无对应告警的 Ok**（灯没亮却去关灯的无效调用）。建议加 `critical_sent INTEGER` 列并纳入补扫条件。

> 备注：由于 asyncio 延迟任务在重启时全部丢失，**不存在"旧 20s 任务与启动补扫真并发"**；本节并发风险仅在"单写队列内两步抢占"，已被 CAS 覆盖。`§7.3`"先补扫完成后再开行情流"的顺序（:413）对"新 breach 抢跑"是**必要且够用的**，这一点通过。

---

### F. 币安接口口径 —— **P1（一处设计缺口）+ 两处 P2**

**F-1（通过）fundingInfo 表述正确，已对官方核验。**
`§8.4 第3条`（开发文档.md:487-488）称 fundingInfo"仅返回 cap/floor/interval 被调整过的合约，8h 但 cap/floor 被调过的合约同样返回，不能当'非 8h 列表'用，一律读 `fundingIntervalHours`"——与官方原文一致（"接口仅返回 FundingRateCap/FundingRateFloor/fundingIntervalHours 等被特殊调整过的交易对，没调整过的不返回"，且官方响应示例里出现 `fundingIntervalHours: 8` 的被调整合约）。**此条为 v1.0.6 已修正项，正确。**

**F-2（P1）`userTrades` 的 `symbol` 是必填参数，与"账户近期操作/每账户 50 条"的账户级取数口径冲突。**
- 官方：`GET /fapi/v1/userTrades` 的 `symbol` **Mandatory = YES**，权重 5，默认最近 7 天、窗口 ≤7 天、仅近 3 个月。文档 `§8.4`（:493）与 `§5.4`（:348）却描述成"账户近期操作（默认近 7 天最多 50 条/账户）"，暗示**一次调用取全账户所有交易对**——这在官方接口下**做不到**。
- 后果：要覆盖全账户"近期操作"，必须**逐 symbol 调用**；按全市场约数百个 USDT 永续、每 60s 补刷，光 `trade_history` 就可能产生 `数百 × 5 = 上千权重/分钟`，直接吃掉 `§3.3-6`（:148）的全部预算并触发 429（详见 `qa/loadtest_accounts.py --include-trades`）。
- 建议：明确设计二选一并改文档与 `accounts.py` 口径：
  - (a) 只对**当前持仓的 symbol** 调 `userTrades`（持仓变动触发，每 symbol 一次，权重可控）；
  - (b) 若要全账户，改为"持仓变动触发 + 仅对本次变动 symbol 补拉"，禁止 60s 全 symbol 轮询。
  - 并相应修正 `§5.4`（:348）"近 7 天最多 50 条/账户"的措辞为"每持仓 symbol 近 7 天"。

**F-3（P2）`apiRestrictions` 的 `-2015` 降级路径可能掩盖真实坏 Key。**
- `§11.2`（:617）把 `-2015` 一律解读为"纯合约子账号无钱包端点权限"并降级放行。但 `-2015`（Invalid API-key, IP, or permissions）**同样是 IP 未白名单、Key 失效、权限全错**的返回码。据此降级可能把"根本不可用的 Key"当成"可用"，只在 UI 警示。建议降级前先用 `fapi/v3/positionRisk`+`account` 实测 200 确认合约可读（文档已含这一步），并把 `-2015` 的 UI 文案细化为"无法校验提现权限且查询端点可用/不可用"两态。

**F-4（有疑问 P2）BTCUSDT/ETHUSDT 的 ±0.3% cap 具体数值需核实。**
- `§8.4`（:487）举例"BTCUSDT、ETHUSDT 上限 ±0.3%"。cap 会随市场调整（官方多次改 cap），"±0.3%"是否为当前值存疑。建议改为不带具体数字："如 BTCUSDT/ETHUSDT 等合约 cap/floor 被调整过，具体值以 fundingInfo 返回为准。"

> `positionRisk v3` / `account v3` 字段（`§5.4`:341-348 用到的 leverage/isolatedWallet/notional/markPrice/unRealizedProfit/totalMarginBalance/availableBalance 等）均属官方 v3 字段，**通过**。

---

### I. 数据保留 —— **P1（清理列不存在）**

**I-1（P1）`§10` 说 `alert_state` 按 `updated_at` 清理，但该表没有 `updated_at` 列。**
- `§10`（开发文档.md:593）："`alert_state` 周期去重表 | 统一 7 天（**按 `updated_at`**）| 每小时清理"。
- 但 `alert_state` DDL（开发文档.md:243-253）只有：`symbol, kind, funding_time, status, fired_at, recovered_at, last_rate, ok_sent`——**没有 `updated_at`**。照此写清理 SQL 会 `no such column: updated_at` 直接报错，或被迫改成按 `fired_at`/`recovered_at`（口径又和文档不符）。
- 建议：二选一——(a) 给 `alert_state` 增加 `updated_at INTEGER NOT NULL` 并在每次状态变更（breach/recover/CAS）时刷新；(b) 把清理口径改成 `MAX(fired_at, IFNULL(recovered_at,fired_at))` 并更新 `§10` 文案。推荐 (a)，与 `§10` 现有文案一致。

**I-2（P2）`wal_checkpoint(TRUNCATE)` 的时机与失败语义未写清。**
- `§10`（:596）"每次清理后执行 `PRAGMA wal_checkpoint(TRUNCATE)`"。问题：①TRUNCATE 需拿到全部锁，若此时有长读事务/写队列繁忙会**静默返回 busy 而不报错**（等于没做）；②checkpoint 应在清理事务 commit **之后**、且最好经同一串行写队列触发，避免与写队列抢锁。建议补一句："清理事务提交后，经串行写队列执行 `wal_checkpoint(TRUNCATE)`，检查返回的 busy 标志，busy 则记 `WARN` 并下轮重试。"
- 其余 `alerts` 90 天(按 `created_at`, 存在)、`funding_history` 7 天(按 `ts`, 存在)、`trade_history` 90 天(按 `trade_time`, 存在)、日志 14 天(Loguru) **口径一致，通过**。

---

### G. SQLite 并发 —— **P2**（设计正确，两处实现细节需补）

**G-1（通过）单写队列 + 复合事务 + WAL 的设计正确。**
`§2.3`（:87-90）"1 个写连接 + `asyncio.Queue` 串行写""复合写（`alert_state`+`alerts`）同事务、事务内严禁混用外部连接"——方向正确。`§6.2`（:381-382）明确 breach 与 recover 两个复合写都在**同一事务**，`alert_state`/`alerts` 边界写清。通过。

**G-2（P2）PRAGMA 是**逐连接**属性，短读连接若不复设 `busy_timeout` 会在 checkpoint 时 `database is locked`。**
- `§2.3 第1条`（:87）说"初始化强制执行 PRAGMA …"，但 `第3条`（:89）读用"短连接"。SQLite 的 `busy_timeout`/`foreign_keys` 是**连接级**设置：只对初始化那个连接生效，每个新的短读连接默认 `busy_timeout=0`。清理时 `wal_checkpoint(TRUNCATE)` 若与读连接并发，读连接会立即报锁。建议补："每条短读连接创建后同样执行 `PRAGMA busy_timeout=5000` 与 `PRAGMA query_only=1`。"

**G-3（P2）防"读事务持写锁"的机制未落到约定。**
- 文档要"读不阻塞事件循环"，但没写死"读连接禁止执行任何 DML、禁止升级为写事务"。建议补约定：读连接 `PRAGMA query_only=1`（见 G-2），且唯一允许写的连接就是串行写队列持有的那一个，任何 request handler 不得直接 `execute(INSERT/UPDATE/DELETE)`。

---

### E. 免打扰跨零点 —— **P2（`start==end` 未定义）**

**E-1（通过）跨零点公式正确。**
`§6.3`（:389）：同日 `start<=t<end`；跨零点 `t>=start or t<end`——**正确**，与 `§5.5`（:355）"支持跨零点 23:00–08:00"一致。`t = hour*60+minute` 以 `Asia/Shanghai`（:387）计，正确。

**E-2（P2）`dnd_start == dnd_end` 未定义语义。**
- `§6.3` 只覆盖 `start<end` 与 `start>end`（:388-389），`start==end` 时两个分支都不命中 → 实际"永不沉默"，但文档**没写**这是"全天不生效"还是"全天生效"。
- 建议：明确 `start==end` 视为"**免打扰未启用**"（与 `dnd_enabled=0` 等价），并在设置接口对该组合做校验/提示，避免用户填 `00:00-00:00` 期望全天静音却失效。

---

### J. WebSocket 契约 —— **P2（"与 DB 列同名"表述过强）**

**J-1（通过）四类帧主干字段与 DB 一致。**
`alert` 帧（:468-470）：`symbol/rate/alert_type/interval_hours/created_at/channels` 均与 `alerts` 表列一致；`positions` 帧（:473-475）`updated_at/total_margin_balance/available_balance/total_unrealized_profit` 与 `account_latest` 一致；`rate` 百分比口径（:481）符合铁律 5。通过。

**J-2（P2）`§8.3` 称"字段名与 DB 列同名"（:459），但 `rates` 帧的 `mark` 与 `next_funding_time` 并非任何表列。**
- `rates` 帧（:462-465）：`symbol/rate` 是 `funding_history` 列，但 `mark`（标记价）、`next_funding_time`（`T`）来自内存 `registry`，**`funding_history` 表并无此两列**；`log` 帧（:478-479）的 `ts/level/module/message/detail` 也不入库（§7.4）。故"与 DB 列同名"是**过度承诺**。
- 建议：把 `:459` 的措辞改为"**核心业务字段与 DB 同义/同名，实时派生字段（mark、next_funding_time、log 全字段）以本契约为准**"，并把四帧字段表定死为前后端生成类型的唯一来源，避免联调各写一套。

---

## 2. 通过项的证据摘要（避免"没查就说通过"）

- **A 单位一致性**：铁律5（:21）"内部一律百分比、只在 `binance/` ×100 一次"；适配层落点 `§9.4`（:564）`binance/parser.py（唯一 ×100 换算处）`；`§6.1`（:368）`sc(x)=round(x*1e4)` 是**定点缩放**（在百分比空间再 ×10000 做整数比较），与"×100 小数转百分比"是两回事，全文未发现第二处 ×100/÷100。`§8.3`（:481）明确 `rate` 为百分比。**未发现隐含再乘除 100。**
- **B funding_time 口径**：`§3.3-3`（:145）"直接用 T、严禁取整/对齐/时区换算"；`§4`（:246）`alert_state.funding_time` 注"币安原始 T"；`§6.2`（:376）去重键用原始 T；`§8.4`（:488）周期动态变化靠 T 自动跟随。**全文无"取整/对齐/时区换算"矛盾表述。**
- **H 权限判据**：`§11.2`（:611-613）`enableReading=true`、`enableFutures=true`、`enableWithdrawals=false`——三条各自单向、无"同时要求 true 又 false"的自相矛盾；`§14 ADR-008`（:666）与之一致。
- **L 自洽性**：表数"仅 10 张"（:62）与 DDL 实际 10 张（:158-301，0..9）一致；`§13` 记录"8张→10张"（:648）；版本头 `v1.0.6`（:4）与变更记录末行 v1.0.6（:653）一致；ADR-007"近10分钟补扫"（:665）与 §7.3（:413）一致；`§4` 引用"§2.1 日志行 & §7.4"（:154）落点存在。**未发现错指。**

---

## 3. 建议的修复优先级

| 优先级 | 项 | 一句话 |
| :--- | :--- | :--- |
| **P0** | K | seed 的 `users` INSERT 缺 `updated_at` → 装完永久登录失败（已复现）；补列 + 启动断言。 |
| **P1** | C-1 | 同周期"恢复后再越线"死区：不告警也不显示；需允许回切 breached 或写入 ADR。 |
| **P1** | F-2 | `userTrades` 必须带 `symbol`，账户级"近 7 天 50 条"取数在官方接口下不成立，权重会爆。 |
| **P1** | I-1 | `§10` 按 `updated_at` 清理 `alert_state`，但该列不存在，清理 SQL 必报错。 |
| **P1** | D-2/D-3 | `ok_sent` 在发送成功前置位 + 10 分钟补扫窗口 → 仍可能长亮灯；改"认领+投递分两态"。 |
| P2 | C-2/C-3、D-4、E-2、F-3/F-4、G-2/G-3、J-2 | 见各节。 |

---

## 4. 压测/回放脚本自证（真实输出，非编造）

三份脚本均**真实可运行**（Python 3.13.3，纯标准库）。以下为用户可复现的真实回显摘要：

**mock_market.py（手写 RFC6455 WS 服务，无第三方依赖）**
```
$ python mock_market.py --port 8765 --selftest
[serve] ws://127.0.0.1:8765
[ws] client connected ('127.0.0.1', 59063) (total=1)
SELFTEST frame 0: n_symbols=3 first={'e': 'markPriceUpdate', ..., 's': 'BTCUSDT',
   'r': '-0.02150000', 'T': 1796938644000}
SELFTEST PASS
```
费率 `r` 用币安原生**小数** `-0.02150000`（= -2.15%），交由后端适配层 ×100，符合铁律 5。

**loadtest_accounts.py（权重测算）**
```
$ python loadtest_accounts.py --accounts 1 --sweep
单账户权重/分钟 : 200        全账户权重/分钟 : 200.0
  N   权重/分   请求/分  状态
  8      1600     320  OK
  9      1800     360  预警
 12      2400     480  硬超
```
→ 验证 `§3.3-6`（:148）"单账户 200 权重/分钟"**仅对单账户成立**；预警线 1800（≥）在 **N=9** 触发，硬上限 2400 在 **N=12** 触发，文档"超过 8 个活跃账户"（:148）对应预警线判断**基本吻合**（8 个为 1600 安全，第 9 个到 1800）。

**replay_rules.py（规则回放，§4 已贴边界表）**
```
$ python replay_rules.py --selftest
[PASS] basic            [PASS] streak_interrupt   [PASS] cross_cycle
[PASS] recover_then_rebreach   [PASS] ok_cas: first=1 second=0
[PASS] fixed_point: -2.0000000001 sc=-20000 == -2.0 sc=-20000 → 一致
SELFTEST PASS
```

`loadtest_accounts.py --mode live` 亦已对本地 mock REST 实测：发起 16 次请求、读到响应头 `X-MBX-USED-WEIGHT-1M=1234`（证明真实读取超限头逻辑可用）。详见 `qa/` 三脚本源码注释。

---

## 5. 未发现项（明确声明，不凑数）
- A/B/H/L 四类**未发现**问题（见 §2 证据摘要）。
- 未发现"多处 ×100"、未发现"funding_time 取整对齐"、未发现"权限判据自相矛盾"、未发现"章节错指/表数/版本号漂移"。
- 报告未列入的问题即本次未获证据；若第二轮拿到 `backend/` 代码，将按本报告 P0/P1 逐条与实现对照复核。
