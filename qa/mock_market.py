#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mock_market.py — 本地 Mock 币安合约行情 WebSocket 服务。

模拟币安 !markPrice@arr@1s 全市场标记价数组流，用于验证后端
告警「触发 / 恢复 / 冷却 / 跨周期」逻辑。

关键点（与真实币安对齐）：
  * 费率字段 `r` 使用币安原生【小数】口径：-0.0215 表示 -2.15%。
    后端 `binance/` 适配层负责 ×100 转百分比（铁律 5），本 Mock 不做换算。
  * 每帧是一个 JSON 数组，元素形如：
      {"e":"markPriceUpdate","E":<ms>,"s":"BTCUSDT","p":"96234.5",
       "i":"96100.0","P":"96200.0","r":"-0.0215","T":1765033200000}
    其中 `T` = nextFundingTime（毫秒原值，用于冷却去重键）。

实现：纯标准库 asyncio 手写 WebSocket 服务端（RFC6455，仅发文本帧），
无第三方依赖；若本机装了 websockets/aiohttp 也不使用，保证可移植。

用法
-----
  # 1) 静态行情（种子 symbol 不变）
  python mock_market.py --port 8765

  # 2) 回放内置剧本（演示 触发→恢复→同周期再越线→跨周期）
  python mock_market.py --port 8765 --scenario demo --loop

  # 3) 回放自定义 JSON 剧本
  python mock_market.py --port 8765 --scenario scenario.json --loop

  # 4) 实时脚本化注入（另开终端追加 JSON 行即生效）
  python mock_market.py --port 8765 --inject-file inject.jsonl
  echo '{"BTCUSDT":{"rate":-0.0215,"T":1765033200000,"interval_hours":8}}' >> inject.jsonl

  # 5) 自检（起服务 + 连客户端 + 收帧后退出，返回码 0 表示通过）
  python mock_market.py --selftest

scenario.json 格式
------------------
  {"symbols": {"BTCUSDT": {"rate": -0.0215, "T": 1765033200000, "interval_hours": 8, "mark": 96234.5}},
   "steps": [
     {"hold": 3.0, "set": {"BTCUSDT": {"rate": -0.0215, "T": 1765033200000}}},
     {"hold": 2.0, "set": {"BTCUSDT": {"rate": -0.0120}}}
   ]}
