# backend 代码审计报告（第二轮 · 逻辑红队）

> 审计对象：`C:\Users\moshe\Desktop\bnzifeijiankong\backend\app\`（全部 .py，共 40 个模块）
> 审计方式：逐文件通读 + 关键结论用**真实运行代码**复现（Python 3.13.3 / SQLite 3.49.1 / FastAPI 0.111.0）
> 对照基准：《开发文档》v1.0.6（第一轮报告 `qa/audit-report-doc.md`）
> 铁律：**只审不改**。本报告未修改 backend/ 任何文件。
> 结论口径：`P0`=阻断（装不起来/核心功能全废）；`P1`=应修（功能错误/契约不符）；`P2`=可选（健壮性/文案）。

---

## 0. 总表

| 编号 | 文件:行 | 问题 | 严重度 | 修法（摘要） |
| :--- | :--- | :--- | :--- | :--- |
| C1 | db.py:12 / 全体 repository:5 / bootstrap_check.py:2 | `write_connection` 是模块级全局，各模块 `from app.db import write_connection` **导入时绑定 None**；`initialize_database()` 的 `global` 重绑只改 `app.db`，各模块副本仍为 None → 全部写入 `AttributeError`，`check_foreign_keys()` 使**应用启动即崩**（已实测） | **P0** | 改用 `import app.db as db` + 运行时 `db.write_connection`，或提供 `get_write_conn()` 访问器 |
| C2 | db.py:47-62（execute_write 零调用）；全 repository 直接 `write_connection.execute` 同步写 | 文档 §2.3「单写队列」完全未落地：`execute_write()` **全项目 0 次调用**，所有写在事件循环里同步执行 | P1 | 所有写经 `execute_write(...)` 投递；或明确改为线程池 + 队列 |
| C3 | evaluator.py:131-135 | `insert_alert_state()` 与 `insert_alert()` 各自 `commit()`，**非同一事务**；实测崩溃/异常后残留孤儿 `alert_state`（state=1, alerts=0） | P1 | 用同一 `conn` + 显式 `BEGIN/COMMIT/ROLLBACK` 包住两写 |
| C4 | evaluator.py:99-105 | `if existing: return` 只判存在不看 `status`；「越线→恢复→同周期再越线」被静默跳过，叠加 overview 只取 breached → 监控死区 | P1 | 分支判断 status，或允许 recovered→breached 回切 |
| C5 | notifier_worker.py:43,215-245 / alerts_repo.py:138-151 | ①`mark_ok_sent` 在**发送前**置 1，发送失败/崩溃则永不再补 → 长亮灯；②启动补扫仅 10 分钟窗口，停机>10min 扫不到；③补扫不筛 `status='breached'` 也不区分是否真发过 Critical → DND 静音项会误发 Ok | P1 | CAS 拆分「认领/投递成功」+ 扫描全量 `ok_sent=0 AND status='breached' AND critical_sent=1` |
| C6 | api/health.py:63 | `return {...}, 503` 在 FastAPI **不走 503**，实测返回 `200` + body 为 `[{...},503]` 数组；`/api/ready` 的 503/降级语义失效（影响 install/upgrade 回滚判定） | P1 | 改 `from fastapi.responses import JSONResponse; return JSONResponse(status_code=503, content=...)` |
| C7 | binance/rest.py:85-87 | 权重 >1800 仅 `logger.warning`，**无任何降频**；而文档 §3.3-6 / accounts.py:27 docstring 均称"自动动态降频" | P1 | 超阈值时抬高 `sync_interval` 或跳过部分账户，并写回生效 |
| C8 | accounts.py:92-112 | `sync_trades` 对**每个持仓 symbol** 每 60s 调 `userTrades`（权重5）；实测 N=8 账户×20 持仓 → 2400 权重/分**硬超**封禁线 | P1 | 仅对"本次变动 symbol"拉取 + 缓存 60s，禁止全 symbol 轮询 |
| C9 | api/settings.py:109-110 | `pos_threshold` 用 `if req.pos_threshold is not None` 更新 → 传 null（想关闭正费率告警）被当作"未提供"，**永远关不掉** | P1 | 用哨兵区分「不传」与「置空」，或单独 `pos_threshold_enabled` |
| C10 | api/settings.py:68-69,76-77 | 两处裸 `except: pass`，解密失败静默吞，密钥损坏时用户永远看不到真实错误 | P2 | `except Exception as e: logger.warning(...)`，字段返回 `"<decrypt_error>"` |
| C11 | api/ws.py:117-118（及 55/64/89） | `except: pass` 关闭异常静默；建议至少 debug 日志 | P2 | 加 `logger.debug` |
| C12 | rules.py:81-86 | `dnd_start == dnd_end` 落入 else 分支 → 实测**全天命中**（全天静音电话），文档未定义此语义 | P2 | `start==end` 显式返回 False（视为未启用）或文档声明 |
| C13 | logging_setup.py:67 | `reversed(...)[-limit:]` 取到的是**最旧** limit 条（实测 [5,4,3,2,1][-3:]=[3,2,1]）；不过 `api/logs.py` 未用它，属潜在坑 | P2 | 应为 `reversed(...)[:limit]` |
| C14 | broadcaster.py:41 | WS 帧顶层 `ts` 用 `asyncio.get_event_loop().time()*1000`（**单调时钟**，非 Unix ms），违反 §8.3 契约 | P2 | 改 `int(time.time()*1000)` |
| C15 | evaluator.py:188 | 恢复记录 `threshold = state["last_rate"]` 把"越线时费率"当阈值写进 `alerts.threshold`，语义错误 | P2 | 传真实配置阈值 |
| C16 | parser.py:24-26 | `funding_time % 60000 != 0` 抛异常，会让**整帧**（全市场数组）被丢弃/记错；单合约异常拖垮整个 tick | P2 | 跳过该合约并 WARN，不 raise |
| C17 | api/auth.py:30-42 | 登录限流把**每次尝试（含成功）**都计数且成功后不清零 → 15 分钟内成功登录 5 次即被 429 | P2 | 仅失败计数，成功清零 |
| C18 | api/auth.py:136 | 新密码按**字符**数校验 8-72，bcrypt 限制是 **72 字节**；多字节中文可超 72 字节被截断 | P2 | 改 `len(p.encode('utf-8'))` 校验字节 |
| C19 | api/auth.py:102 | Cookie `secure=False`（文档称生产改 True），当前明文传输会话 | P2 | 生产环境置 True（或按 `request.url.scheme` 判断） |
| C20 | db.py:273-283 | seed 有 `updated_at`（好），但**无 `SELECT COUNT(*)` 断言**；若 seed 异常静默失败，仍会装完登录不了 | P2 | seed 后断言 `COUNT(users)==1` 否则 FATAL |
| C21 | db.py:204 | `alert_state` **已含** `updated_at`（默认0），housekeeping 按 `updated_at` 清理**可正常工作** | 通过 | 无需改 |
| C22 | market_ws.py:138,189 | WS 首帧可能在 `funding_meta` 完成前用默认 8h，导致周期短暂错误（自愈） | P2 | 首帧前等 meta 就绪或标注 unknown |

> 一票否决：**C1**。它让应用**无法启动**（bootstrap_check 抛 AttributeError），且即使绕过也**所有写入失效**。

---

## 1. 逐条展开

### C1 — P0：`write_connection` 陈旧绑定，应用启动即崩（已用真实代码复现）

**现象**
`db.py:12` 定义模块级全局 `write_connection = None`；`initialize_database()`（db.py:291-298）用 `global write_connection; write_connection = get_connection(...)` 重新绑定。但**全部 6 个 repository、bootstrap_check、housekeeping、auth 均在模块顶层 `from app.db import write_connection`**——from-import 在**导入时**就把那个值（`None`）拷贝进本模块命名空间。之后 `db` 模块的 `global` 重绑**不会**同步到这些副本。

**证据（真实运行，非推演）**
```
app.db.write_connection      = None
alerts_repo.write_connection = None       ← 导入时拷贝的 None
同一对象? True
```
`initialize_database()` 之后：
```
初始化后 db.write_connection = <sqlite3.Connection ...>
初始化后 ar.write_connection = None
是否同一对象 is: False
--- 真实调用 AlertsRepository.insert_alert_state() ---
=> 失败: AttributeError 'NoneType' object has no attribute 'execute'
```
更致命的是启动链（`main.py:43 → bootstrap_check.check_foreign_keys`）：
```
--- 模拟 lifespan 第43行 check_foreign_keys() ---
=> 失败: AttributeError 'NoneType' object has no attribute 'execute'
```
即 **uvicorn 启动 lifespan 时直接抛异常 → 应用起不来**。现有 13 个测试全过（`pytest -q → 13 passed`）却漏掉，因为测试自行建临时库、从未走 `initialize_database()+repository` 的集成路径。

**为什么是 bug**
1. 这是最典型的 Python `from-import` 快照陷阱；文档 §2.3 的单连接设计本意没错，错在模块间用值导入共享可变全局。
2. 影响面：`alerts_repo / accounts_repo / settings_repo / funding_repo / positions_repo / trades_repo / account_balance_repo / bootstrap_check / housekeeping / api.auth`——**所有写路径 + 启动自检**全灭。

**具体改法（可直接粘贴，二选一）**

方案 A（最小改动，推荐）：仓库/服务改用**模块属性**访问
```python
# 各 repository / service 顶部：
import app.db as db          # 替代 from app.db import write_connection
...
# 所有 write_connection.execute(...) 改为：
db.write_connection.execute(...)
# 或封装访问器：
def wconn(): return db.write_connection
```
方案 B：在 `db.py` 提供访问器并全局替换
```python
# db.py
def get_write_conn() -> sqlite3.Connection:
    """运行时取当前写连接（避免 from-import 快照）"""
    if write_connection is None:
        raise RuntimeError("write connection not initialized")
    return write_connection
