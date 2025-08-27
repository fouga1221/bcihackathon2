# sra/config.py
"""
質問定義(YAML)のロードと検証、トライアル設定の参照ユーティリティ。

公開インターフェース（設計書セクション16）:
- dataclass: TrialConfig, BlockConfig, QuestionsConfig
- load_questions(path) -> QuestionsConfig
- validate(cfg) -> list[str]
- resolve_freqs(trial, default) -> list[float]
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List
import logging
import pathlib
import datetime as _dt

import yaml

logger = logging.getLogger(__name__)


@dataclass
class TrialConfig:
    qid: str
    type: str  # "likert5" | "likert7" | "yesno" | "nway"
    text: str
    options: List[str]
    layout: str
    freqs: List[float]


@dataclass
class BlockConfig:
    id: str
    isi_ms: int
    trials: List[TrialConfig]


@dataclass
class QuestionsConfig:
    blocks: List[BlockConfig]


def _coerce_trial(d: dict) -> TrialConfig:
    return TrialConfig(
        qid=str(d["qid"]),
        type=str(d["type"]),
        text=str(d["text"]),
        options=[str(x) for x in (d.get("options") or [])],
        layout=str(d.get("layout", "row2")),
        freqs=[float(f) for f in (d.get("freqs") or [])],
    )


def _coerce_block(d: dict) -> BlockConfig:
    trials = [_coerce_trial(t) for t in d.get("trials", [])]
    return BlockConfig(id=str(d["id"]), isi_ms=int(d.get("isi_ms", 600)), trials=trials)


def load_questions(path: str) -> QuestionsConfig:
    """
    YAML をロードして QuestionsConfig に変換する。
    """
    p = pathlib.Path(path)
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    blocks = [_coerce_block(b) for b in data.get("blocks", [])]
    cfg = QuestionsConfig(blocks=blocks)
    errs = validate(cfg)
    if errs:
        for e in errs:
            logger.warning("questions.yaml validation: %s", e)
    logger.info(
        "questions loaded blocks=%d trials=%d",
        len(cfg.blocks),
        sum(len(b.trials) for b in cfg.blocks),
    )
    return cfg


def validate(cfg: QuestionsConfig) -> list[str]:
    """
    簡易検証。致命的なエラーは raise せず、警告として返す。
    """
    errs: list[str] = []
    seen_qids: set[str] = set()
    for b in cfg.blocks:
        if b.isi_ms < 0:
            errs.append(f"block {b.id}: isi_ms must be >=0")
        for t in b.trials:
            if not t.qid:
                errs.append(f"block {b.id}: trial missing qid")
            if t.qid in seen_qids:
                errs.append(f"duplicate qid: {t.qid}")
            seen_qids.add(t.qid)
            if not t.options:
                errs.append(f"trial {t.qid}: options must not be empty")
            if t.freqs and len(t.freqs) != len(t.options):
                errs.append(f"trial {t.qid}: freqs count != options count")
            if t.type not in {"likert5", "likert7", "yesno", "nway"}:
                errs.append(f"trial {t.qid}: unsupported type {t.type}")
    return errs


def resolve_freqs(trial: TrialConfig, default: list[float] | None = None) -> list[float]:
    """
    トライアルに freqs が指定されていればそれを返す。無ければ default を使う。
    """
    if trial.freqs:
        return [float(f) for f in trial.freqs]
    if default is None:
        raise ValueError(f"trial {trial.qid}: frequencies must be provided")
    if len(default) != len(trial.options):
        raise ValueError(
            f"trial {trial.qid}: default frequencies count != options count"
        )
    return [float(f) for f in default]
