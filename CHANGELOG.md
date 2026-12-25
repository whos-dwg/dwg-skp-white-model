# 變更紀錄

## 0.3.0 — 2026-12-25（Pre-release）

- 新增圖學優先平面辨識與混合角色細粒度綁定，依個別圖元 ID 區分板界線、雙線牆與封閉飾柱，補強門窗圖學判讀與門側牆／過梁／宿主聯合收口。
- 新增官方 `propose-slab`（與 `slab-review --propose`），純幾何過濾修訂雲線、合成單一外圍板界包絡，並自動盤點電梯井、樓梯、管道間與挑空孔位（排除結構柱誤判）。
- 強化樓板與 QA 引擎：新增全板孔位盤點門檻、降板預設 `boundary_control="top"` 與實面比對、直段中點測厚、`≤ 0.2 mm` 微米 Z 自動投影稽核，以及 `review`／`build` 共用 2D 參考預檢。
- 新增 `render-preview --3d [--hide-overhead]` 3D 白模等角預覽，以及 `build` 重開原生 `.skp` 後自動輸出 `<stem>.delivery_overlay.png` 原圖疊合驗收圖。
- 新增認證多視窗即時同步、已存 DWG 修訂原子同步、離線 `.NET SDK` 主機解析、預編譯 CAD reader 快取與高圖元數解析／證據圖效能最佳化。
- 改採建置期成對技能打包（`tools/package_skill.py`、`tools/install_skill.py --build`），精簡工作流程與技能操作指引，並更新成對技能下載包 `dwg-skp-skills-v0.3.0.zip`（含 `tools/package_skill.py`）與校驗檔。

隔離公開快照完整測試：2,525 passed、129 subtests passed、87 skipped、0 failed；見[驗證紀錄](docs/VALIDATION.md)與 [v0.3.0 說明](docs/releases/v0.3.0.md)。

## 0.2.1 — 2026-10-27（Pre-release）

- 修正 Windows 打包換行經 Git 正規化後，造成同步技能核心清單雜湊不符，導致安裝與啟動失敗。
- 固定發布文字與清單為 UTF-8／LF，並固定清單排序；保留完整性與版本混用檢查。
- 新增 LF／CRLF、檔案建立順序及 Git source archive 的成對安裝／竄改拒絕回歸。
- 修正原生測試依賴既有 work/slab-tests 目錄的前置條件。
- 更新成對技能下載包及校驗檔。升級時先更新核心，再更新同步技能。

完整候選測試：852 passed、127 subtests passed；見 [驗證紀錄](docs/VALIDATION.md)及 [v0.2.1 說明](docs/releases/v0.2.1.md)。

## 0.2.0 — 2026-10-25（Pre-release）

本次公開預覽版本以 `v0.2.0` 發布。公開內容為乾淨的程式、技能、測試、文件與合成範例快照，不包含既有本機 Git 歷史或專案成果。

### 功能

- 唯讀解析 DWG／DXF 或抽取 JSON，保留來源圖層、巢狀實例與單位正規化資料。
- 結合幾何與來源證據辨識牆、柱、帷幕、開口與樓板孔域，產生核定預覽。
- 將使用者核定綁定指定預覽版本，寫出原生分層 SKP 並重新讀入驗證。
- 由真實 CAD 選取驅動既有白模的局部同步；實際空選取時完整比對並更新有差異的支援構件。
- 在整模模式支援來源綁定整片樓板、孔洞、降板與連帶牆柱板底收高。
- 核心／同步技能共用 runtime，以 manifest 與相依雜湊檢查版本一致性。

### 文件與範例

- 完整 README、架構、貢獻指南、安全回報、GitHub 發布欄位與 Release 草稿。
- 可重跑的合成平面 JSON、由程式產生的候選平面及流程圖。
- GitHub 問題回報、功能提案與 PR 範本。

已知限制、安裝與使用方式見 [README](README.md)；版本說明見 [v0.2.0 Release 文案](docs/releases/v0.2.0.md)。
