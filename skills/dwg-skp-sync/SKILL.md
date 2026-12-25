---
name: dwg-skp-sync
description: Sync CAD changes to the open source-bound SketchUp white model. A CAD selection normally scopes the update. Empty selection or a newer DWG save triggers a whole-model comparison. Sync covers walls, columns, curtains, source-bound openings and whole slabs with bound holes and drop zones. Use for dwg-skp-sync,「同步我目前選取的牆」or whole-model delta sync. Initial modeling and explicit batch rebuilds use dwg-layered-skp.
---

# 同步目前開啟的來源綁定白模

使用 `python scripts/dwg_skp_sync.py` 加上下表參數。JOB 指與目前 SKP 綁定的工作目錄。先確認 CAD 文件、SKP GUID／路徑與編輯狀態。

日常使用 `dwg-skp-sync sync JOB`（或 `python scripts/dwg_skp_sync.py sync JOB`）。它依即時來源與意圖綁定定位 SKP、讀取 CAD、列出差異並詢問 `[y/N]`。有多個符合的視窗時，以 `--port` 指定。先看計畫可加 `--dry-run`，已有本次套用授權可加 `--yes`。確認後會重讀 CAD，內容相符才套用，計畫與收據存於 JOB 的 `.sync-runs`。

單步同步有 Pickfirst 時取局部快照，空選取、`--mode model` 或 `Ctrl+S` 改變主 DWG 基準時取完整快照。局部直牆新輪廓可用 `--live-cad-geometry --auto-match-position`。需手動指定兩次快照，或有較細的局部設定時，沿用下表的 `plan`／`apply`。

| 次序 | 命令與決策 |
|---|---|
| 1．查環境 | `doctor` 查本機依賴與宣告能力。 |
| 2．辨識模型 | `status --context` 唯讀取得目前模型、來源、意圖與 modified／葉件編輯狀態。 |
| 3．定位基底 | 需定位 job 時用 `select-base SOURCE --current POINTER --task live-sync --live-snapshot SNAPSHOT`。以實際開啟模型綁定為準。 |
| 4．確認同步範圍 | `preflight JOB --task geometry-sync`。已採用漏件走 repair-missing 並指定來源 ID。新增採用意圖走 intent-revision，轉 revise、review 與預覽核定。 |
| 5．規劃 | `plan_allowed=true` 後依 `selection_required` 讀取完整、新鮮的 Pickfirst。以 `plan JOB --output PLAN` 加上該模式的參數建立計畫。明示 remove_wrong 以 SKP 明選來源葉件為準。 |
| 6．套用 | `apply PLAN --confirm-sha256 SHA --receipt RECEIPT` 加上該模式的新讀取參數。核對收據、實際件數、Undo 名稱及儲存狀態。 |

## 兩步式選取分流

- **有選取**。用 `cad_inspect_selection(include_vertices=true)` 讀取 30 秒內完整選取。局部直牆改長／重畫可加 `--live-cad-geometry --auto-match-position`。套用前重讀完整選取，傳入 `--current-selection-json FRESH`。明示 remove_wrong 的目標與刪除條件見[局部動作](references/live-repair.md)。
- **實際空選取**。只有完整 EMPTY_SELECTION 且數量為零才走整模。比對當前 CAD 記憶體及 SKP 全部幾何，只更新有差異的支援構件。套用前執行 `cad-read JOB --output FRESH`，傳入 `--current-cad-model-json FRESH`。缺快照、截斷或讀取失敗立即停止。
- **DWG 已存檔變更**。`--mode auto` 即使有 Pickfirst 也整模比對，`--mode selection` 會阻擋。前檢若顯示 `saved_source_pending: true`，可以直接規劃整模。確認同檔、單位及 XREF 後才允許推進基準，未支援來源依 ID／圖層處理或走 revise。

## 硬性契約

- plan／apply 共用單份計畫信封，以 plan_sha256 綁定模型、來源、目標、建立內容與寫入政策。套用前重驗來源／參照、CAD 觀察與 SKP 身分及幾何。漂移須重新規劃。
- 刪除限已授權的唯一目標。整模須有完整 CAD 證據證明來源已移除；局部不得擴及未授權構件或修改樓板。
- 幾何變更與存檔基準推進一起提交為一筆 Undo。驗證失敗整筆 abort。幾何與基準均相同時回傳 unchanged。不存檔、不建新 SKP、不換模、不反寫 CAD。
- 收據若含 receipt_persistence_error，模型可能已提交，停止並保留結果，不重試 apply。
- 同步只共用已驗證的核心 runtime，絕不載入初建組裝器。工作檔診斷、草稿與歷史收據均不能取代即時實讀或授權。

## 按需閱讀

- 能力、計畫欄位、阻擋與錯誤處置見[同步契約](references/sync-contracts.md)。
- 選取與完整命令見[局部同步](references/live-repair.md)、[整模同步](references/whole-model-sync.md)。
- 工作版本、決策與索引見[共用決策](references/decisions-and-index.md)。
