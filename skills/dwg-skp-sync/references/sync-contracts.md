# 同步計畫、回傳值與例外處理

## 單步同步與多視窗

- `dwg-skp-sync sync JOB --dry-run` 自動讀取目前 AutoCAD 與相符 SKP，將信封存為 `JOB/.sync-runs/<timestamp>-plan.json`。正式同步以互動 `[y/N]` 或 `--yes` 授權，完成後同目錄寫入 `<timestamp>-receipt.json`。
- 無選取、指定 `--mode model` 或主 DWG 的 `Ctrl+S` 存檔基準變動時使用完整 `cad-read`。其餘局部同步由 `ReadActiveSelection2026.ps1` 唯讀擷取 Pickfirst，並保留既有模型空間、編輯狀態與 owner 檢查。可用 `--selection-json` 或 `--cad-model-json` 覆寫規劃快照。套用前原生重讀，並以內容簽章及讀取時間核對已確認計畫。確認超過預設 15 秒會提示重抓（`--stale-refresh-seconds` 可調整），CAD 差異改變就中止並重新規劃。
- 每個 SketchUp 程序優先使用本機 51236 埠，已被占用時由系統分配埠。註冊檔在 `%LOCALAPPDATA%\dwg-skp\sessions`（可由 `DWG_SKP_SESSION_DIR` 覆寫），保存程序、埠及 session 憑證。Python 用該憑證查詢當前模型身分，空白視窗後續開檔或另存會在下次查詢反映。多個匹配時，依輸出的 PID、埠及模型資訊選用 `--port`。公開 health 僅回傳連線與協議資訊，憑證只用於註冊與本機認證，不寫入計畫、收據或命令輸出。

## 規劃前

1. 本機 doctor 檢查同層核心、橋接器與 authority。status --context 只讀目前綁定。缺工作資料時先定位既有 document.json，再核對主 DWG、外部參照與核定版本。
2. intent-revision 直接分流。其他 preflight 先驗已知尺寸與決策，再查目前 CAD／SKP。來源葉件編輯中須先退出；分類容器可保持開啟。局部須有 `partial_snapshot_version: 1.0`，整模須有 `whole_model_sync_version: 1.0` 及 `slab_sync_version: 1.0`。
3. repair-missing 以 `--source-entity-id ID` 指明已採用來源。新增採用或參考改實體須另版審查；只新增補件用核心 revise --additive-scope-json，並驗證與目前實讀相符的 saved-copy。未儲存模型不能以舊磁碟副本取代。

## 來源、目標與信封

- 除明示 remove_wrong，CAD 須提供 30 秒內完整選取。局部模式以世界外框找出相依範圍，再讀局部網格。整模需同源 EMPTY_SELECTION、count 與 returned_count 為 0、objects 為空且 truncated=false，讀取目前記憶體與全部 SKP 幾何。`--full-model` 是局部診斷選項。
- 只接受唯一來源或已證明的位置、方向、厚度與重疊關係。保留牆內腔、門窗淨空、板底、實讀父組織、Tag 與世界座標。整模更新整片板須有作用板、孔洞、降板與標高綁定；僅從完整 CAD 判斷來源是否已刪。局部 remove_wrong 必須明選有來源屬性的 SKP 葉群組。
- 磁碟與橋接傳輸使用 `dwg-skp-live-repair-plan-envelope-v2`，只含 schema、plan_sha256、body_json。body_json 保存唯一的 v1 本文，涵蓋 model、source、targets、create、write_policy；plan_sha256 核對本文 UTF-8 位元組。用同一份信封及其 SHA 套用；補件或更新不得自行改目標、擴大選取或合併其他計畫。
- 套用前重新實讀 CAD 與 SKP。整模 CAD 快照須晚於規劃讀取，內容相同且仍在 30 秒內。局部重讀當前完整選取與相依範圍。世界座標驗證微小幾何的材積與底面網格。

## CLI 結果與處置

| 回傳欄位或狀態 | 操作 |
|---|---|
| plan_allowed=false | 讀 evidence_needed 與 next_action。若 route 為 revise_review_approve，走另版預覽核定。 |
| blocked／fail／error | CLI 結束碼 2。讀取訊息與具體缺項，修正來源、能力或歧義後重做受影響步驟。 |
| up_to_date | 新鮮度與漂移驗證通過才回 unchanged，無 Undo。 |
| applied | 核對實際變更件數、Undo 名稱、model_saved=false 與 new_skp_created=false。 |
| receipt_persistence_error | 收據寫入失敗時交易可能已提交。保留回傳結果，停止套用。 |

橋接協議與快照欄位見[同步資料契約](sync-contract.md)。樓板與構件狀態見[整模同步](whole-model-sync.md)，總成與淨空見[共用幾何契約](../../dwg-layered-skp/references/common-geometry.md)。工作檔的 source-report、提案、板底診斷、edit-decisions 與修訂流程見[初建資料契約](../../dwg-layered-skp/references/contracts-and-schemas.md)。工作草稿與診斷不連線；同步須按當次模型、來源與授權執行。
