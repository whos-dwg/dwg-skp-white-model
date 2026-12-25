---
name: dwg-layered-skp
description: Parse DWG or DXF architectural plans and generate source-layered SketchUp white models through source review, approval and native-file validation. Use for initial modeling or an explicit batch rebuild. Use dwg-skp-sync for updates to an open source-bound model.
---

# DWG 分層 SKP 白模

用本包 `scripts/dwg_to_skp.py` 解析 DWG／DXF 或正規化 JSON。先以 `doctor --summary` 確認就緒層級。接手既有案件先核對 current／adopted 與 `select-base`，局部或整模同步改用 [dwg-skp-sync](../dwg-skp-sync/SKILL.md)。來源、作用樓層及既有核定依工作版本核對。[日常流程](references/workflow.md) · [完整操作指引](references/operating-guidance.md)。

建模一律走正式 CLI。建模期間禁止讀 `src/` 或 `scripts/runtime/`、撰寫臨時幾何／繪圖腳本（如 `prepare-*.py`、`trace-*.py`、`render-*.py`）、沿用 `work/` 中的舊手寫腳本，或手改 `decisions.json`。

1. 依序 `inspect` → 完整 `source-report` → `triage` → `propose-slab`（或 `slab-review --propose`）→ `render-preview`。盤點所有封閉孔隙、叉號井道、樓梯和電梯。圖層名僅供提示，逐圖元 ID 保留凹形／U 形柱原界，門搭配兩側門肢／回牆及過梁驗證。
2. 看圖後一次列出尚需真人決定的項目。① 單位倍率。② 是否複製上方板及板底、門窗高度。③ 降板文字單位（如 50 或 500 mm）及上下板各自的控制界線。④ 混合角色未解衝突與草案策略，預設圖證充分者建 3D，其餘保留 2D 參考。禁止分輪追問，90° 門弧、窗框分格、同圖標籤配對及宿主對齊由 Codex 查證。
3. 用 `batch-decide --plan` 批次處理已確認事項，以 `edit-decisions --patch-json` 套用來源與決策版本綁定補丁。`underside-project` 補實際板底投影依據，必要時用 `prepare-base`。[批次操作](references/workflow-data-contract-v1.md#多項決策與組裝後缺口)。
4. 用 `review` 核對逐孔清冊、來源歸帳與原生幾何。僅在當版取得零阻擋的 `review_sha256` 且完成 `render-preview --3d` 後，才請求最終建模核定。取得真人同意後 `approve`、`build`，交付前必查 `<stem>.delivery_overlay.png` 與 `delivery_qa.json` 的來源對照重開 SKP。已核定案用 `revise` 另版。

RC 樓板按原外界與孔位整片等厚，缺厚度依據採 200 mm。樓梯整間含平台挖洞，逐孔綁作用板。牆柱與全高帷幕按當地板底收高。防火門及捲簾保留 2D 證據，門洞仍按宿主處理。葉群組沿用來源 Tag 策略，原始邊面為 Untagged。[樓板契約](references/rc-slabs.md) · [幾何辨識](references/recognition-preflight.md)。

同來源單位的新案可用 `profile export` 匯出已審查慣例，再用 `profile apply` 對新案當版 triage 預覽草稿補丁。混合角色、方案與樓梯留待本案判讀。套用只改草稿，仍須當版預覽核定。材料優先序須明示選用。[慣例操作](references/operating-guidance.md#重用已審查的圖層慣例)

來源系統重用須明示 `--source-profile organization/profile@version`。不補造幾何或任意調容差。無法證明的材料、宿主、樓板區域、構造及來源用途列具體阻擋。[來源規則](references/source-profiles.md) · [資料契約](references/workflow-data-contract-v1.md) · [幾何契約](references/common-geometry.md)。
