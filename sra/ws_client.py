# sra/ws_client.py
"""
WSクライアント: SSVEP Overlay Clicker と WebSocket で接続し、送受信 API とイベント購読を提供する。

- 設計書（キャンバス）セクション 16 の公開インターフェースに準拠
- セクション 17/18 の実装方針・規約に準拠（非同期/ログ/例外で落ちない）
- /v1 パス固定。引数 url に既にパスが含まれていても自動で整合を取る
- 再接続は内部で実施（指数バックオフ）。接続が戻ったら register_app を自動再送
- イベントは decision / cancel / heartbeat を AsyncIterator で購読できる

依存:
    websockets >= 12,<13
    Python 3.11+
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import AsyncIterator, Callable, Optional, Any
from urllib.parse import urlparse, urlunparse

import websockets
from websockets.client import WebSocketClientProtocol

logger = logging.getLogger(__name__)


def _resolve_endpoint(base: str, path: str) -> str:
    """与えられた base と path から最終的な ws エンドポイントを構築する。/v1 を二重にしない。"""
    if not base:
        raise ValueError("WSClient url must not be empty")
    parsed = urlparse(base)
    if parsed.scheme in ("ws", "wss"):
        # すでにパスを含む場合はそれを優先。パスが空 or "/" のときだけ path を足す。
        if parsed.path and parsed.path not in ("/", ""):
            return base
        new = parsed._replace(path=path)
        return urlunparse(new)
    # スキームがない場合は ws:// を補う
    return f"ws://{base.rstrip('/')}{path}"


class WSClient:
    def __init__(self, url: str, path: str = "/v1") -> None:
        self._endpoint = _resolve_endpoint(url, path)
        self._ws: Optional[WebSocketClientProtocol] = None

        # 再接続管理
        self._runner_task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._ready_event = asyncio.Event()
        self._reconnect_count: int = 0
        self._on_reconnect: Optional[Callable[[int], None]] = None
        self._on_disconnect: Optional[Callable[[Optional[Exception]], None]] = None

        # 受信イベントキュー（decision/cancel/heartbeat）
        self._event_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        # 再送用の register_app 情報
        self._last_app_name: Optional[str] = None
        self._last_pid: Optional[int] = None

        logger.info("WSClient initialized endpoint=%s", self._endpoint)

    async def connect(self) -> None:
        """
        Overlay に接続（内部でバックグラウンド再接続ループを開始）。
        最初の接続まで待たずに戻る。送信APIは内部で接続を待機する。
        """
        if self._runner_task and not self._runner_task.done():
            return
        self._stop_event.clear()
        self._runner_task = asyncio.create_task(self._run_loop(), name="wsclient-runner")
        logger.info("WSClient connect(): runner task started")

    async def close(self) -> None:
        """接続とバックグラウンド処理を終了する。"""
        self._stop_event.set()
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                logger.debug("WSClient.close(): ws.close() ignored", exc_info=True)
        if self._runner_task:
            self._runner_task.cancel()
            try:
                await self._runner_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.debug("WSClient.close(): runner join ignored", exc_info=True)
            self._runner_task = None
        # イベント購読側を終了させるためのセンチネル
        await self._event_queue.put(None)
        self._ready_event.clear()
        logger.info("WSClient closed")

    @property
    def is_connected(self) -> bool:
        return self._ws is not None and self._ws.open  # type: ignore[attr-defined]

    # ---------- 送信 API（Overlay 既存仕様に準拠）----------

    async def register_app(self, app_name: str = "SRA", pid: int | None = None) -> None:
        """register_app を送信。以後の再接続時に自動再送される。"""
        self._last_app_name = app_name or "SRA"
        self._last_pid = int(pid if pid is not None else os.getpid())
        await self._send_json(
            {
                "type": "register_app",
                "app_name": self._last_app_name,
                "pid": self._last_pid,
            }
        )

    async def send_set_targets(
        self,
        window: dict,  # {monitor:int, scale:float, bounds:{x,y,w,h}} 物理ピクセル
        targets: list[dict],  # [{id, shape, rect|circle|polygon|rounded}]
        frequencies: list[float] | None = None,
    ) -> None:
        msg: dict[str, Any] = {
            "type": "set_targets",
            "window": window,
            "targets": targets,
        }
        if frequencies is not None:
            msg["frequencies"] = [float(f) for f in frequencies]
        await self._send_json(msg)

    async def send_clear_targets(self) -> None:
        await self._send_json({"type": "clear_targets"})

    async def send_set_mode(self, mode: str) -> None:
        if mode not in ("live", "sim"):
            raise ValueError("mode must be 'live' or 'sim'")
        await self._send_json({"type": "set_mode", "mode": mode})

    # ---------- 受信イベント購読 ----------

    async def events(self) -> AsyncIterator[dict]:
        """
        decision / cancel / heartbeat を流す非同期イテレータ。
        close() が呼ばれると終了（センチネル None を受け取る）。
        """
        while True:
            evt = await self._event_queue.get()
            if evt is None:
                break
            yield evt

    # ---------- コールバック登録 ----------

    def on_reconnect(self, cb: Callable[[int], None]) -> None:
        """再接続時に呼ばれるコールバック（引数: 再接続回数、初回接続も 1 として通知）。"""
        self._on_reconnect = cb

    def on_disconnect(self, cb: Callable[[Optional[Exception]], None]) -> None:
        """切断時に呼ばれるコールバック（引数: 例外 or None）。"""
        self._on_disconnect = cb

    # ================== 内部実装 ==================

    async def _run_loop(self) -> None:
        """接続と再接続、受信ディスパッチを担うメインループ。"""
        backoff = 0.5
        max_backoff = 5.0
        while not self._stop_event.is_set():
            try:
                logger.info("WSClient connecting to %s", self._endpoint)
                async with websockets.connect(self._endpoint, ping_interval=None) as ws:
                    self._ws = ws
                    self._ready_event.set()
                    self._reconnect_count += 1
                    if self._on_reconnect:
                        try:
                            self._on_reconnect(self._reconnect_count)
                        except Exception:
                            logger.debug("on_reconnect callback error", exc_info=True)

                    # 接続毎に register_app の自動再送
                    if self._last_app_name is not None:
                        try:
                            await self._send_json(
                                {
                                    "type": "register_app",
                                    "app_name": self._last_app_name,
                                    "pid": int(self._last_pid if self._last_pid is not None else os.getpid()),
                                }
                            )
                        except Exception:
                            logger.debug("auto register_app failed (ignored)", exc_info=True)

                    logger.info("WSClient connected (reconnect_count=%d)", self._reconnect_count)
                    # 受信ループ
                    async for raw in ws:
                        try:
                            obj = json.loads(raw)
                        except Exception:
                            logger.warning("WSClient: invalid JSON ignored")
                            continue
                        typ = obj.get("type")
                        if typ in ("decision", "cancel", "heartbeat"):
                            await self._event_queue.put(obj)
                        else:
                            logger.debug("WSClient: ignored message type=%s", typ)

                    # 正常に async for を抜けた（サーバ側 close）
                    raise websockets.ConnectionClosedOK(1000, "server closed")

            except asyncio.CancelledError:
                break
            except Exception as e:
                # 切断通知
                if self._on_disconnect:
                    try:
                        self._on_disconnect(e)
                    except Exception:
                        logger.debug("on_disconnect callback error", exc_info=True)
                logger.warning("WSClient disconnected: %r", e)

            finally:
                self._ready_event.clear()
                if self._ws:
                    try:
                        await self._ws.close()
                    except Exception:
                        pass
                self._ws = None

            # 再接続待ち
            if self._stop_event.is_set():
                break
            await asyncio.sleep(backoff)
            backoff = min(max_backoff, backoff * 1.7)

        logger.info("WSClient runner loop stopped")

    async def _send_json(self, payload: dict[str, Any]) -> None:
        """JSON を送信。接続がない場合は一定時間待つ。"""
        await self._wait_ready(timeout=10.0)
        assert self._ws is not None
        msg = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        try:
            await self._ws.send(msg)
            logger.debug("WSClient sent: %s", payload.get("type"))
        except Exception as e:
            logger.warning("WSClient send failed for type=%s err=%r", payload.get("type"), e)
            # 送信失敗は切断扱いで再接続に任せる
            try:
                await self._ws.close()
            except Exception:
                pass

    async def _wait_ready(self, timeout: float | None = 10.0) -> None:
        """接続確立を待つ（timeout=None で無期限）。"""
        if self.is_connected:
            return
        try:
            await asyncio.wait_for(self._ready_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            raise RuntimeError("WSClient: connection timeout") from None