```
然后 `bootstrap_check.py:11`、各 repo 内 `write_connection.execute` → `get_write_conn().execute`（`from app.db import get_write_conn` 是**函数**，函数体运行时读全局，安全）。
> 建议同时补一条集成测试：`initialize_database` 后 `check_foreign_keys()` 与任一 `insert_*` 均不抛异常。

---

### C2 — P1：单写队列形同虚设，写操作同步阻塞事件循环

**证据**
- `db.py:47 async def execute_write(...)` 定义存在，但 `grep 'execute_write('` 结果：**除定义处外 0 次调用**。
- 所有 repository 直接 `write_connection.execute(...); write_connection.commit()`（如 alerts_repo.py:16-24、positions_repo.py:18-46）——同步阻塞，运行在 FastAPI 事件循环线程里。

**为什么是 bug**
文档 §2.3-2/§2.3-3 承诺"所有写经 asyncio.Queue 串行执行、读走线程池不阻塞事件循环"。实际：写全部同步跑在事件循环上，`positions_repo.upsert_positions` 每 3s 对每账户"先 DELETE 再逐行 INSERT"、`housekeeping` 批量 DELETE，均会**阻塞整个事件循环**（连带 WS 心跳、行情处理、3s 同步）。虽因 `execute+commit` 之间无 `await` 而较少触发 `database is locked`，但"单写队列"的核心承诺与可扩展性目标未达成。

**修法**
```python
# repository 内改为可被队列包裹的纯函数，由调用方投递：
await execute_write(AlertsRepository._insert_alert_sync, ...)
# 或 db 侧提供装饰器，把同步写放进 write_worker（单线程）执行，不占事件循环
```

---

### C3 — P1：`alert_state` 与 `alerts` 非同一事务（已实测孤儿）

**现象** `evaluator.py:131-135`：
```python
AlertsRepository.insert_alert_state(symbol, kind, funding_time, now, rate)   # 内部 commit()
AlertsRepository.insert_alert(symbol, rate, ..., now)                        # 内部 commit()
```
两次独立 `commit()`。实测：
```
insert_alert_state 后: alert_state 行数 = 1 , alerts 行数 = 0
模拟 insert_alert 失败后 → alert_state=1 行(已提交), alerts=0 行 → 孤儿 state，非原子
```
**为什么是 bug** 文档 §6.2 / §2.3-4 明文要求"写 `alert_state` + `alerts` 在同一事务、事务内严禁混用外部连接"。当前崩溃窗口导致"有 state 无 alert 记录"（历史缺一条），或反之会重复告警。**修复后**还要注意 `handle_recovery`（evaluator.py:185-194）同样是 `update_alert_state_recovered` + `insert_alert` 两次提交，同一缺陷。

**修法**
```python
# 在 AlertsRepository 增加同一连接的事务封装：
@staticmethod
def breach_txn(symbol, kind, funding_time, fired_at, rate, interval_hours, threshold, alert_type, channels):
    conn = db.get_write_conn()
    try:
        conn.execute("BEGIN")
        conn.execute("INSERT INTO alert_state(...) VALUES(...)")   # 不 commit
        conn.execute("INSERT INTO alerts(...) VALUES(...)")        # 不 commit
        conn.commit()
    except Exception:
        conn.rollback()
        raise
