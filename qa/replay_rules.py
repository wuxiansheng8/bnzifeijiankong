#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""replay_rules.py — 告警规则回放器（人工核对状态机）。

把一串 (symbol, rate, T) 帧喂给 §6 的规则引擎，逐帧打印判定结果，
用于人工核对三条核心规则：
  * 同周期只报 1 次（去重键 (symbol, kind, funding_time)）
  * 恢复需连续 2 帧成立
  * 跨周期（T 变化）重新评估

引擎实现严格对照《开发文档》：
  §6.1  sc(x)=round(x*10000)；neg_breach sc(rate)<=sc(neg_thr)；
        neg_recover sc(rate)>=sc(neg_thr*recovery_ratio)（连续2帧）；
        pos 同理。
  §6.2  去重键已存在→静默冷却；不存在且越线→同事务写 alert_state+alerts；
        连续2帧恢复→status=recovered + alerts(recover)，仅发 TG 不碰 FlashDuty。

用法
----
  python replay_rules.py                 # 跑内置 5 组边界序列
  python replay_rules.py --case basic
  python replay_rules.py --jsonl frames.jsonl   # 每行 {"symbol","rate","T","interval_hours"}
  python replay_rules.py --stdin          # 从标准输入读同上 JSONL
  python replay_rules.py --selftest       # 断言内置用例结果，返回码 0=通过

帧 JSONL 例：
  {"symbol":"BTCUSDT","rate":-2.15,"T":1765033200000,"interval_hours":8}
