#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""loadtest_accounts.py — 多账户 3 秒轮询压测 + 权重消耗测算骨架。

目的：在不打真实币安的前提下，测算 N 个账户按 §3.2 `accounts_sync`
每 3 秒轮询 `positionRisk` + `account` 的分钟级权重消耗，并对
§3.3-6 / §8 的 `X-MBX-USED-WEIGHT-1M` 超限阈值做判断。

两种模式
--------
  --mode calc   （默认）纯计算，不联网。按权重模型输出每分钟 weight 预算、
                实际请求次数、是否触发 1800 降频阈值 / 2400 硬上限。
  --mode live   真实打本地/测试端点（如 mock_market 派生或自建 mock REST），
                从响应头 X-MBX-USED-WEIGHT-1M 读实际值，与 calc 模型对照。

权重模型（来自《开发文档》§3.3-6 与币安官方，可 --weight-* 覆盖）
  positionRisk (v3) = 5
  account      (v3) = 5
  单账户一轮 = 10 权重；3 秒一轮 → 每分钟 20 轮 → 单账户 200 权重/分钟。
  币安 U 本位合约 REST 上限 2400 权重/分钟/IP；文档取 1800 作为降频预警线。

关键结论（脚本会打印）
  * 文档「每 3 秒 200 权重/分钟」只对【单账户】成立；
    N 个账户是 N×200，§3.3-6 的「>8 个活跃账户」判断依据即此。
  * userTrades 若按 60s 补拉，权重另计（默认 order 类权重 5），见 --include-trades。