```
`handle_breach` / `handle_recovery` 改为调用该事务封装（一次调用、一次提交）。

---

### C4 — P1：去重只判存在不看 status（确认 lead 预判）

**证据** `evaluator.py:99-105`：
```python
existing = AlertsRepository.get_alert_state(conn, symbol, kind, funding_time)
if existing:
    return      # 只判存在，不判 status
```
**为什么是 bug** 序列「越线→连续2帧恢复(status=recovered)→同周期更深越线」：记录已存在 → 直接 return，**不再告警**；而 `overview.get_breached_alerts()`（overview.py:24→alerts_repo.py:127-135）只 `WHERE status='breached'`，该行此时是 `recovered` → **总览卡片也不显示**。与第一轮 C-1 完全一致，代码已证实。

**修法（推荐允许回切）**
```python
if existing:
    if existing["status"] == "breached":
        return                                   # 本周期已报且在越线，冷却
    # status == 'recovered'：同周期再次越线 → 重新置 breached 并报
    AlertsRepository.rebreach_txn(symbol, kind, funding_time, now, rate)  # UPDATE status='breached', fired_at=now + INSERT alerts
    # 然后照常入队/广播
```
并让 overview 的"已触发"取数 = 每 symbol 当前 T 且 `status IN ('breached')`（回切后即恢复显示）。

---

### C5 — P1：FlashDuty Ok 三处缺陷（确认 lead 预判②③）

**证据**
1. `notifier_worker.py:222-243`：先 `updated = mark_ok_sent(...)`（CAS 置 `ok_sent=1` 并 commit），**然后**才 `await notifier.send_ok(...)`。发送失败只 `logger.error`，`ok_sent` 已是 1 → 无任何重试路径 → **平台侧 Critical 永不关灯**（长亮）。
2. `alerts_repo.py:138-151 get_pending_ok(minutes_ago=10)`：`WHERE ok_sent=0 AND fired_at >= now-10min`。**停机 >10 分钟后重启，旧记录永远扫不到** → 长亮。与文档"彻底杜绝长亮灯"矛盾。
3. 同函数**不筛 `status='breached'`**，也不判断是否真发过 Critical。DND 静音项（`channels.flashduty="muted_dnd"`，从未发 Critical，`ok_sent` 恒为 0）会被启动补扫**误发一个无对应告警的 Ok**。

**修法**
```sql
-- alert_state 增加列：ok_claimed_at INTEGER, ok_delivered_at INTEGER, critical_sent INTEGER NOT NULL DEFAULT 0
-- 抢占（CAS 只做认领，不改 ok_sent）：
UPDATE alert_state SET ok_claimed_at=? WHERE symbol=? AND kind=? AND funding_time=?
  AND ok_sent=0 AND (ok_claimed_at IS NULL OR ok_claimed_at < ?-300000);   -- 5min 超时可重抢
