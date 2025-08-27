# sra/view.py
"""
PySide6 UI: 質問表示・選択肢ボタン描画・軽量フィードバック。
Overlay の自動クリックと座標系を厳密に一致させるため、**物理ピクセル**の矩形を計算できる
ユーティリティ（内部）を提供する。

拡張:
- ウェルカム（待機）画面の追加：親しみやすい文言＋「はじめる」大ボタン（Overlay には座標を送らない）
- ブロック完了インターミッション画面：保存完了表示＋「次のアンケートへ」大ボタン（Overlay 非連携）
- デザインシステム（QSS）を適用する apply_theme(font_scale) を追加（丸みのある見やすい配色・大きめUI）
- 質問ボタンは objectName="primary" を付与（QSSで統一スタイル）

公開インターフェース（設計書セクション16）:
- class MainWindow(QtWidgets.QWidget)
  - geometry_bounds() -> dict
  - render_question(text, options, layout_name) -> list[str]
  - highlight(target_id, ms=300) -> None
  - set_status(...)
  - on_local_click(cb) -> None
  - show_welcome(on_start) -> None
  - show_block_complete(block_id, outfile) -> None
  - on_next_block(cb) -> None

内部ユーティリティ（公開IFには含めないが TrialEngine から使用可）:
  - _export_button_rects_physical(ids) -> list[dict]  # 画面の絶対座標(物理px)
"""

from __future__ import annotations

from typing import Callable, Optional, Dict, List
import logging

from PySide6 import QtCore, QtGui, QtWidgets

logger = logging.getLogger(__name__)


def _monitor_index_for_widget(w: QtWidgets.QWidget) -> int:
    """ウィジェットのフレーム中心が属するスクリーンのインデックスを返す（DIP座標）。"""
    app = QtWidgets.QApplication.instance()
    if app is None:
        return 0
    screens = app.screens()
    if not screens:
        return 0
    center = w.frameGeometry().center()
    for i, s in enumerate(screens):
        if s.geometry().contains(center):
            return i
    return 0


def _screen_at_global(pt: QtCore.QPoint) -> Optional[QtGui.QScreen]:
    """グローバル(DIP)座標 pt を含むスクリーンを返す。"""
    scr = QtGui.QGuiApplication.screenAt(pt)
    if scr is None:
        scr = QtGui.QGuiApplication.primaryScreen()
    return scr


def _to_physical(px_dip: int | float, dpr: float) -> int:
    """DIP→物理ピクセル（四捨五入・下限1pxを保証）。"""
    return max(1, int(round(float(px_dip) * float(dpr))))