"""

import argparse
import json
import sys

# --------------------------------------------------------------------------- #
# 定点比较（§6.1）
# --------------------------------------------------------------------------- #
def sc(x: float) -> int:
    """百分比 -> 万分之一整数。注意：Python round 为银行家舍入，
    若需严格四舍五入见文末 note。文档原文即 round(x*1e4)。"""
    return int(round(x * 10000))


class RuleEngine:
    """无副作用纯逻辑引擎 + 内存态（对应 alert_state 表）。"""

    def __init__(self, neg_threshold=-2.0, pos_threshold=None, recovery_ratio=0.75):
        self.neg_threshold = neg_threshold
        self.pos_threshold = pos_threshold
        self.recovery_ratio = recovery_ratio
        # key: (symbol, kind, funding_time) -> {"status","streak","ok_sent"}
        self.state = {}

    # --- 判定原语 ---
    def neg_breach(self, rate):
        return sc(rate) <= sc(self.neg_threshold)

    def pos_breach(self, rate):
        return self.pos_threshold is not None and sc(rate) >= sc(self.pos_threshold)

    def neg_recover(self, rate):
        return sc(rate) >= sc(self.neg_threshold * self.recovery_ratio)

    def pos_recover(self, rate):
        return self.pos_threshold is not None and sc(rate) <= sc(self.pos_threshold * self.recovery_ratio)

    # --- 单帧评估 ---
    def feed(self, symbol, rate, T, interval_hours=None):
        """喂一帧，返回事件列表 [{action, kind, symbol, rate, T, ...}]。"""
        events = []
        now_checks = [
            ("neg", self.neg_breach(rate), self.neg_recover(rate)),
            ("pos", self.pos_breach(rate), self.pos_recover(rate)),
        ]
        for kind, breach, recover in now_checks:
            # pos 通道未启用时跳过
            if kind == "pos" and self.pos_threshold is None:
                continue
            key = (symbol, kind, T)
            st = self.state.get(key)

            if st is None:
                if breach:
                    self.state[key] = {"status": "breached", "streak": 0, "ok_sent": 0}
                    events.append({
                        "action": "BREACH",
                        "kind": kind, "symbol": symbol, "rate": rate, "T": T,
                        "alert_type": f"breach_{kind}",
                        "note": "新周期首次越线 → 写 alert_state+alerts，入队 TG+FlashDuty",
                    })
                else:
                    events.append({"action": "IDLE", "kind": kind, "symbol": symbol,
                                   "rate": rate, "T": T, "note": "未越线，忽略"})
                continue

            if st["status"] == "breached":
                if recover:
                    st["streak"] += 1
                    if st["streak"] >= 2:
                        st["status"] = "recovered"
                        st["streak"] = 0
                        events.append({
                            "action": "RECOVER",
                            "kind": kind, "symbol": symbol, "rate": rate, "T": T,
                            "alert_type": "recover",
                            "note": "连续2帧恢复成立 → status=recovered + alerts(recover)，仅发 TG",
                        })
                    else:
                        events.append({
                            "action": "RECOVER_WAIT",
                            "kind": kind, "symbol": symbol, "rate": rate, "T": T,
                            "note": f"恢复第 {st['streak']}/2 帧，继续观察",
                        })
                else:
                    if st["streak"]:
                        events.append({"action": "STREAK_RESET", "kind": kind, "symbol": symbol,
                                       "rate": rate, "T": T, "note": "恢复中断，连续计数清零"})
                    st["streak"] = 0
                    events.append({
                        "action": "COOLDOWN",
                        "kind": kind, "symbol": symbol, "rate": rate, "T": T,
                        "note": "同周期已报且仍在越线 → 静默冷却跳过",
                    })
            elif st["status"] == "recovered":
                # 文档 §6.2 判据：记录已存在即视为已报，静默冷却
                if breach:
                    events.append({
                        "action": "SKIP_EXISTS",
                        "kind": kind, "symbol": symbol, "rate": rate, "T": T,
                        "note": "同周期已恢复后再次越线：记录已存在→按文档被冷却静默（★见审计 C-3 歧义）",
                    })
                else:
                    events.append({"action": "IDLE_RECOVERED", "kind": kind, "symbol": symbol,
                                   "rate": rate, "T": T, "note": "已恢复且未再越线"})
        return events

    # --- 供启动补扫/20s 关灯模拟 ---
    def ok_claim(self, symbol, kind, T):
        """模拟 §7.3 原子 CAS：UPDATE ... WHERE ok_sent=0, rowcount==1 才发 Ok。"""
        st = self.state.get((symbol, kind, T))
        if st is None:
            return 0
        if st["ok_sent"] == 0:
            st["ok_sent"] = 1
            return 1
        return 0


# --------------------------------------------------------------------------- #
# 内置用例
# --------------------------------------------------------------------------- #
T0 = 1765033200000           # 某 8h 结算周期
T1 = T0 + 8 * 3600 * 1000    # 下一周期

CASES = {
    # 1) 基准：越线→冷却→恢复需2帧
    "basic": [
        ("BTCUSDT", -2.15, T0),
        ("BTCUSDT", -2.30, T0),   # 同周期更深 → 冷却
        ("BTCUSDT", -1.40, T0),   # 恢复第1帧
        ("BTCUSDT", -1.40, T0),   # 恢复第2帧 → RECOVER
        ("BTCUSDT", -1.40, T0),   # 已恢复，IDLE
    ],
    # 2) 恢复1帧→再越线→恢复2帧（计数是否被越线打断）
    "streak_interrupt": [
        ("BTCUSDT", -2.15, T0),
        ("BTCUSDT", -1.40, T0),   # 恢复第1帧
        ("BTCUSDT", -2.50, T0),   # 又越线 → streak 清零
        ("BTCUSDT", -1.40, T0),   # 恢复第1帧(重置后)
        ("BTCUSDT", -1.40, T0),   # 恢复第2帧 → RECOVER
    ],
    # 3) 越线→跨周期（T 变化，未恢复）
    "cross_cycle": [
        ("BTCUSDT", -2.15, T0),
        ("BTCUSDT", -2.40, T0),   # 冷却
        ("BTCUSDT", -2.15, T1),   # 新 T → 重新 BREACH
        ("BTCUSDT", -2.40, T1),   # 新周期冷却
    ],
    # 4) 越线→恢复→同周期再越线（文档判据下的歧义）
    "recover_then_rebreach": [
        ("BTCUSDT", -2.15, T0),
        ("BTCUSDT", -1.40, T0),
        ("BTCUSDT", -1.40, T0),   # RECOVER
        ("BTCUSDT", -2.60, T0),   # 同周期再越线 → SKIP_EXISTS（是否应重报？）
        ("BTCUSDT", -1.40, T0),
    ],
    # 5) 正负双通道 + 正阈值留空
    "dual_channel": [
        ("ETHUSDT", 2.20, T0),    # pos 越线
        ("ETHUSDT", 2.30, T0),    # pos 冷却
        ("ETHUSDT", -2.20, T0),   # neg 越线（不同 kind → 可再报）
    ],
}


def run_case(name, frames, engine=None, verbose=True):
    engine = engine or RuleEngine()
    if verbose:
        print(f"\n=== CASE: {name} ===")
        print(f"{'#':>2} {'symbol':<10} {'rate%':>7} {'T':>14}  events")
    for i, (sym, rate, T) in enumerate(frames, 1):
        evs = engine.feed(sym, rate, T)
        if verbose:
            txt = "; ".join(f"{e['action']}({e['kind']})" for e in evs) or "-"
            print(f"{i:>2} {sym:<10} {rate:>7.2f} {T:>14}  {txt}")
            for e in evs:
                if e["action"] not in ("IDLE", "COOLDOWN"):
                    print(f"      └ {e['action']}: {e['note']}")
    return engine


def selftest():
    ok = True

    def check(name, frames, expect_actions):
        eng = RuleEngine()
        got = []
        for sym, rate, T in frames:
            for e in eng.feed(sym, rate, T):
                if e["action"] in ("BREACH", "RECOVER", "SKIP_EXISTS", "STREAK_RESET"):
                    got.append(e["action"])
        status = "PASS" if got == expect_actions else "FAIL"
        if got != expect_actions:
            ok = False
        print(f"[{status}] {name}: got={got} expect={expect_actions}")

    check("basic", CASES["basic"], ["BREACH", "RECOVER"])
    check("streak_interrupt", CASES["streak_interrupt"],
          ["BREACH", "STREAK_RESET", "RECOVER"])
    check("cross_cycle", CASES["cross_cycle"], ["BREACH", "BREACH"])
    check("recover_then_rebreach", CASES["recover_then_rebreach"],
          ["BREACH", "RECOVER", "SKIP_EXISTS"])

    # 20s 关灯 CAS 抢占：两次抢占只有一次成功
    eng = RuleEngine()
    eng.feed("BTCUSDT", -2.15, T0)
    c1 = eng.ok_claim("BTCUSDT", "neg", T0)
    c2 = eng.ok_claim("BTCUSDT", "neg", T0)
    cas_ok = (c1, c2) == (1, 0)
    print(f"[{'PASS' if cas_ok else 'FAIL'}] ok_cas: first={c1} second={c2} (期望 1,0)")
    ok = ok and cas_ok

    # 定点边界："不抖动" 的正确判据 = 与 -2.0 判定完全一致（都 sc=-20000），
    # 而不是"不越线"。§3.3/§12 的本意是消除浮点抖动引起的时有时无。
    eng_a = RuleEngine(neg_threshold=-2.0)
    eng_b = RuleEngine(neg_threshold=-2.0)
    act_a = [e["action"] for e in eng_a.feed("X", -2.0000000001, T0) if e["action"] != "IDLE"]
    act_b = [e["action"] for e in eng_b.feed("X", -2.0, T0) if e["action"] != "IDLE"]
    same = sc(-2.0000000001) == sc(-2.0) and act_a == act_b
    print(f"[{'PASS' if same else 'FAIL'}] fixed_point: -2.0000000001 sc={sc(-2.0000000001)} "
          f"== thr sc={sc(-2.0)}，判定 {act_a} vs {act_b} "
          f"→ {'与 -2.0 一致(期望)' if same else '不一致(抖动)'}")
    ok = ok and same

    print("\nSELFTEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="告警规则回放器")
    ap.add_argument("--case", choices=list(CASES), default=None)
    ap.add_argument("--jsonl", default=None, help="帧 JSONL 文件")
    ap.add_argument("--stdin", action="store_true", help="从 stdin 读帧 JSONL")
    ap.add_argument("--neg", type=float, default=-2.0)
    ap.add_argument("--pos", type=float, default=None)
    ap.add_argument("--ratio", type=float, default=0.75)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        sys.exit(selftest())

    frames = None
    if args.jsonl:
        with open(args.jsonl, "r", encoding="utf-8") as f:
            frames = [json.loads(l) for l in f if l.strip()]
        frames = [(r["symbol"], float(r["rate"]), int(r["T"])) for r in frames]
    elif args.stdin:
        frames = [json.loads(l) for l in sys.stdin if l.strip()]
        frames = [(r["symbol"], float(r["rate"]), int(r["T"])) for r in frames]

    if frames is not None:
        eng = RuleEngine(args.neg, args.pos, args.ratio)
        print(f"config: neg={args.neg} pos={args.pos} ratio={args.ratio}")
        print(f"{'#':>2} {'symbol':<10} {'rate%':>7} {'T':>14}  events")
        for i, (sym, rate, T) in enumerate(frames, 1):
            evs = eng.feed(sym, rate, T)
            txt = "; ".join(f"{e['action']}({e['kind']})" for e in evs) or "-"
            print(f"{i:>2} {sym:<10} {rate:>7.2f} {T:>14}  {txt}")
        return

    if args.case:
        run_case(args.case, CASES[args.case], RuleEngine(args.neg, args.pos, args.ratio))
        return

    # 全跑
    for name, fr in CASES.items():
        run_case(name, fr, RuleEngine(args.neg, args.pos, args.ratio), verbose=True)
    print("\n提示：★ 表示文档判据下需要人工确认的歧义点，详见 audit-report-doc.md C/I 项。")


if __name__ == "__main__":
    main()