-- 发送成功后再：UPDATE ... SET ok_sent=1, ok_delivered_at=? WHERE ...
-- 启动补扫：WHERE ok_sent=0 AND status='breached' AND critical_sent=1   （去掉 10min 限制）
```

---

### C6 — P1：`/api/ready` 的 503 实际返回 200（已实测）

**证据** `health.py:61-63`：
```python
except Exception as e:
    return {"status": "unavailable", "error": str(e)}, 503
```
实测（FastAPI 0.111.0）：
```
tuple写法: 200 [{"status":"unavailable","error":"boom"},503]
JSONResponse写法: 503 {"status":"unavailable"}
```
**为什么是 bug** FastAPI 里 `return dict` 会被当 JSON body；返回 `(dict, 503)` 元组**不会被识别为状态码**，最终 200 且 body 变成两元素数组。§8.2 要求"DB 异常返回 503"，install.sh/upgrade.sh 又依赖 `/api/ready` 三分支做回滚判定 → **DB 故障时被误判为成功**。`degraded`/`ready` 分支（52-59）是纯 dict 返回 200，本身正确。

**修法**
```python
from fastapi.responses import JSONResponse
...
except Exception as e:
    return JSONResponse(status_code=503, content={"status": "unavailable", "error": str(e)})
```

---

### C7 — P1：权重超限只有日志没有降频（与文档矛盾）

**证据** `rest.py:85-87`：
```python
if weight_used and int(weight_used) > 1800:
    logger.warning(f"High API weight usage: {weight_used}/2400")