"""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import sys
import time

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


# --------------------------------------------------------------------------- #
# 最小 WebSocket 服务端（RFC6455）
# --------------------------------------------------------------------------- #
def _ws_accept(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()


def _ws_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    """构造服务端 → 客户端帧（FIN=1，不加掩码）。"""
    header = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header += n.to_bytes(2, "big")
    else:
        header.append(127)
        header += n.to_bytes(8, "big")
    return bytes(header) + payload


class Client:
    """一个已握手的 WS 客户端。"""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self._alive = True
        self._task = asyncio.create_task(self._read_loop())

    async def _read_loop(self):
        """只读丢弃客户端帧，处理 ping/close，避免缓冲区塞满。"""
        try:
            while self._alive:
                head = await self.reader.readexactly(2)
                opcode = head[0] & 0x0F
                masked = head[1] & 0x80
                ln = head[1] & 0x7F
                if ln == 126:
                    ln = int.from_bytes(await self.reader.readexactly(2), "big")
                elif ln == 127:
                    ln = int.from_bytes(await self.reader.readexactly(8), "big")
                mask = await self.reader.readexactly(4) if masked else None
                data = await self.reader.readexactly(ln) if ln else b""
                if mask:
                    data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
                if opcode == 0x8:  # close
                    break
                if opcode == 0x9:  # ping -> pong
                    self.writer.write(_ws_frame(data, 0xA))
                    await self.writer.drain()
        except Exception:
            pass
        finally:
            self._alive = False

    @property
    def ok(self) -> bool:
        return self._alive and not self.writer.is_closing()

    def send(self, text: str):
        if not self.ok:
            return
        try:
            self.writer.write(_ws_frame(text.encode("utf-8")))
        except Exception:
            self._alive = False

    def close(self):
        self._alive = False
        try:
            self.writer.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# 行情状态机
# --------------------------------------------------------------------------- #
class Market:
    def __init__(self, tick: float):
        self.tick = tick
        self.syms = {}            # symbol -> {rate(str decimal), T(int ms), interval_hours, mark}
        self.clients = set()

    def set(self, sym: str, rate=None, T=None, interval_hours=None, mark=None):
        d = self.syms.setdefault(
            sym, {"rate": "0.00000000", "T": 0, "interval_hours": 8, "mark": 0.0}
        )
        if rate is not None:
            d["rate"] = f"{float(rate):.8f}"     # 币安原生：字符串小数
        if T is not None:
            d["T"] = int(T)
        if interval_hours is not None:
            d["interval_hours"] = int(interval_hours)
        if mark is not None:
            d["mark"] = float(mark)

    def apply_map(self, mapping: dict):
        """{"SYM": {"rate":..,"T":..,"interval_hours":..,"mark":..}, ...}"""
        for sym, params in mapping.items():
            if isinstance(params, dict):
                self.set(sym, **params)
            else:
                self.set(sym, rate=params)

    def frame(self) -> str:
        now = int(time.time() * 1000)
        arr = []
        for sym, d in self.syms.items():
            mark = float(d["mark"]) or 1.0
            arr.append(
                {
                    "e": "markPriceUpdate",
                    "E": now,
                    "s": sym,
                    "p": f"{mark:.4f}",
                    "i": f"{mark * 0.9999:.4f}",
                    "P": f"{mark * 0.99995:.4f}",
                    "r": d["rate"],
                    "T": int(d["T"]),
                }
            )
        return json.dumps(arr, separators=(",", ":"), ensure_ascii=False)


# 内置剧本：演示 触发 → 恢复 → 同周期再越线(应冷却) → 跨周期(应重新触发)
# T0/T1 用未来毫秒时间戳（结算周期标识），与真实币安 nextFundingTime 同义。
def _builtin_scenarios() -> dict:
    now = int(time.time() * 1000)
    T0 = ((now // 1000) + 8 * 3600) * 1000
    T1 = T0 + 8 * 3600 * 1000
    return {
        "demo": {
            "symbols": {
                "BTCUSDT": {"rate": -0.0215, "T": T0, "interval_hours": 8, "mark": 96000.0},
                "ETHUSDT": {"rate": -0.0120, "T": T0, "interval_hours": 8, "mark": 3300.0},
            },
            "steps": [
                {"hold": 3.0, "set": {"BTCUSDT": {"rate": -0.0215, "T": T0}}},   # 越线(neg)
                {"hold": 2.0, "set": {"BTCUSDT": {"rate": -0.0140, "T": T0}}},   # 恢复线内(连续2帧→恢复)
                {"hold": 2.0, "set": {"BTCUSDT": {"rate": -0.0250, "T": T0}}},   # 同周期再越线→冷却跳过
                {"hold": 2.0, "set": {"BTCUSDT": {"rate": -0.0215, "T": T1}}},   # 跨周期新T→重新评估
            ],
        }
    }


# --------------------------------------------------------------------------- #
# 任务
# --------------------------------------------------------------------------- #
async def broadcast_loop(market: Market):
    n = 0
    while True:
        n += 1
        txt = market.frame()
        dead = []
        for c in list(market.clients):
            if c.ok:
                c.send(txt)
            else:
                dead.append(c)
        for c in dead:
            market.clients.discard(c)
        first = next(iter(market.syms.items()), None)
        detail = ""
        if first:
            sym, d = first
            detail = f" | {sym} r={d['rate']} T={d['T']} iv={d['interval_hours']}"
        print(f"[tick {n}] symbols={len(market.syms)} clients={len(market.clients)}{detail}", flush=True)
        await asyncio.sleep(market.tick)


async def scenario_loop(market: Market, scenario: dict, loop: bool):
    symbols = scenario.get("symbols") or {}
    if symbols:
        market.apply_map(symbols)
    steps = scenario.get("steps") or []
    while True:
        for i, step in enumerate(steps):
            if step.get("set"):
                market.apply_map(step["set"])
            print(f"[scenario] step {i + 1}/{len(steps)} set={step.get('set')} hold={step.get('hold', 1)}s", flush=True)
            await asyncio.sleep(float(step.get("hold", 1.0)))
        if not loop:
            print("[scenario] 剧本播放完毕（未加 --loop，行情保持最后一帧）", flush=True)
            return


async def inject_loop(market: Market, path: str):
    """轮询注入文件，追加的每一行 JSON 应用一次。"""
    pos = 0
    print(f"[inject] watching {path}", flush=True)
    while True:
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    f.seek(pos)
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError as e:
                            print(f"[inject] 跳过非法行: {e}: {line!r}", flush=True)
                            continue
                        payload = obj.get("set", obj)
                        market.apply_map(payload)
                        print(f"[inject] applied {payload}", flush=True)
                    pos = f.tell()
        except Exception as e:  # noqa: BLE001
            print(f"[inject] error: {e}", flush=True)
        await asyncio.sleep(0.5)


async def handle_client(reader, writer, market: Market):
    try:
        request = await reader.readuntil(b"\r\n\r\n")
    except Exception:
        writer.close()
        return
    headers = {}
    for line in request.decode("latin-1").split("\r\n")[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    key = headers.get("sec-websocket-key")
    if not key:
        writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        return
    resp = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {_ws_accept(key)}\r\n"
        "\r\n"
    )
    writer.write(resp.encode())
    await writer.drain()
    client = Client(reader, writer)
    market.clients.add(client)
    peer = writer.get_extra_info("peername")
    print(f"[ws] client connected {peer} (total={len(market.clients)})", flush=True)


# --------------------------------------------------------------------------- #
# 自检
# --------------------------------------------------------------------------- #
async def _selftest(port: int, frames: int = 3) -> int:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    key = base64.b64encode(os.urandom(16)).decode()
    req = (
        f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    writer.write(req.encode())
    await writer.drain()
    resp = await reader.readuntil(b"\r\n\r\n")
    if b"101" not in resp:
        print("SELFTEST FAIL: handshake", resp[:80], flush=True)
        return 1
    for i in range(frames):
        head = await reader.readexactly(2)
        ln = head[1] & 0x7F
        if ln == 126:
            ln = int.from_bytes(await reader.readexactly(2), "big")
        elif ln == 127:
            ln = int.from_bytes(await reader.readexactly(8), "big")
        data = await reader.readexactly(ln)
        obj = json.loads(data)
        print(f"SELFTEST frame {i}: n_symbols={len(obj)} first={obj[0]}", flush=True)
    writer.close()
    print("SELFTEST PASS", flush=True)
    return 0


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
async def amain(args) -> int:
    market = Market(tick=args.tick)
    # 默认种子
    now = int(time.time() * 1000)
    T0 = ((now // 1000) + 8 * 3600) * 1000
    market.set("BTCUSDT", rate=-0.0215, T=T0, interval_hours=8, mark=96000.0)
    market.set("ETHUSDT", rate=-0.0120, T=T0, interval_hours=8, mark=3300.0)
    market.set("SOLUSDT", rate=0.0310, T=T0, interval_hours=8, mark=150.0)

    scenario = None
    if args.scenario:
        builtin = _builtin_scenarios()
        if args.scenario in builtin:
            scenario = builtin[args.scenario]
        elif os.path.exists(args.scenario):
            with open(args.scenario, "r", encoding="utf-8") as f:
                scenario = json.load(f)
        else:
            print(f"未知 scenario: {args.scenario}（既非内置名 {list(builtin)} 也非文件）", flush=True)
            return 2

    server = await asyncio.start_server(
        lambda r, w: handle_client(r, w, market), args.host, args.port
    )
    addrs = ", ".join(str(s.getsockname()) for s in server.sockets)
    print(f"[serve] ws://{args.host}:{args.port}  ({addrs})", flush=True)
    print(f"[serve] 订阅目标流名: !markPrice@arr@1s  (本 Mock 广播全市场数组帧)", flush=True)

    tasks = [asyncio.create_task(broadcast_loop(market))]
    if scenario:
        tasks.append(asyncio.create_task(scenario_loop(market, scenario, args.loop)))
    if args.inject_file:
        tasks.append(asyncio.create_task(inject_loop(market, args.inject_file)))

    if args.selftest:
        await asyncio.sleep(0.2)
        rc = await _selftest(args.port, args.selftest_frames)
        server.close()
        for t in tasks:
            t.cancel()
        return rc

    try:
        async with server:
            await server.serve_forever()
    except asyncio.CancelledError:
        pass
    finally:
        for t in tasks:
            t.cancel()
    return 0


def main():
    p = argparse.ArgumentParser(description="Mock 币安 !markPrice@arr@1s WS 服务")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--tick", type=float, default=1.0, help="广播间隔秒（对应 @1s）")
    p.add_argument("--scenario", default=None, help="内置名(demo) 或剧本 JSON 路径")
    p.add_argument("--loop", action="store_true", help="剧本循环播放")
    p.add_argument("--inject-file", default=None, help="实时注入文件(JSONL)")
    p.add_argument("--selftest", action="store_true", help="自检后退出")
    p.add_argument("--selftest-frames", type=int, default=3)
    args = p.parse_args()
    try:
        rc = asyncio.run(amain(args))
    except KeyboardInterrupt:
        rc = 0
    sys.exit(rc)


if __name__ == "__main__":
    main()
