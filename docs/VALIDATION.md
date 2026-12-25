# v0.3.0 預覽版驗證紀錄

發布候選驗證日期：2026-12-25。測試在隔離的公開來源快照上執行（`PYTHONUTF8=1`、`DWG_RUN_NATIVE_TESTS=1`），使用合成資料與可用本機 SketchUp C API 原生執行階段。

| 檢查 | 結果 |
| --- | --- |
| 完整測試套件（含原生 SketchUp C API） | **2,525 passed**、**129 subtests passed**、87 skipped、**0 failed**、0 errors（約 26 分 19 秒） |
| 87 項 skipped 分布 | 59 項需獨立隔離 Ruby DLL 執行階段；26 項需選配外部原生／歷史夾具環境變數；1 項需離線 .NET SDK 參考組件；1 項需選配歷史傳輸基準用戶端 |
| 成對技能 ZIP 解壓安裝驗證 | 解壓 `downloads/dwg-skp-skills-v0.3.0.zip`（334 檔），完成核心與同步的 `dry-run`、正式安裝、無關目錄 `--help` 及 `doctor` 共 **8/8 指令通過**；回報 `authority.status = ready`、`native.available = true` |
| 合成 JSON 範例 | 執行 `inspect examples/synthetic-plan.json` 回傳預期 `blocked`（exit code 2），不產生 `approval.json` 與 `.skp` |
| 文件、YAML 與 SVG 檢查 | 16 份 Markdown、60+ 條本地連結、Issue 表單與 SVG 資產均通過檢查，0 缺連、0 敏感路徑殘留 |

環境為 Windows、Python 3.13.13、Shapely 2.2.0、Matplotlib、SketchUp 2025 C API（`SketchUpAPI.dll`）。所有測試直接匯入公開快照 `src/dwg_semantic/` 執行，未引用本機工作暫存或客戶圖面。

## 重跑

依 README 安裝測試依賴後執行：

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONPATH = (Resolve-Path src).Path
.\.venv\Scripts\python.exe -m pytest tests -q
```

具備 SketchUp 原生環境時設定 `$env:DWG_RUN_NATIVE_TESTS = "1"`。缺少獨立 Ruby DLL、離線 .NET SDK 或選配外部夾具時，相關測試會如實標記 `skipped`。

## 範圍

本次驗證涵蓋完整 Python 單元／整合測試、SketchUp C API 原生寫出與重新讀回、建置期打包與成對技能 ZIP 解壓安裝；未於現場互動操作開啟中的 AutoCAD／SketchUp UI 同步與 Undo／Redo，因此維持 Pre-release。這些結果不代表任意圖面、所有原生軟體版本或真實專案均已完成驗證。
