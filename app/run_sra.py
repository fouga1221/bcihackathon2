# app/run_sra.py
"""
CLIエントリポイント: SRA を起動し、Overlay との WS 接続、UI とトライアル進行を束ねる。

拡張点（改良方針の反映）:
- --font-scale オプションでフォント/UIスケールを制御（丸みのある見やすいQSSを view.apply_theme で適用）
- 起動直後にウェルカム（待機）画面を表示し、「はじめる」押下までは Overlay へは一切 set_targets を送らない
- UI 更新は Qt イベントキューへデファーして qasync の再入を回避
- ブロック間は TrialEngine 側がインターミッション画面を出す前提で「次のアンケートへ」押下を待機可能
"""

from __future__ import annotations

import sys
import argparse
import asyncio
import contextlib
import logging

from PySide6 import QtWidgets, QtCore
from qasync import QEventLoop

from sra.ws_client import WSClient
from sra.view import MainWindow
from sra.layout import Layout
from sra.logger import EventLogger
from sra.config import load_questions
from sra.trial_engine import TrialEngine


def parse_args(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description="SRA — Subjective Report App")
    p.add_argument("--ws", default="ws://127.0.0.1:9414/v1", help="Overlay WS endpoint (must include /v1)")
    p.add_argument("--questions", default="config/questions.yaml", help="questions.yaml path")
    p.add_argument("--log", default="logs/events.csv", help="output CSV log path")
    p.add_argument("--mode", choices=["live", "sim"], default="live", help="Overlay mode hint (optional)")
    p.add_argument("--isi", type=int, default=None, help="override ISI (ms)")
    p.add_argument(
        "--retry-on-cancel",
        choices=["retry_same", "skip_and_log", "abort_block"],
        default="skip_and_log",
        help="cancel時のリトライ方針",
    )
    p.add_argument(
        "--font-scale",
        type=float,
        default=1.0,
        help="フォントとUI要素のスケール倍率（基準16pt、例: 1.2 → 19.2pt）",
    )
    p.add_argument("-v", "--verbose", action="count", default=0)
    return p.parse_args(argv)


async def _event_pump(ws: WSClient, engine: TrialEngine, window: MainWindow) -> None:
    """
    Overlay からのイベントを購読して TrialEngine に通知する。
    重要: UI 更新は **Qt のイベントキューへデファー**（QTimer.singleShot(0, ...）し、
    コルーチン内で直接 UI を触らない（qasync の再入を避ける）。
    """
    log = logging.getLogger(__name__)
    try:
        async for evt in ws.events():
            typ = evt.get("type")
            if typ == "heartbeat":
                # 軽いステータス更新もデファー
                def _upd_status() -> None:
                    st = engine.state()
                    window.set_status(
                        connected=ws.is_connected,
                        block_id=st.get("block_id", ""),
                        trial_index=st.get("trial_index", -1),
                        rt_ms=None,
                        confidence=None,
                    )

                QtCore.QTimer.singleShot(0, _upd_status)

            elif typ == "decision":
                # ハイライトは UI スレッドへ
                tid = str(evt.get("target_id", ""))
                QtCore.QTimer.singleShot(0, lambda t=tid: window.highlight(t))
                # 進行はエンジン側で処理（UIは触らない）
                engine.handle_decision(evt)

            elif typ == "cancel":
                engine.handle_cancel(evt)

            # 他タスクへ制御を譲る（公平性・再入回避）
            await asyncio.sleep(0)
    except asyncio.CancelledError:
        return
    except Exception:
        log.exception("event_pump crashed")


async def main(args) -> int:
    # ログ設定
    level = logging.WARNING - min(args.verbose, 2) * 10
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger(__name__)

    # 構成（UI生成とテーマ適用）
    window = MainWindow()
    # フォント/見た目スケール適用（丸みのある配色/大きめUI）
    window.apply_theme(font_scale=args.font_scale)

    # ウェルカム画面（Overlay 非連携）。押下まで待機。
    loop = asyncio.get_running_loop()
    start_fut: asyncio.Future[None] = loop.create_future()
    window.show_welcome(on_start=lambda: (not start_fut.done()) and start_fut.set_result(None))
    await start_fut  # ここで「はじめる」押下を待つ

    # WS 準備（ここから接続しても良いし、先に接続しておいても良い）
    ws = WSClient(args.ws, path="")  # 引数に /v1 を含める前提（設計書準拠）
    await ws.connect()
    await ws.register_app("SRA")
    with contextlib.suppress(Exception):
        # Overlay が set_mode を受けられる場合だけ反映（無効でも安全）
        await ws.send_set_mode(args.mode)

    layout = Layout()
    logger = EventLogger(args.log)
    engine = TrialEngine(ws, logger, layout)
    engine.set_retry_policy(args.retry_on_cancel)

    # 質問定義
    qcfg = load_questions(args.questions)

    # 再接続/切断の可視化（UI更新はデファー）
    def _defer_status(connected: bool) -> None:
        QtCore.QTimer.singleShot(
            0,
            lambda: window.set_status(connected=connected, block_id="", trial_index=-1, rt_ms=None, confidence=None),
        )

    ws.on_reconnect(lambda cnt: _defer_status(True))
    ws.on_disconnect(lambda e: _defer_status(False))

    # イベントポンプを起動
    pump_task = asyncio.create_task(_event_pump(ws, engine, window), name="sra-event-pump")

    # ブロック実行
    rc = 0
    try:
        total_blocks = len(qcfg.blocks)
        for idx, block in enumerate(qcfg.blocks):
            # ISI は指定があれば上書き、なければブロック固有値を尊重
            if args.isi is not None:
                engine.set_isi_ms(args.isi)
            else:
                engine.set_isi_ms(block.isi_ms)

            await engine.run_block(block, window)

            # 最後のブロック以外は「次のアンケートへ」押下待ち
            if idx < (total_blocks - 1):
                nxt_fut: asyncio.Future[None] = loop.create_future()
                window.on_next_block(lambda: (not nxt_fut.done()) and nxt_fut.set_result(None))
                # TrialEngine 側が show_block_complete() を呼んでいない場合、ここで待つ意味はないが
                # 既設計ではブロック完了時に画面を挟むため、この待機でユーザ操作に同期できる。
                await nxt_fut

    finally:
        pump_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await pump_task
        await ws.close()
        logger.close()

    log.info("SRA finished with rc=%d", rc)
    return rc


if __name__ == "__main__":
    args = parse_args()
    # Qt 統合イベントループで実行（QApplication はここで1回だけ生成）
    app = QtWidgets.QApplication(sys.argv)
    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)
    with loop:
        rc = loop.run_until_complete(main(args))
    sys.exit(rc)
