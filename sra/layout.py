# sra/layout.py
"""
ボタン矩形の自動配置と set_targets 生成（Overlay 仕様の座標系：物理ピクセル、相対原点）。
公開インターフェース（設計書セクション16）に準拠。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List
import logging
import math

logger = logging.getLogger(__name__)


@dataclass
class Bounds:
    x: int
    y: int
    w: int
    h: int


@dataclass
class WindowSpec:
    monitor: int
    scale: float
    bounds: Bounds


class Layout:
    def compute(self, bounds: Bounds, layout_name: str, n: int) -> list[dict]:
        """
        レイアウト名（例: row2,row5,grid2x3）と個数から rect[{x,y,w,h}] を返す。
        rect の座標は **window.bounds 原点(0,0) 相対**とする。
        """
        layout_name = layout_name.lower().strip()
        pad = 20
        gap = 16
        inner_w = max(0, bounds.w - pad * 2)
        inner_h = max(0, bounds.h - pad * 2)

        def row(nn: int, btn_h: int = 96) -> list[dict]:
            btn_w = (inner_w - gap * (nn - 1)) // nn if nn > 0 else inner_w
            y = inner_h - btn_h  # 下部固定帯
            rects = []
            x = 0
            for i in range(nn):
                rects.append({"x": pad + x, "y": pad + y, "w": btn_w, "h": btn_h})
                x += btn_w + gap
            return rects

        def grid(cols: int, rows: int) -> list[dict]:
            total = cols * rows
            nn = min(n, total)
            cell_w = (inner_w - gap * (cols - 1)) // cols
            cell_h = (inner_h - gap * (rows - 1)) // rows
            rects = []
            for i in range(nn):
                r = i // cols
                c = i % cols
                x = pad + c * (cell_w + gap)
                y = pad + r * (cell_h + gap)
                rects.append({"x": x, "y": y, "w": cell_w, "h": cell_h})
            return rects

        # 既知プリセット
        presets = {
            "row2": lambda: row(2),
            "row5": lambda: row(5),
            "row7": lambda: row(7, btn_h=84),
            "grid2x3": lambda: grid(3, 2),
            "grid3x3": lambda: grid(3, 3),
        }

        if layout_name in presets:
            rects = presets[layout_name]()
        elif layout_name.startswith("row"):
            try:
                nn = int(layout_name[3:])
                rects = row(nn)
            except Exception:
                logger.warning("Layout: unknown layout '%s', fallback to row%d", layout_name, n)
                rects = row(n)
        elif layout_name.startswith("grid"):
            # "grid{rows}x{cols}" or "grid{cols}x{rows}" を緩く解釈
            try:
                rest = layout_name[4:]
                a, b = rest.split("x")
                cols = int(b)
                rows = int(a)
                rects = grid(cols, rows)
            except Exception:
                logger.warning("Layout: unknown grid '%s', fallback to grid2x3", layout_name)
                rects = presets["grid2x3"]()
        else:
            logger.warning("Layout: unknown layout '%s', fallback to row%d", layout_name, n)
            rects = row(n)

        # 最低サイズを保障
        out: list[dict] = []
        for r in rects:
            w = max(32, int(r["w"]))
            h = max(32, int(r["h"]))
            out.append({"x": int(r["x"]), "y": int(r["y"]), "w": w, "h": h})
        logger.debug("Layout.compute(%s, n=%d) -> %d rects", layout_name, n, len(out))
        return out

    def make_targets(
        self, ids: list[str], rects: list[dict], *, shape: str = "rounded", radius: int = 12
    ) -> list[dict]:
        """
        Overlay の target 配列を生成（rect は window.bounds 相対座標）。
        """
        out: list[dict] = []
        for i, tid in enumerate(ids):
            r = rects[i]
            t: dict = {"id": str(tid), "shape": shape}
            if shape == "rounded":
                t["rect"] = {"x": int(r["x"]), "y": int(r["y"]), "w": int(r["w"]), "h": int(r["h"])}
                t["radius"] = int(radius)
            elif shape == "rect":
                t["rect"] = {"x": int(r["x"]), "y": int(r["y"]), "w": int(r["w"]), "h": int(r["h"])}
            else:
                # 本設計では rect/rounded を主に使用
                t["rect"] = {"x": int(r["x"]), "y": int(r["y"]), "w": int(r["w"]), "h": int(r["h"])}
            out.append(t)
        return out

    def build_set_targets(
        self,
        window: WindowSpec,
        ids: list[str],
        labels: list[str],
        freqs: list[float],
        layout_name: str,
    ) -> dict:
        """
        Overlay へ送る set_targets JSON（仕様どおり）。
        """
        if len(ids) != len(labels):
            raise ValueError("ids and labels must have the same length")
        if len(ids) != len(freqs):
            raise ValueError("ids and freqs must have the same length")

        rects = self.compute(window.bounds, layout_name, len(ids))
        targets = self.make_targets(ids, rects, shape="rounded", radius=12)
        msg = {
            "type": "set_targets",
            "window": {
                "monitor": int(window.monitor),
                "scale": float(window.scale),
                "bounds": {
                    "x": int(window.bounds.x),
                    "y": int(window.bounds.y),
                    "w": int(window.bounds.w),
                    "h": int(window.bounds.h),
                },
            },
            "targets": targets,
            "frequencies": [float(f) for f in freqs],
        }
        return msg
