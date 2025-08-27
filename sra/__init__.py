# sra/__init__.py
"""
SRA パッケージの公開エントリポイント。

設計書（キャンバス）セクション16「コンポーネント別 関数設計（公開インターフェース）」に基づき、
外部から利用される主要クラス/関数を再エクスポートする。

- WS 通信: WSClient
- トライアル進行: TrialEngine, TrialOutcome
- レイアウト/メッセージ生成: Layout, Bounds, WindowSpec
- ロギング: EventLogger
- 設定: TrialConfig, BlockConfig, QuestionsConfig, load_questions, validate, resolve_freqs
"""

from __future__ import annotations

from .ws_client import WSClient
from .trial_engine import TrialEngine, TrialOutcome
from .layout import Layout, Bounds, WindowSpec
from .logger import EventLogger
from .config import (
    TrialConfig,
    BlockConfig,
    QuestionsConfig,
    load_questions,
    validate,
    resolve_freqs,
)

__all__ = [
    # WS
    "WSClient",
    # Trial
    "TrialEngine",
    "TrialOutcome",
    # Layout
    "Layout",
    "Bounds",
    "WindowSpec",
    # Logger
    "EventLogger",
    # Config
    "TrialConfig",
    "BlockConfig",
    "QuestionsConfig",
    "load_questions",
    "validate",
    "resolve_freqs",
]

__version__ = "0.1.0"