class MainWindow(QtWidgets.QWidget):
    localClicked = QtCore.Signal(str)  # target_id

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("SRA — Subjective Report App")
        self.resize(960, 600)
        self.setObjectName("Root")

        # ============= ルート: StackedLayout（ウェルカム / 質問 / インターミッション） =============
        self._stack = QtWidgets.QStackedLayout(self)

        # ---- ウェルカムページ（Overlay 非連携） ----
        self._page_welcome = QtWidgets.QWidget(self)
        w_vbox = QtWidgets.QVBoxLayout(self._page_welcome)
        w_vbox.setContentsMargins(40, 40, 40, 40)
        w_vbox.setSpacing(24)

        self._welcome_title = QtWidgets.QLabel("体調の主観評価にご協力ください")
        self._welcome_title.setAlignment(QtCore.Qt.AlignCenter)
        self._welcome_title.setObjectName("title")

        self._welcome_body = QtWidgets.QLabel(
            "これから、いまの体調についていくつか質問が表示されます。\n"
            "迷うときは、いちばん近いものを選んでください。\n"
            "準備ができたら、下の大きなボタンを押してください。"
        )
        self._welcome_body.setAlignment(QtCore.Qt.AlignCenter)
        self._welcome_body.setWordWrap(True)
        self._welcome_body.setObjectName("body")

        self._btn_start = QtWidgets.QPushButton("はじめる")
        self._btn_start.setObjectName("cta")
        self._btn_start.setMinimumHeight(72)
        self._btn_start.setMinimumWidth(320)

        w_center = QtWidgets.QVBoxLayout()
        w_center.setSpacing(16)
        w_center.addWidget(self._welcome_title)
        w_center.addWidget(self._welcome_body)
        w_center.addSpacing(12)
        w_center.addWidget(self._btn_start, alignment=QtCore.Qt.AlignCenter)

        w_vbox.addStretch(1)
        w_vbox.addLayout(w_center)
        w_vbox.addStretch(2)

        self._stack.addWidget(self._page_welcome)

        # ---- 質問ページ ----
        self._page_question = QtWidgets.QWidget(self)
        q_vbox = QtWidgets.QVBoxLayout(self._page_question)

        self._status = QtWidgets.QLabel("Disconnected")
        self._status.setObjectName("status")

        self._question = QtWidgets.QLabel("")
        self._question.setWordWrap(True)
        self._question.setAlignment(QtCore.Qt.AlignCenter)
        self._question.setObjectName("question")

        self._btn_area = QtWidgets.QWidget()
        self._btn_area.setObjectName("btn_area")
        self._btn_layout = QtWidgets.QGridLayout(self._btn_area)
        self._btn_layout.setContentsMargins(12, 12, 12, 12)
        self._btn_layout.setSpacing(12)

        q_vbox.addWidget(self._status)
        q_vbox.addWidget(self._question, 1)
        q_vbox.addWidget(self._btn_area, 2)

        self._stack.addWidget(self._page_question)

        # ---- インターミッションページ（ブロック完了、Overlay 非連携） ----
        self._page_inter = QtWidgets.QWidget(self)
        i_vbox = QtWidgets.QVBoxLayout(self._page_inter)
        i_vbox.setContentsMargins(40, 40, 40, 40)
        i_vbox.setSpacing(24)

        self._inter_title = QtWidgets.QLabel("")
        self._inter_title.setAlignment(QtCore.Qt.AlignCenter)
        self._inter_title.setObjectName("title")

        self._inter_sub = QtWidgets.QLabel("")
        self._inter_sub.setAlignment(QtCore.Qt.AlignCenter)
        self._inter_sub.setObjectName("subtle")
        self._inter_sub.setWordWrap(True)

        self._btn_next_block = QtWidgets.QPushButton("次のアンケートへ")
        self._btn_next_block.setObjectName("cta")
        self._btn_next_block.setMinimumHeight(72)
        self._btn_next_block.setMinimumWidth(320)
        self._btn_next_block.clicked.connect(self._on_next_block_clicked)

        i_center = QtWidgets.QVBoxLayout()
        i_center.setSpacing(16)
        i_center.addWidget(self._inter_title)
        i_center.addWidget(self._inter_sub)
        i_center.addSpacing(12)
        i_center.addWidget(self._btn_next_block, alignment=QtCore.Qt.AlignCenter)

        i_vbox.addStretch(1)
        i_vbox.addLayout(i_center)
        i_vbox.addStretch(2)

        self._stack.addWidget(self._page_inter)

        # 状態
        self._id_to_button: Dict[str, QtWidgets.QPushButton] = {}
        self._on_local_click: Optional[Callable[[str], None]] = None
        self._on_next_block_cb: Optional[Callable[[], None]] = None
        self._on_start_cb: Optional[Callable[[], None]] = None

        # 初期はウェルカムページ（明示呼び出しが無い場合でも安全側）
        self._stack.setCurrentWidget(self._page_welcome)
        self._btn_start.clicked.connect(self._handle_start_clicked)

        # 既定テーマ（等倍）
        self._font_scale: float = 1.0
        self.apply_theme(font_scale=1.0)

        self.show()

    # ========================= テーマ（QSS） =========================
    def apply_theme(self, font_scale: float = 1.0) -> None:
        """
        丸みのある見やすい配色と十分なサイズ感の UI を QSS で適用。
        :param font_scale: ベース 16pt を基準に倍率指定（例: 1.2 で 19.2pt）
        """
        try:
            self._font_scale = max(0.7, min(1.6, float(font_scale)))
        except Exception:
            self._font_scale = 1.0

        base_pt = int(round(16 * self._font_scale))
        status_pt = max(10, int(round(12 * self._font_scale)))
        question_pt = max(14, int(round(18 * self._font_scale)))
        body_pt = max(12, int(round(15 * self._font_scale)))
        title_pt = max(18, int(round(24 * self._font_scale)))
        cta_pt = max(14, int(round(18 * self._font_scale)))

        # アプリ共通フォント（丸みのある系があれば優先）
        family_candidates = [
            "Noto Sans JP",
            "Rounded M+ 1c",
            "Yu Gothic UI",
            "Segoe UI",
            "Meiryo UI",
            "Arial",
            "Sans-Serif",
        ]
        fam = next((f for f in family_candidates if QtGui.QFontInfo(QtGui.QFont(f)).family()), "Sans-Serif")
        app_font = QtGui.QFont(fam)
        app_font.setPointSize(base_pt)
        QtWidgets.QApplication.setFont(app_font)

        qss = f"""
        QWidget#Root {{
            background: #F7F7F7;
            color: #1F2937;
        }}
        QLabel#status {{
            color: #4B5563;
            font-size: {status_pt}pt;
        }}
        QLabel#question {{
            font-weight: 600;
            font-size: {question_pt}pt;
        }}
        QLabel#title {{
            font-weight: 700;
            font-size: {title_pt}pt;
        }}
        QLabel#body {{
            color: #374151;
            font-size: {body_pt}pt;
        }}
        QLabel#subtle {{
            color: #6B7280;
            font-size: {body_pt}pt;
        }}
        QWidget#btn_area {{
            background: transparent;
        }}
        QPushButton {{
            border: none;
            border-radius: 12px;
            padding: 12px 20px;
            min-height: {max(48, int(56 * self._font_scale))}px;
        }}
        QPushButton#primary {{
            background: #2AB7A9;
            color: white;
        }}
        QPushButton#primary:hover {{ background: #25A197; }}
        QPushButton#primary:pressed {{ background: #1F8C83; }}
        QPushButton#cta {{
            background: #2AB7A9;
            color: white;
            font-weight: 600;
            font-size: {cta_pt}pt;
        }}
        QPushButton#cta:hover {{ background: #25A197; }}
        QPushButton#cta:pressed {{ background: #1F8C83; }}
        """
        self.setStyleSheet(qss)

    # ========================= 公開 API =========================
    def geometry_bounds(self) -> dict:
        """
        Overlay の window.bounds と互換の dict を返す（物理ピクセル）。
        - 位置はウィンドウフレームのグローバル原点（左上）
        - サイズはフレーム含むウィンドウ矩形
        """
        frame_geo = self.frameGeometry()  # DIP座標
        top_left_dip = frame_geo.topLeft()
        screen = _screen_at_global(top_left_dip)
        dpr = float(screen.devicePixelRatio()) if screen else float(self.devicePixelRatioF())
        x = int(round(top_left_dip.x() * dpr))
        y = int(round(top_left_dip.y() * dpr))
        w = _to_physical(frame_geo.width(), dpr)
        h = _to_physical(frame_geo.height(), dpr)
        monitor = _monitor_index_for_widget(self)
        scale = float(dpr)  # OSスケール相当として dpr を送る
        d = {"monitor": monitor, "scale": scale, "bounds": {"x": x, "y": y, "w": w, "h": h}}
        logger.debug("geometry_bounds(phys): %s", d)
        return d

    def show_welcome(self, on_start: Callable[[], None]) -> None:
        """
        ウェルカム（待機）画面を表示。Overlay には座標を送らない。
        """
        self._on_start_cb = on_start
        self._stack.setCurrentWidget(self._page_welcome)
        logger.info("welcome screen shown")

    def render_question(self, text: str, options: list[str], layout_name: str) -> list[str]:
        """
        表示更新。戻り値は Overlay の target_id に対応する `opt1..optN` リスト。
        ※ 実際に Overlay へ送る rect は _export_button_rects_physical() で取得すること。
        """
        # 必ず質問ページへ遷移（ウェルカム/インターミッションから復帰）
        if self._stack.currentWidget() is not self._page_question:
            self._stack.setCurrentWidget(self._page_question)

        self._question.setText(text)
        # 既存ボタンを除去
        for btn in list(self._id_to_button.values()):
            btn.setParent(None)
        self._id_to_button.clear()

        # UI上のシンプルなグリッド（見た目優先）。Overlay 用の矩形は実ボタン位置から物理算出。
        n = len(options)
        ids = [f"opt{i+1}" for i in range(n)]

        # ざっくり列数（2〜4）
        cols = max(2, min(4, n))
        # 追加
        for i, (tid, label) in enumerate(zip(ids, options)):
            r, c = divmod(i, cols)
            btn = QtWidgets.QPushButton(label)
            btn.setObjectName("primary")
            # 当たりを大きく
            btn.setMinimumHeight(max(48, int(56 * self._font_scale)))
            btn.setMinimumWidth(max(140, int(180 * self._font_scale)))
            btn.clicked.connect(lambda _=False, t=tid: self._on_button_clicked(t))
            self._btn_layout.addWidget(btn, r, c)
            self._id_to_button[tid] = btn

        # レイアウト確定後にジオメトリが安定するよう1回 processEvents
        QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 1)
        return ids

    def highlight(self, target_id: str, ms: int = 300) -> None:
        btn = self._id_to_button.get(target_id)
        if not btn:
            return
        orig = btn.styleSheet()
        btn.setStyleSheet(orig + "; outline: 3px solid #FFB703;")
        QtCore.QTimer.singleShot(ms, lambda: btn.setStyleSheet(orig))

    def set_status(
        self,
        *,
        connected: bool,
        block_id: str,
        trial_index: int,
        rt_ms: int | None,
        confidence: float | None,
    ) -> None:
        s = "Connected" if connected else "Disconnected"
        if rt_ms is not None:
            s += f" | RT {rt_ms} ms"
        if confidence is not None:
            s += f" | conf {confidence:.2f}"
        s += f" | block={block_id} trial={trial_index}"
        self._status.setText(s)

    def on_local_click(self, cb: Callable[[str], None]) -> None:
        self._on_local_click = cb

    # ---- インターミッション（ブロック完了） ----
    def show_block_complete(self, block_id: str, outfile: str) -> None:
        """
        ブロック完了の完了画面を表示。Overlay へは何も送らない。
        「次のアンケートへ」ボタンはローカル UI のみ。
        """
        self._inter_title.setText(f"お疲れさまでした")
        self._inter_sub.setText(f"保存先: {outfile}")
        self._stack.setCurrentWidget(self._page_inter)
        logger.info("block complete shown: id=%s file=%s", block_id, outfile)

    def on_next_block(self, cb: Callable[[], None]) -> None:
        """「次のアンケートへ」ボタン押下時のコールバックを登録。"""
        self._on_next_block_cb = cb

    # ========================= 内部（Overlay 整合のための物理矩形エクスポート） =========================
    def _export_button_rects_physical(self, ids: List[str]) -> List[dict]:
        """
        現在表示されているボタンの矩形を、**画面の絶対座標（物理ピクセル）**で返す。
        Overlay に送る targets[].rect としてそのまま使用できる形式。
        戻り値は ids と同じ順序になる（ウェルカム/インターミッションのCTAは含めない想定）。
        """
        rects: List[dict] = []
        missing: List[str] = []
        for tid in ids:
            btn = self._id_to_button.get(tid)
            if btn is None:
                missing.append(tid)
                rects.append({"x": 0, "y": 0, "w": 1, "h": 1})
                continue

            # ボタン左上のグローバル(DIP)座標
            top_left_dip: QtCore.QPoint = btn.mapToGlobal(QtCore.QPoint(0, 0))
            # ボタンのDIPサイズ
            w_dip = btn.width()
            h_dip = btn.height()

            # 所属スクリーン & DPR（Per-Monitor DPI に対応）
            screen = _screen_at_global(top_left_dip)
            dpr = float(screen.devicePixelRatio()) if screen else float(self.devicePixelRatioF())

            # 物理ピクセルへ変換（絶対座標）
            x_px = int(round(top_left_dip.x() * dpr))
            y_px = int(round(top_left_dip.y() * dpr))
            w_px = _to_physical(w_dip, dpr)
            h_px = _to_physical(h_dip, dpr)

            rects.append({"x": x_px, "y": y_px, "w": w_px, "h": h_px})

        if missing:
            logger.warning("export_button_rects_physical: missing button ids=%s", missing)
        logger.debug("export_button_rects_physical(phys): %s", rects)
        return rects

    # ========================= 内部（イベント） =========================
    def _on_button_clicked(self, tid: str) -> None:
        logger.debug("local click: %s", tid)
        self.localClicked.emit(tid)
        if self._on_local_click:
            try:
                self._on_local_click(tid)
            except Exception:
                logger.debug("on_local_click error", exc_info=True)

    def _on_next_block_clicked(self) -> None:
        """インターミッションの「次のアンケートへ」ボタンクリック（ローカル UI のみ）。"""
        logger.info("next-block button clicked")
        cb = self._on_next_block_cb
        if cb:
            try:
                cb()
            except Exception:
                logger.debug("on_next_block callback error", exc_info=True)

    def _handle_start_clicked(self) -> None:
        """ウェルカムの「はじめる」ボタン（Overlay 非連携）。"""
        logger.info("welcome start clicked")
        if self._on_start_cb:
            try:
                self._on_start_cb()
            except Exception:
                logger.debug("on_start callback error", exc_info=True)
        # ここでは自動で質問ページへは戻らない（TrialEngine 側の flow が render_question を呼ぶ）
