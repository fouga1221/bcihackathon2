# sra/trial_engine.py
"""
トライアル進行制御と状態機械。set_targets 送出、decision/cancel のハンドリング、ISI 管理。

修正点（回答内容が保存されない問題の対処）:
- 決定ログに **選択肢の本文(label)** と **設問ID(qid)** を確実に記録するように修正
  - present_trial() 開始時に id→label と qid を保存
  - handle_decision()/handle_cancel() で logger へ渡す qid / label を適切に設定
- 既存の改訂（実ボタン物理座標・ローカルフォールバック・ブロック完了処理）は維持

公開インターフェース（設計書セクション16）:
- dataclass TrialOutcome
- class TrialEngine
  - set_retry_policy(), set_isi_ms()
  - run_block(), present_trial()
  - finalize_block()
  - handle_decision(), handle_cancel()
  - state(), on_trial_begin(), on_trial_end()
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Callable, Any, Dict, List
import asyncio
import logging
import datetime as dt
import time

from PySide6 import QtCore

from .config import BlockConfig, TrialConfig
from .layout import Layout, WindowSpec, Bounds
from .logger import EventLogger

logger = logging.getLogger(__name__)


@dataclass
class TrialOutcome:
    decided: bool
    canceled: bool
    target_id: str | None
    freq: float | None
    confidence: float | None
    snr_db: float | None
    rt_ms: int | None


class TrialEngine:
    def __init__(self, ws, logger_: EventLogger, layout: Layout) -> None:
        self._ws = ws
        self._logger = logger_
        self._layout = layout  # プレビュー等で使用。実経路は実ボタン矩形を採用。
        self._retry_policy: str = "skip_and_log"
        self._isi_ms: int = 600

        self._block_id: str = ""
        self._trial_index: int = -1
        self._status: str = "Idle"

        # 現在のトライアル待受
        self._current_future: Optional[asyncio.Future[TrialOutcome]] = None
        self._on_begin: Optional[Callable[[TrialConfig], None]] = None
        self._on_end: Optional[Callable[[TrialOutcome], None]] = None

        # フォールバック/計測用
        self._trial_t0: float = 0.0
        self._id_to_freq: Dict[str, float] = {}
        self._fallback_tasks: List[asyncio.Task] = []

        # 追加: ログ用の選択肢本文・設問ID
        self._id_to_label: Dict[str, str] = {}
        self._trial_qid: str = ""

    def set_retry_policy(self, policy: str) -> None:
        self._retry_policy = policy

    def set_isi_ms(self, isi_ms: int) -> None:
        self._isi_ms = max(0, int(isi_ms))

    async def run_block(self, block: BlockConfig, view) -> None:
        """1ブロックを実行。全トライアル終了後に保存＆インターミッション画面を出す。"""
        self._block_id = block.id
        n_trials = len(block.trials)
        for idx, trial in enumerate(block.trials):
            self._trial_index = idx
            outcome = await self.present_trial(trial, view)
            if self._on_end:
                try:
                    self._on_end(outcome)
                except Exception:
                    logger.debug("on_trial_end error", exc_info=True)
            # ISI：ブロック内の「次トライアルがある場合のみ」待機
            if idx < n_trials - 1 and self._isi_ms > 0:
                await asyncio.sleep(self._isi_ms / 1000.0)

        # ブロック完了: 保存→インターミッション→ユーザ押下待ち
        await self.finalize_block(self._block_id, view)

    async def present_trial(self, trial: TrialConfig, view) -> TrialOutcome:
        """トライアル1件を提示し、Overlay の decision / cancel を待つ。"""
        self._status = "Present"
        if self._on_begin:
            try:
                self._on_begin(trial)
            except Exception:
                logger.debug("on_trial_begin error", exc_info=True)

        # 設問ID（ログ用）
        self._trial_qid = getattr(trial, "id", "") or ""

        # UI を更新（ボタンを描画）
        ids = view.render_question(trial.text, trial.options, trial.layout)

        # id→label（選択肢本文）マップを初期化
        self._id_to_label = {tid: lbl for tid, lbl in zip(ids, trial.options)}

        # window spec を収集（物理ピクセル）
        gb = view.geometry_bounds()
        window = WindowSpec(
            monitor=int(gb["monitor"]),
            scale=float(gb["scale"]),
            bounds=Bounds(
                x=int(gb["bounds"]["x"]),
                y=int(gb["bounds"]["y"]),
                w=int(gb["bounds"]["w"]),
                h=int(gb["bounds"]["h"]),
            ),
        )

        # 実ボタン位置から **物理ピクセル** の rect を取得（Overlay と座標系を一致）
        try:
            rects_phys: list[dict] = view._export_button_rects_physical(ids)  # noqa: SLF001
        except Exception:
            logger.exception("failed to export physical rects from view; falling back to layout.compute()")
            # 最低限のフォールバック（UI 相対 → window 原点に敷く）※ズレる可能性あり
            rects_phys = self._layout.compute(window.bounds, trial.layout, len(ids))

        # 周波数（SRA が明示）。個数不一致は縮退。
        freqs_all = [float(f) for f in (trial.freqs or [])]
        if len(freqs_all) != len(ids):
            n = min(len(freqs_all), len(ids))
            logger.warning(
                "freqs count != options count (freqs=%d, opts=%d); truncating to %d",
                len(freqs_all),
                len(ids),
                n,
            )
            # すべての対応構造を同じ長さにトリム
            ids = ids[:n]
            rects_phys = rects_phys[:n]
            freqs = freqs_all[:n]
            # id→label も同期して縮退
            self._id_to_label = {tid: self._id_to_label.get(tid, tid) for tid in ids}
        else:
            freqs = freqs_all

        # id→freq マップを保存（フォールバック用）
        self._id_to_freq = {tid: float(f) for tid, f in zip(ids, freqs)}

        # targets を構築（rounded 固定、半径12）
        targets = [
            {"id": tid, "shape": "rounded", "rect": rect, "radius": 12}
            for tid, rect in zip(ids, rects_phys)
        ]

        # set_targets 送出
        await self._ws.send_set_targets(
            window={
                "monitor": window.monitor,
                "scale": window.scale,
                "bounds": {
                    "x": window.bounds.x,
                    "y": window.bounds.y,
                    "w": window.bounds.w,
                    "h": window.bounds.h,
                },
            },
            targets=targets,
            frequencies=freqs,
        )
        self._status = "DecisionWait"
        self._trial_t0 = time.monotonic()

        # ローカルクリック・フォールバックのために signal を購読（present_trial 内で限定）
        def _on_local_clicked(tid: str) -> None:
            # 200ms 後に未決定なら合成 decision を注入
            task = asyncio.create_task(self._fallback_decision_after_delay(tid, delay=0.2))
            self._fallback_tasks.append(task)

        try:
            view.localClicked.connect(_on_local_clicked, QtCore.Qt.QueuedConnection)
        except Exception:
            logger.debug("connect localClicked failed (ignored)", exc_info=True)

        # 待受 future を用意
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[TrialOutcome] = loop.create_future()
        self._current_future = fut

        # 決定 or キャンセルが handle_* で解決されるまで待つ
        try:
            outcome = await fut
        finally:
            # クリーンアップ
            self._current_future = None
            try:
                view.localClicked.disconnect(_on_local_clicked)
            except Exception:
                pass
            for t in self._fallback_tasks:
                if not t.done():
                    t.cancel()
            self._fallback_tasks.clear()

        self._status = "Decided" if outcome.decided else ("Canceled" if outcome.canceled else "Idle")
        return outcome

    async def finalize_block(self, block_id: str, view) -> None:
        """
        ブロック完了処理：
        1) イベントから当該 block_id の行のみを抽出して CSV エクスポート
        2) インターミッション画面を表示（保存先を明示）
        3) 「次のアンケートへ」ボタン押下を待機（自動遷移しない）
        """
        outfile: str = ""
        try:
            outfile = self._logger.export_block_csv(block_id)
        except Exception:
            logger.debug("export_block_csv failed", exc_info=True)

        # 完了画面を表示（Overlay へは何も送らない）
        try:
            view.show_block_complete(block_id, outfile or "(保存先取得に失敗)")
        except Exception:
            logger.debug("show_block_complete failed", exc_info=True)

        # 次ブロックへ進むボタン押下待ち（UI非ブロッキング）
        loop = asyncio.get_running_loop()
        proceed_fut: asyncio.Future[bool] = loop.create_future()

        def _proceed() -> None:
            if not proceed_fut.done():
                proceed_fut.set_result(True)

        try:
            view.on_next_block(_proceed)
        except Exception:
            logger.debug("on_next_block registration failed", exc_info=True)

        await proceed_fut  # ユーザ操作まで待機
        logger.info("intermission closed; proceed to next block")

    async def _fallback_decision_after_delay(self, tid: str, delay: float = 0.2) -> None:
        """ローカルクリック後、指定遅延の間に Overlay の decision が来なければ合成して前進させる。"""
        try:
            await asyncio.sleep(max(0.0, float(delay)))
            if not self._current_future or self._current_future.done():
                return
            freq = self._id_to_freq.get(tid)
            if freq is None:
                logger.debug("fallback decision skipped: unknown target_id=%s", tid)
                return
            rt_ms = int(max(0.0, (time.monotonic() - self._trial_t0) * 1000.0))
            evt = {
                "type": "decision",
                "target_id": tid,
                "freq": float(freq),
                "confidence": 1.0,  # フォールバックなので既定値
                "rt_ms": rt_ms,
                "note": "local_fallback",
            }
            logger.info("fallback decision injected: %s", evt)
            self.handle_decision(evt)
        except asyncio.CancelledError:
            return
        except Exception:
            logger.debug("fallback_decision failed", exc_info=True)

    # ---- WSClient から渡されるイベント ----
    def handle_decision(self, evt: dict) -> TrialOutcome:
        """
        {type:'decision', target_id, freq, confidence, rt_ms, [note]}
        """
        if not self._current_future or self._current_future.done():
            # トライアル外の decision は無視
            logger.debug("decision ignored (no active trial)")
            return TrialOutcome(False, False, None, None, None, None, None)

        target_id = str(evt.get("target_id", ""))
        freq = float(evt.get("freq", 0.0))
        confidence = float(evt.get("confidence", 0.0))
        rt_ms = int(evt.get("rt_ms", 0))
        note = str(evt.get("note", "") or "")

        # ★ ここで「何を選んだか（本文）」を復元
        label = self._id_to_label.get(target_id, target_id)

        outcome = TrialOutcome(
            decided=True,
            canceled=False,
            target_id=target_id,
            freq=freq,
            confidence=confidence,
            snr_db=None,
            rt_ms=rt_ms,
        )
        # ログ出力
        ts = dt.datetime.now().astimezone().isoformat()
        try:
            self._logger.log_decision(
                timestamp_iso=ts,
                block_id=self._block_id,
                trial_index=self._trial_index,
                qid=self._trial_qid,
                target_id=target_id,
                label=label,
                freq=freq,
                confidence=confidence,
                snr_db=None,
                rt_ms=rt_ms,
                note=note,
            )
        except Exception:
            logger.debug("log_decision failed", exc_info=True)

        self._current_future.set_result(outcome)
        return outcome

    def handle_cancel(self, evt: dict) -> TrialOutcome:
        """
        {type:'cancel', reason}
        """
        if not self._current_future or self._current_future.done():
            logger.debug("cancel ignored (no active trial)")
            return TrialOutcome(False, True, None, None, None, None, None)

        reason = str(evt.get("reason", ""))

        # ログ出力
        ts = dt.datetime.now().astimezone().isoformat()
        try:
            self._logger.log_cancel(
                timestamp_iso=ts,
                block_id=self._block_id,
                trial_index=self._trial_index,
                qid=self._trial_qid,
                reason=reason,
            )
        except Exception:
            logger.debug("log_cancel failed", exc_info=True)

        outcome = TrialOutcome(
            decided=False,
            canceled=True,
            target_id=None,
            freq=None,
            confidence=None,
            snr_db=None,
            rt_ms=None,
        )
        self._current_future.set_result(outcome)
        return outcome

    # ---- 参照 / コールバック ----
    def state(self) -> dict:
        return {
            "block_id": self._block_id,
            "trial_index": self._trial_index,
            "status": self._status,
        }

    def on_trial_begin(self, cb: Callable[[TrialConfig], None]) -> None:
        self._on_begin = cb

    def on_trial_end(self, cb: Callable[[TrialOutcome], None]) -> None:
        self._on_end = cb
