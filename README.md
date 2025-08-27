# SRA — 主観報告アプリ（Hackathon 2025 連携版）

SSVEP Overlay Clicker と連携して、**最大 2〜6 択の主観報告**（痛み・息苦しさ・活動度など）を**フリッカ選択 → 自動クリック**で確定・記録します。  
EEG 実機（Unicorn）/合成決定の双方で同一フローを動かせます。

> ⚠️ 医療上の参考情報として設計していますが、診断を代替するものではありません。緊急症状が疑われる場合は直ちに医療機関へ。

---

## 目次
- [機能ハイライト](#機能ハイライト)
- [前提・依存](#前提依存)
- [ディレクトリ構成](#ディレクトリ構成)
- [セットアップ](#セットアップ)
- [クイックスタート](#クイックスタート)
- [設定ファイル（questions.yaml）](#設定ファイルquestionsyaml)
- [アプリの使い方](#アプリの使い方)
- [開発メモ](#開発メモ)
- [トラブルシューティング](#トラブルシューティング)
- [ログ仕様](#ログ仕様)
- [ライセンス](#ライセンス)

---

## 機能ハイライト
- **/v1 固定の WS プロトコル**で Overlay と接続（新規フィールド追加なし）
- **物理ピクセル座標**で `set_targets` を送信 → Overlay が**中心クリックを注入**
- `decision / cancel / heartbeat` を非同期ストリームで受信、**ログを即時追記**
- GUI は PySide6、**qasync**で UI をブロックせず動作
- **臨床ユース想定の設問セット**（胸痛・息苦しさ・活動度など）を同梱

---

## 前提・依存
- **Python 3.11**
- パッケージ：PySide6, websockets (v12系), qasync, PyYAML, tzdata(Windows)
- 連携先：**SSVEP Overlay Clicker**
  - WS サーバ：`ws://127.0.0.1:9414/v1`（**/v1 厳守**）
  - メッセージ：`register_app / set_targets / clear_targets / set_mode`（→Overlay）、`decision / cancel / heartbeat`（←Overlay）

---

## ディレクトリ構成
```

subjective-report-app/
app/               # エントリポイント
    run_sra.py
sra/               # ライブラリ（公開IFは設計書セクション16参照）
    __init__.py
    ws_client.py
    trial_engine.py
    layout.py
    view.py
    logger.py
    config.py
config/
    questions.yaml   # 体調モニタリング用の設問セット（医療向け）
tools/
    quick_preview_layout.py  # set_targets だけを送り可視確認
Pipfile
README.md

````

---

## セットアップ

### 1) 依存インストール（pipenv 推奨）
```bash
pipenv install --dev
pipenv sync
````

または `pip`:

```bash
pip install "PySide6>=6.7,<6.8" "websockets>=12,<13" "qasync>=0.27,<0.28" "PyYAML>=6,<7" tzdata
```

### 2) Overlay/Decision の起動

別プロジェクト（SSVEP Overlay Clicker）側で:

```bash
python -m app.run_overlay --path /v1
python -m app.run_sim_decision --ws ws://127.0.0.1:9414/v1 --amp 10 --noise 1
```

---

## クイックスタート

### SRA を起動

```bash
# Pipfile の scripts を利用
pipenv run run
# 直指定
python -m app.run_sra --ws ws://127.0.0.1:9414/v1 --questions config/questions.yaml
```

### レイアウトの即席プレビュー（フリッカ確認）

```bash
python -m tools.quick_preview_layout \
  --ws ws://127.0.0.1:9414/v1 \
  --layout row4 --n 4 \
  --bounds 100,100,800,280 --monitor 0 --scale 1.0 \
  --hold 30 --clear-after -v
```

* `--bounds` は **物理ピクセル**（`x,y,w,h`）
* `--scale` は OS スケール（例 1.0, 1.25, 1.5）

---

## 設定ファイル（`questions.yaml`）

`config/questions.yaml` は、**言語化が難しい人でも 2〜4 択で体調を伝えられる**ように設計。
初回インテーク＋複数回のモニタリングで**推移**と**介入ポイント**を把握します。

* 4択：`[12, 10, 15, 20]`
* 3択：`[12, 15, 10]`
* 2択：`[12, 10]`

> 近接ボタンに類似周波数が並ばないよう、**配列順**でバランスを取っています。
> 詳細は `config/questions.yaml` を参照。

---

## アプリの使い方

1. Overlay/Decision を起動
2. `run_sra.py` を起動（`--questions` で YAML を指定）
3. SRA ウィンドウ上に質問と選択肢が表示される
4. **Overlay のフリッカを注視** → Decision が `winner` → Overlay が**クリック注入** → SRA が**decision を受信・ログ**
5. ISI（既定 600ms）で次のトライアルへ

> ロギングの**正**は `decision` 受信イベントです（UI クリックはハイライトのみ）。

---

## 開発メモ

* **非同期設計**：`qasync` で PySide6×asyncio を単一ループに統合（`time.sleep()`禁止）
* **WS**：`websockets v12`。`WSClient` は自動再接続 & 自動 `register_app` 再送
* **座標**：`window.bounds` と `targets.rect` は**物理ピクセル**。SRA 側で `devicePixelRatioF()` を見て算出
* **周波数**：基本は **SRA が `frequencies` を明示**（トライアル間の安定性のため）
* **スクリプト**：

  ```bash
  pipenv run fmt     # black
  pipenv run lint    # ruff + mypy
  pipenv run test    # pytest -q
  ```

---

## トラブルシューティング

### クリックが動かない/ズレる

* Overlay の **OS クリック注入**には権限が必要な場合あり → **SRA と Overlay を同等権限（管理者）で起動**
* **/v1 パス不一致**：SRA の `--ws` が `/v1` か確認
* **座標スケール**：`window.bounds`/`targets.rect` が**物理ピクセル**になっているか（DPI スケーリング注意）
* Overlay のログに `[Click] (noop)` が出る→ クリックインジェクタが No-Op。OS 別実装/権限を確認

### イベントが来ない

* Overlay 側ログに `reject path` → `/v1` を確認
* Decision が **active\_frequencies** を受領してからでないと `winner` は出ません
  （SRA は `set_targets` を送るだけ。active 周波数の配信は Overlay → Decision 経路）

---

## ログ仕様

`logs/events.csv`（UTF-8, 追記）に以下を記録します。

| 列名                        | 内容                          |
| ------------------------- | --------------------------- |
| session\_id               | 起動時に採番（8桁）                  |
| timestamp\_iso            | ローカルTZの ISO8601             |
| block, trial, qid         | 実行中ブロック/トライアル識別             |
| type                      | `decision` or `cancel`      |
| target\_id, label         | 選択ターゲット（UI ID と同じ）          |
| freq, confidence, snr\_db | Overlay 由来（snr\_db は空の場合あり） |
| rt\_ms                    | 反応時間（Overlay の `rt_ms`）     |
| canceled, reason          | cancel 時に使用                 |
| note                      | 任意メモ                        |

---

## ライセンス

プロトタイプ用途。詳細はご相談ください。

---

## 参考コマンド集

**SRA 起動（詳細ログ）**

```bash
python -m app.run_sra --ws ws://127.0.0.1:9414/v1 --questions config/questions.yaml -vv
```

**プレビュー（4択/30秒）**

```bash
python -m tools.quick_preview_layout --layout row4 --n 4 --bounds 200,200,900,240 --hold 30 --clear-after -v
```
