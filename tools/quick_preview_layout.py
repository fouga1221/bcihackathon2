# tools/quick_preview_layout.py
"""
Quick layout preview tool for SRA × SSVEP Overlay Clicker.

目的:
    - SRA のレイアウト生成（物理ピクセル）を **Overlay** に `set_targets` として送出し、
      フリッカ配置を手早くプレビューするための CLI ツール。

特徴:
    - 依存は SRA の既存モジュールのみ（Layout / WSClient）
    - **/v1** パス・既存メッセージのみ使用（新規フィールドは追加しない）
    - `window.bounds` / `targets.rect` は **物理ピクセル**で送出（scale 同梱）
    - 2/3/4/5/6 択の定型周波数セットを内蔵（近接で類似周波数を避けた並び）

使い方:
    python -m tools.quick_preview_layout \\
        --ws ws://127.0.0.1:9414/v1 \\
        --layout row4 --n 4 \\
        --bounds 100,100,800,280 --monitor 0 --scale 1.0 \\
        --hold 30 --clear-after

受け入れ条件:
    - 非同期で UI をブロックしない（CLI のみ / asyncio）
    - Overlay に `set_targets` を送出し、`decision/cancel/heartbeat` を受信してログ表示
    - 終了時に `--clear-after` 指定があれば `clear_targets` を送信
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
from typing import Tuple, List

from sra.layout import Layout, WindowSpec, Bounds
from sra.ws_client import WSClient


# ---- 周波数セット（設計書の推奨並び） -----------------------------------------

FOUR = [12.0, 10.0, 15.0, 20.0]
THREE = [12.0, 15.0, 10.0]
TWO = [12.0, 10.0]
FIVE = [12.0, 10.0, 15.0, 20.0, 7.5]
SIX = [12.0, 10.0, 15.0, 20.0, 7.5, 6.0]


def choose_freqs(n: int) -> List[float]:
    if n == 2:
        return TWO
    if n == 3:
        return THREE
    if n == 4:
        return FOUR
    if n == 5:
        return FIVE
    if n == 6:
        return SIX
    raise ValueError("n must be in 2..6 for this preview tool")


# ---- 受信イベントポンプ -------------------------------------------------------

async def event_pump(ws: WSClient) -> None:
    async for evt in ws.events():
        typ = evt.get("type")
        if typ == "heartbeat":
            logging.debug("HB %s", evt.get("ts"))
        elif typ == "decision":
            logging.info(
                "decision target_id=%s freq=%.3g conf=%.2f rt=%dms",
                evt.get("target_id"),
                evt.get("freq"),
                evt.get("confidence"),
                evt.get("rt_ms"),
            )
        elif typ == "cancel":
            logging.info("cancel reason=%s", evt.get("reason"))


# ---- メイン処理 ----------------------------------------------------------------

async def run(args) -> int:
    # WS
    ws = WSClient(args.ws, path="")  # 引数に /v1 を含める前提（設計書準拠）
    await ws.connect()
    await ws.register_app("SRA-QuickPreview")

    # Layout 準備
    layout = Layout()

    # WindowSpec を構築（物理ピクセル）
    bx, by, bw, bh = parse_bounds(args.bounds)
    window = WindowSpec(
        monitor=args.monitor,
        scale=float(args.scale),
        bounds=Bounds(x=bx, y=by, w=bw, h=bh),
    )

    # ids / labels / freqs
    if not (2 <= args.n <= 6):
        raise ValueError("--n must be 2..6")
    ids = [f"opt{i+1}" for i in range(args.n)]
    labels = ids[:]  # プレビューなのでラベル=ID
    freqs = choose_freqs(args.n)

    # set_targets 生成 & 送信
    msg = layout.build_set_targets(window, ids, labels, freqs, args.layout)
    await ws.send_set_targets(msg["window"], msg["targets"], msg["frequencies"])
    logging.info(
        "set_targets sent: layout=%s n=%d freqs=%s bounds=%s",
        args.layout, args.n, msg["frequencies"], args.bounds
    )

    # イベント購読（別タスク）
    pump = asyncio.create_task(event_pump(ws), name="preview-event-pump")

    # 待機（--hold 秒） or Ctrl+C
    stop_event = asyncio.Event()

    def _stop(*_):
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _stop)
        except NotImplementedError:
            # Windows の Proactor などではシグナルハンドラ非対応
            pass

    if args.hold > 0:
        await asyncio.wait(
            [asyncio.create_task(asyncio.sleep(args.hold)), asyncio.create_task(stop_event.wait())],
            return_when=asyncio.FIRST_COMPLETED,
        )
    else:
        await stop_event.wait()

    # 終了処理
    if args.clear_after:
        try:
            await ws.send_clear_targets()
            logging.info("clear_targets sent")
        except Exception:
            logging.debug("clear_targets failed (ignored)", exc_info=True)

    pump.cancel()
    try:
        await pump
    except Exception:
        pass
    await ws.close()
    return 0


def parse_bounds(s: str) -> Tuple[int, int, int, int]:
    try:
        x, y, w, h = s.split(",")
        return int(x), int(y), int(w), int(h)
    except Exception as e:
        raise argparse.ArgumentTypeError("--bounds must be 'x,y,w,h' (ints)") from e


def build_argparser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Quick preview of SRA layout via Overlay set_targets")
    p.add_argument("--ws", default="ws://127.0.0.1:9414/v1", help="Overlay WS endpoint (must include /v1)")
    p.add_argument("--layout", default="row4", help="row2/row3/row4/grid2x3/... (sra.layout準拠)")
    p.add_argument("--n", type=int, default=4, help="number of options (2..6)")
    p.add_argument("--bounds", type=str, default="100,100,800,280", help="window.bounds as 'x,y,w,h' in physical px")
    p.add_argument("--monitor", type=int, default=0, help="target monitor index")
    p.add_argument("--scale", type=float, default=1.0, help="OS scale factor (e.g., 1.0, 1.25, 1.5)")
    p.add_argument("--hold", type=int, default=30, help="seconds to keep preview (0=until Ctrl+C)")
    p.add_argument("--clear-after", action="store_true", help="send clear_targets on exit")
    p.add_argument("-v", "--verbose", action="count", default=0)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_argparser().parse_args(argv)
    level = logging.WARNING - min(args.verbose, 2) * 10
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