```
`accounts.py:27` docstring 写 "Monitor X-MBX-USED-WEIGHT-1M, adjust if >1800"，但**全文件无 adjust 逻辑**。文档 §3.3-6"自动动态降频"未实现。
**修法**：accounts 维护一个 `effective_interval`；当任一响应头 1M 权重 >1800 时，把下轮 `sync_interval` 抬到 `max(current, 6)` 或按比例降频，并 `logger.warning` 记"degraded"。rest.py 把该值暴露给调用方（如 `self.last_weight_1m`）。

---

### C8 — P1：`userTrades` 权重会爆（实测数字）

**证据** `accounts.py:92-108`：`sync_trades` 对 `set(p["symbol"] for p in positions)` **逐个** symbol 调 `get_user_trades(symbol, ..., limit=50)`（权重 5/次），60s 补刷（accounts.py:75）。
按实际口径 `200*N（positionRisk+account） + 5*K*N（每持仓 symbol 每 60s）` 复算：

| N 账户 | K 持仓/账户 | 权重/分 | 状态 |
| --- | --- | --- | --- |
| 8 | 5 | 1800 | 预警 |
| 8 | 20 | **2400** | **硬超(429/封禁)** |
| 8 | 30 | 2800 | 硬超 |

**为什么是 bug** 无 symbol 限流、无缓存，持仓多即线性叠加，把 §3.3-6 的预算吃穿。
**修法**：只对"本次相对上轮**新增/变动的 symbol**"调 `userTrades`；同一 symbol 60s 内不重复；`limit` 仍 50。并对单账户设 symbol 上限（如 20）超出则轮询分批。

---

### C9 — P1：正费率阈值无法关闭

**证据** `settings.py:109-110`：
```python
if req.pos_threshold is not None:
    updates["pos_threshold"] = req.pos_threshold