退出码：0 正常；2 触发硬上限(>=2400)；3 仅触发预警(>=1800)。
"""

import argparse
import asyncio
import json
import sys
import time
import urllib.request

WEIGHT_POSITION_RISK = 5
WEIGHT_ACCOUNT = 5
WEIGHT_USERTRADES = 5      # order 类，官方按 5 计（保守）
BINANCE_HARD_LIMIT_1M = 2400
WARN_LIMIT_1M = 1800


def compute(n_accounts, interval_sec, per_round_weight,
            trades_per_min_weight=0.0, warn=WARN_LIMIT_1M, hard=BINANCE_HARD_LIMIT_1M):
    rounds_per_min = 60.0 / interval_sec
    req_per_account_per_min = 2 * rounds_per_min           # positionRisk + account
    weight_per_account_per_min = per_round_weight * rounds_per_min
    total_req_per_min = req_per_account_per_min * n_accounts
    total_weight_per_min = weight_per_account_per_min * n_accounts + trades_per_min_weight
    return {
        "n_accounts": n_accounts,
        "interval_sec": interval_sec,
        "rounds_per_min": rounds_per_min,
        "req_per_account_per_min": req_per_account_per_min,
        "weight_per_account_per_min": weight_per_account_per_min,
        "total_req_per_min": total_req_per_min,
        "total_weight_per_min": total_weight_per_min,
        "warn": warn,
        "hard": hard,
        "over_warn": total_weight_per_min >= warn,
        "over_hard": total_weight_per_min >= hard,
        # 严格小于阈值（over_warn/over_hard 用 >=），故减 1 避免边界自相矛盾
        "max_accounts_at_warn": int((warn - 1) // weight_per_account_per_min) if weight_per_account_per_min else 0,
        "max_accounts_at_hard": int((hard - 1) // weight_per_account_per_min) if weight_per_account_per_min else 0,
        "suggested_interval_at_warn": _suggest_interval(n_accounts, per_round_weight, trades_per_min_weight, warn),
    }


def _suggest_interval(n, per_round, trades_w, limit):
    """算出压到 limit 内所需的最小轮询间隔（秒）。"""
    per_min_weight_n = per_round * n        # 每秒权重 * N
    if per_min_weight_n == 0:
        return 0.0
    budget = max(limit - trades_w, 1)
    # weight = per_min_weight_n * (60/interval) <= budget  → interval >= 60*per/ budget
    return round(60.0 * per_min_weight_n / budget, 2)


def print_report(r):
    print("=" * 64)
    print(f"账户数 N            : {r['n_accounts']}")
    print(f"轮询间隔            : {r['interval_sec']} s  ({r['rounds_per_min']:.1f} 轮/分钟)")
    print(f"单账户每轮权重      : {r['weight_per_account_per_min']/r['rounds_per_min']:.1f}"
          f"  (positionRisk 5 + account 5)")
    print(f"单账户权重/分钟     : {r['weight_per_account_per_min']:.0f}")
    print(f"单账户请求/分钟     : {r['req_per_account_per_min']:.0f}")
    print("-" * 64)
    print(f"全账户请求次数/分钟 : {r['total_req_per_min']:.0f}")
    print(f"全账户权重/分钟     : {r['total_weight_per_min']:.1f}")
    print(f"预警阈值(1800)      : {'⚠ 已触发，须动态降频' if r['over_warn'] else 'OK'}")
    print(f"硬上限(2400)        : {'❌ 已超，将被 429/封禁' if r['over_hard'] else 'OK'}")
    print(f"预警线下最多账户数  : {r['max_accounts_at_warn']}")
    print(f"硬上限下最多账户数  : {r['max_accounts_at_hard']}")
    print(f"若需压到预警线内，间隔应 >= {r['suggested_interval_at_warn']} s")
    print("=" * 64)
    if r["over_hard"]:
        print("判定：超硬上限 → 须立即降频/分摊账户，退出码 3->2")
    elif r["over_warn"]:
        print("判定：超预警线 → 建议动态降频（文档 §3.3-6 自动降频逻辑应生效）")
    else:
        print("判定：预算安全")


# --------------------------------------------------------------------------- #
# live 模式：真实打端点，读 X-MBX-USED-WEIGHT-1M
# --------------------------------------------------------------------------- #
async def _http_get(url, headers, timeout=5.0):
    """标准库同步 GET（放线程里跑）。返回 (status, headers, body)。"""
    def _do():
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, dict(resp.headers), resp.read(2048)
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), e.read(2048)
        except Exception as e:  # noqa: BLE001
            return 0, {}, str(e).encode()
    return await asyncio.to_thread(_do)


async def run_live(args, r):
    """对 base_url 打 n_accounts * rounds 次请求，统计实测权重头。"""
    print(f"\n[live] base_url={args.base_url}  账户数={args.n_accounts}  间隔={args.interval_sec}s"
          f"  时长={args.duration}s")
    print("[live] 说明：此模式打的是【测试端点】，请指向本地 mock REST 或自建 lab，"
          "不要指向实盘生产 Key。")
    paths = args.paths.split(",") if args.paths else ["/fapi/v3/positionRisk", "/fapi/v3/account"]
    t_end = time.time() + args.duration
    req_count = 0
    max_used = 0
    weights_seen = []
    while time.time() < t_end:
        round_tasks = []
        for acc in range(args.n_accounts):
            for p in paths:
                url = args.base_url.rstrip("/") + p
                hdr = {"X-MBX-APIKEY": f"LOADTEST-ACC-{acc}"}
                round_tasks.append(_http_get(url, hdr))
        results = await asyncio.gather(*round_tasks)
        req_count += len(results)
        for status, headers, _body in results:
            used = headers.get("X-MBX-USED-WEIGHT-1M") or headers.get("x-mbx-used-weight-1m")
            if used:
                try:
                    u = int(used)
                    weights_seen.append(u)
                    max_used = max(max_used, u)
                except ValueError:
                    pass
        await asyncio.sleep(args.interval_sec)
    print(f"[live] 实际请求次数={req_count}")
    print(f"[live] 观测 X-MBX-USED-WEIGHT-1M 最大值={max_used} 样本数={len(weights_seen)}")
    if max_used >= BINANCE_HARD_LIMIT_1M:
        print("[live] ❌ 触达硬上限 2400")
    elif max_used >= WARN_LIMIT_1M:
        print("[live] ⚠ 触达预警线 1800")
    else:
        print("[live] OK（未触线；端点若为本地 mock 无真实权重头则此值恒为 0）")
    print(f"[live] calc 模型预测全账户权重/分钟={r['total_weight_per_min']:.0f}")


def main():
    ap = argparse.ArgumentParser(description="多账户 3s 轮询权重压测骨架")
    ap.add_argument("--mode", choices=["calc", "live"], default="calc")
    ap.add_argument("--accounts", "--n", dest="n_accounts", type=int, default=1)
    ap.add_argument("--interval", dest="interval_sec", type=float, default=3.0)
    ap.add_argument("--weight-position-risk", type=int, default=WEIGHT_POSITION_RISK)
    ap.add_argument("--weight-account", type=int, default=WEIGHT_ACCOUNT)
    ap.add_argument("--include-trades", action="store_true",
                    help="计入 userTrades 每 60s 补拉（每账户 +5 权重/分钟）")
    ap.add_argument("--sweep", action="store_true", help="输出账数 1..20 的预算表")
    ap.add_argument("--base-url", default="http://127.0.0.1:8766")
    ap.add_argument("--paths", default=None, help="逗号分隔，默认两个 v3 端点")
    ap.add_argument("--duration", type=float, default=12.0)
    ap.add_argument("--json", action="store_true", help="以 JSON 输出 calc 结果")
    args = ap.parse_args()

    per_round = args.weight_position_risk + args.weight_account
    trades_w = 0.0
    if args.include_trades:
        # 每账户每 60s 拉一次 userTrades → 每账户 (5) 权重/分钟
        trades_w = WEIGHT_USERTRADES * (60.0 / 60.0) * args.n_accounts

    r = compute(args.n_accounts, args.interval_sec, per_round, trades_w)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print_report(r)

    if args.sweep:
        print("\n账户数 → 每分钟权重（间隔=%ss）:" % args.interval_sec)
        print(f"{'N':>3} {'权重/分':>10} {'请求/分':>10}  状态")
        for n in range(1, 21):
            rr = compute(n, args.interval_sec, per_round, trades_w)
            st = "硬超" if rr["over_hard"] else ("预警" if rr["over_warn"] else "OK")
            print(f"{n:>3} {rr['total_weight_per_min']:>10.0f} {rr['total_req_per_min']:>10.0f}  {st}")

    if args.mode == "live":
        asyncio.run(run_live(args, r))

    if r["over_hard"]:
        sys.exit(2)
    if r["over_warn"]:
        sys.exit(3)
    sys.exit(0)


if __name__ == "__main__":
    main()
