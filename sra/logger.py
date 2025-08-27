# sra/logger.py
"""
イベントロガー: decision / cancel を CSV に追記し、セッション情報を管理する。
ブロック完了時には、そのブロックのみを抽出して個別 CSV をエクスポートする。

公開インターフェース（設計書セクション16）:
- class EventLogger
  - session_id (property)
  - log_decision(...)
  - log_cancel(...)
  - export_block_csv(block_id, *, out_dir="logs/blocks", tz="Asia/Tokyo") -> str
  - flush(), close()
"""

from __future__ import annotations

from typing import Optional, Iterable
import logging
import csv
import pathlib
import uuid
import datetime as dt
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_HEADER = [
    "session_id",
    "timestamp_iso",
    "block",
    "trial",
    "qid",
    "type",
    "target_id",
    "label",
    "freq",
    "confidence",
    "snr_db",
    "rt_ms",
    "canceled",
    "reason",
    "note",
]


class EventLogger:
    def __init__(self, out_path: str, session_id: str | None = None) -> None:
        """
        Parameters
        ----------
        out_path : str
            追記先 CSV のパス。例: logs/events.csv
        session_id : Optional[str]
            セッション識別子。省略時は短い UUID を自動採番。
        """
        self._path = pathlib.Path(out_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._session_id = session_id or uuid.uuid4().hex[:8]
        # 追記モードで開く
        self._file = self._path.open("a", encoding="utf-8", newline="")
        self._writer = csv.writer(self._file)
        # ヘッダ（存在しない/空なら書く）
        if self._path.stat().st_size == 0:
            self._writer.writerow(_HEADER)
            self._file.flush()
        logger.info("EventLogger ready file=%s session=%s", self._path, self._session_id)

    @property
    def session_id(self) -> str:
        return self._session_id

    def log_decision(
        self,
        *,
        timestamp_iso: str,
        block_id: str,
        trial_index: int,
        qid: str,
        target_id: str,
        label: str,
        freq: float,
        confidence: float,
        snr_db: float | None,
        rt_ms: int,
        note: str = "",
    ) -> None:
        """decision を1行追記する。"""
        self._writer.writerow(
            [
                self._session_id,
                timestamp_iso,
                block_id,
                trial_index,
                qid,
                "decision",
                target_id,
                label,
                f"{freq:.6g}",
                f"{confidence:.6g}",
                ("" if snr_db is None else f"{snr_db:.6g}"),
                rt_ms,
                0,
                "",
                note,
            ]
        )
        self._file.flush()
        logger.info(
            "log decision qid=%s target=%s freq=%.3g conf=%.2f rt=%dms",
            qid,
            target_id,
            freq,
            confidence,
            rt_ms,
        )

    def log_cancel(
        self,
        *,
        timestamp_iso: str,
        block_id: str,
        trial_index: int,
        qid: str,
        reason: str,
        note: str = "",
    ) -> None:
        """cancel を1行追記する。"""
        self._writer.writerow(
            [
                self._session_id,
                timestamp_iso,
                block_id,
                trial_index,
                qid,
                "cancel",
                "",
                "",
                "",
                "",
                "",
                "",
                1,
                reason,
                note,
            ]
        )
        self._file.flush()
        logger.info("log cancel qid=%s reason=%s", qid, reason)

    # ------------------ ブロック単位エクスポート（新規） ------------------

    def export_block_csv(self, block_id: str, *, out_dir: str = "logs/blocks", tz: str = "Asia/Tokyo") -> str:
        """
        現セッションの events から、指定 block_id の行のみを抽出して CSV に保存する。

        ファイル名規則: YYYYMMDD-HHMMSS_<block-id>.csv（tz で指定したタイムゾーンの現在時刻）
        既存重複がある場合は _2, _3 ... と連番を付与。

        Parameters
        ----------
        block_id : str
            抽出したいブロック ID
        out_dir : str
            出力ディレクトリ（存在しなければ作成）
        tz : str
            タイムゾーン（例: "Asia/Tokyo"）

        Returns
        -------
        str
            作成された CSV のパス（文字列）
        """
        # まず書き込み中のバッファを吐き出す
        self.flush()

        tzinfo = ZoneInfo(tz)
        now = dt.datetime.now(tzinfo)
        stamp = now.strftime("%Y%m%d-%H%M%S")
        out_dir_path = pathlib.Path(out_dir)
        out_dir_path.mkdir(parents=True, exist_ok=True)

        base = f"{stamp}_{block_id}.csv"
        out_path = out_dir_path / base
        # 重複回避
        idx = 2
        while out_path.exists():
            out_path = out_dir_path / f"{stamp}_{block_id}_{idx}.csv"
            idx += 1

        # 読み込み（同一ファイルを append で開いているが、読み取りは別ハンドルで可）
        rows = self._iter_rows(self._path)
        # 現セッションかつ block_id 一致のみに限定
        rows_filtered = [r for r in rows if r.get("session_id") == self._session_id and r.get("block") == block_id]

        with out_path.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=_HEADER, extrasaction="ignore")
            w.writeheader()
            for r in rows_filtered:
                w.writerow(r)

        logger.info(
            "exported block csv: id=%s rows=%d path=%s",
            block_id,
            len(rows_filtered),
            out_path,
        )
        return str(out_path)

    def _iter_rows(self, path: pathlib.Path) -> list[dict]:
        """events.csv を DictReader で全行読み出して返す。エラーは空リスト。"""
        try:
            with path.open("r", encoding="utf-8", newline="") as f:
                reader = csv.DictReader(f)
                # ヘッダが想定と異なる場合でも既知キーだけ拾う
                rows: list[dict] = []
                for r in reader:
                    # ミッシングキーを補完
                    rows.append({k: r.get(k, "") for k in _HEADER})
                return rows
        except FileNotFoundError:
            logger.warning("events file not found: %s", path)
        except Exception:
            logger.debug("failed to read events file", exc_info=True)
        return []

    # ----------------------------------------------------------------------

    def flush(self) -> None:
        try:
            self._file.flush()
        except Exception:
            logger.debug("logger.flush ignored", exc_info=True)

    def close(self) -> None:
        try:
            self._file.close()
        except Exception:
            logger.debug("logger.close ignored", exc_info=True)