```
前端"留空表示关闭正费率告警"（§5.5）会提交 `null`，此处 `is not None` 为假 → 跳过 → 数据库旧值保留，**永远关不掉正费率告警**。
**修法**：`SettingsUpdate` 增加 `pos_threshold_set: bool` 或改 `pos_threshold: float | None` 配 `model_fields_set` 判定"字段是否被显式传入"，显式传入 `None` 就 `SET pos_threshold = NULL`。

---

### C10–C22（P2，简述 + 修法）

- **C10 settings.py:68/76**：`except: pass` → 密钥损坏静默。改 `except Exception as e: logger.warning(f"decrypt tg token failed: {e}"); tg_token_masked="<decrypt_error>"`。
- **C11 ws.py:117**：`except: pass`（close 时）→ 加 `logger.debug`。
- **C12 rules.py:81-86**：`start==end` 落入跨零点分支 → 实测全天 True。改：`if start_minutes == end_minutes: return False`（视为未启用），并在 settings 保存时提示。
- **C13 logging_setup.py:67**：`list(reversed(list(log_buffer)))[-limit:]` → 取最旧，改 `[:limit]`（当前 `api/logs.py` 未调用它，故未暴露）。
- **C14 broadcaster.py:41**：`ts` 用 `asyncio.get_event_loop().time()*1000`（单调时钟）→ 改 `int(time.time()*1000)`，符合 §8.3。
- **C15 evaluator.py:188**：`threshold = state["last_rate"]` → 用 `self.evaluator.neg_threshold/pos_threshold` 真实阈值。
- **C16 parser.py:24-26**：`raise ValueError` 会丢弃整帧 → 改为 `logger.warning` 并 `continue` 跳过该合约。
- **C17 auth.py:30-42**：限流把成功也计数 → 改：验证失败才 append；成功时 `login_attempts.pop(username, None)`。
- **C18 auth.py:136**：`len(req.new_password)` 是字符数 → 改 `len(req.new_password.encode("utf-8"))`，与 bcrypt 72 字节对齐。
- **C19 auth.py:102**：`secure=False` → 生产按 HTTPS 置 True。
- **C20 db.py:273-283**：seed 后补断言
  ```python
  if conn.execute("SELECT COUNT(*) FROM users WHERE id=1").fetchone()[0] != 1:
      raise RuntimeError("FATAL: users seed failed, login will be impossible")
  ```
- **C22 market_ws.py:138/189**：meta 未就绪先用 8h → 可接受（下轮自愈），建议首轮 meta 完成后再放开 on_message，或先标 `interval_hours=0/unknown`。

---

## 2. 明确「未发现问题」的项（逐项核对，未凑数）

- **`parser.py` ×100 唯一性（lead 第8项）**：`grep '\* ?100'` 全 backend 仅命中 `parser.py:20,48` 两处（同一函数的流/兜底两分支），`api/ rules/ notifier` **无**任何 ×100/÷100。**通过**。
- **`sc(x)=round(x*1e4)`（lead 第7项）**：`rules.py:11 return round(x * 10000)`，与 §6.1 一致。**通过**。
- **DND 跨零点公式（lead 第7项）**：`rules.py:81-86` 同日 `start<=t<end`、跨零点 `t>=start or t<end`，与 §6.3 一致。**通过**（仅 `start==end` 未定义见 C12）。
- **登录限流按用户名（lead 第9项）**：`auth.py:17 login_attempts=defaultdict(list)` 以 `username` 为 key，**按用户名非 IP**，与 §8.1/ADR-010 一致。**通过**（计数口径见 C17）。
- **Cookie 属性（lead 第9项）**：`auth.py:95-103` `httponly=True, samesite="lax", path="/"`，与 §8.1 一致。**通过**（`secure` 见 C19）。
- **`/api/health` 存活探针**：`health.py:24-30` 恒 200 `{"status":"ok"}`，符合 §8.2。**通过**。
- **`alert_state.updated_at` 与 housekeeping 清理列（lead 第5项）**：`db.py:204` 确实有 `updated_at INTEGER NOT NULL DEFAULT 0`，`insert_alert_state`/`update_alert_state_recovered`/`mark_ok_sent` 均刷新它，`cleanup_old_states` 按 `updated_at` 删除 → **代码层面正常**（第一轮文档 I-1 的缺列问题在代码里已补上）。
- **费率 float 直接比较（lead 第13项）**：`grep 'rate\s*[<>]=?'` 未发现对费率的裸比较，比较全走 `sc()`。**通过**。
- **硬编码路径/端口**：`main.py:173` 端口 8000 为容器内端口（compose 映射，符合 §9.1）；`config.py` DB_PATH/key 走可配置默认值；未发现隐患式硬编码。

---

## 3. 对 lead 预判的核对结论

| lead 预判 | 结论 | 说明 |
| :--- | :--- | :--- |
| ① seed 无 `COUNT(*)` 断言 | **对** | db.py:273-283 只有两条 INSERT，无断言（C20）。 |
| ② evaluator dedup 只判存在不看 status | **对** | evaluator.py:103 `if existing: return`（C4）。 |
| ③ insert_alert_state/insert_alert 无同一事务 | **对** | 两次独立 commit，已实测产生孤儿 state（C3）。 |
| ④ mark_ok_sent 在发送前 + 10min 窗口 | **对（且更严重）** | 还叠加"不筛 breached/critical_sent → DND 项误发 Ok"（C5）。 |
| ⑤ housekeeping 按 updated_at 清 alert_state、是否有该列 | **一半错** | 代码 `alert_state` **已有** `updated_at`（db.py:204），清理正常工作——此处**不是 bug**（文档缺列问题代码已补）。 |
| ⑥ accounts 按 symbol 拉 userTrades 权重爆 | **对** | 实测 N=8/K=20 → 2400 硬超（C8）。 |
| ⑦ sc()/DND 跨零点/ start==end | **对** | sc、跨零点正确；`start==end` 实测全天生效（C12，文档未定义）。 |
| ⑧ ×100 是否只在 parser | **对** | 仅 parser.py:20,48。 |
| ⑨ 限流按用户名 / Cookie 属性 | **对** | 均符合文档（C17/C19 为计数与 secure 细节）。 |
| ⑩ settings 裸 except: pass | **对** | settings.py:68/76（C10）。 |
| ⑪ ws except: pass | **对** | ws.py:117（C11）。 |
| ⑫ /api/ready 三态 | **错（比预判更糟）** | 结构上三态在，但 **503 分支用元组返回→实际 200**，实测证伪（C6）。这是 lead 未点出的新 P1。 |
| ⑬ float 直接比较 / 硬编码 | **对** | 未发现 float 裸比较；无隐患硬编码。 |

**lead 未发现、我新增的 P0：C1（`write_connection` 陈旧绑定 → 启动即崩）**——这是本轮最重的问题，比所有 P1 都靠前。

---

## 4. 复现命令（真实可跑，供复核）

```powershell
cd C:\Users\moshe\Desktop\bnzifeijiankong\backend
$env:WEB_PASS_HASH='x'; $env:JWT_SECRET='y'
# C1：initialize 后 repository 仍 None / bootstrap 崩
python -c "import sys,os,asyncio,tempfile;sys.path.insert(0,os.getcwd());import app.db as db;from app.services.bootstrap_check import check_foreign_keys;
d=tempfile.mkdtemp();asyncio.run(db.initialize_database(os.path.join(d,'t.sqlite'),'admin','H'));
print('db:',db.write_connection);
import app.repository.alerts_repo as ar;print('repo:',ar.write_connection);
check_foreign_keys()"
# C6：/api/ready 503 变 200（已实测：tuple写法 200 / JSONResponse写法 503）
python -c "from fastapi import FastAPI;from fastapi.testclient import TestClient;
a=FastAPI();
a.add_api_route('/r', lambda: ({'status':'x'},503), methods=['GET']);
print(TestClient(a).get('/r').status_code)"      # 输出 200（错误）
# 已有单测（不覆盖集成路径，故全过）
python -m pytest tests -q     # 13 passed（未发现 C1/C3/C6）
```

---

## 5. 修复优先级建议

1. **先修 C1**（P0）：不动它应用根本起不来，其余免谈；修完补 `initialize_database` 集成测试。
2. C3 / C5 / C6 / C8 一组（钱与电话的可靠性）：非原子写、Ok 长亮、ready 误判、权重爆。
3. C2 / C7 / C9：写队列落地、自动降频、正阈值可关。
4. P2 批量收口（C10–C22）。
