# 來源報告與決策草稿

## 來源版本與候選選用

來源／診斷與決策編修使用[正式資料契約](workflow-data-contract-v1.md)：`source-report --evidence-map` 按來源／圖層／實例／typed 候選輸出局部 SVG／可選 PNG；`edit-decisions --patch-json` 僅改未核定草稿並保存 before／after，`decision-history --edit-id` 讀回理由及版本。已核定工作仍須 revise。圖面是有版本基準的證據呈現，不是新核定或原生 QA。

先產一份未篩選 `source-report`，後續篩選／局部圖用 `--from-report <報告目錄>`，依來源、規則、分類、決策、runtime 與產物 bytes 核重用；缺綁定舊報告或漂移須另建。報告的 `candidate-forms.json` 保留整組輪廓、角色待判／衝突與未覆蓋 XY；來源全歸帳及幾何 QA 都不能替代造型完整性。`decision-draft.json` 預設全未選；僅把已明確判讀的列設 `selected:true`、補用途／理由及材料必要值，再交 `edit-decisions --patch-json`。未解造型不以粗來源 reference 清帳；完整操作與不直接成材的候選界線見正式契約。

互斥來源須先比較並取得／沿用本案選擇，再從正式decision-draft批次轉入材料。未採方案按精確候選列記reference及理由，不用共享圖層或原線覆寫連帶排除柱／其他家族；選定後重取當版草案，避免保留已移除方案的候選ID。[先選來源方案的操作順序](workflow-data-contract-v1.md#先選來源方案再批次材料)區分候選保留與recognition系統退役。

已知資料整理與提案呈現可用同包 `scripts/review_proposals.py choices/present`，見[可執行範本](workflow-data-contract-v1.md#已知資料整理與提案圖的可執行範本)。不自動確認輪廓／選用或改job，正式轉入沿edit/revise。

## 板底診斷與基底

準備基底前用 `source-report JOB --underside --output NEW` 集中核板底typed region、底高／範圍與partial boundary支持；需要2D時明列計算，語意pending保留。複製輸出的 `underside-draft.json` 後只選已確認列、補來源依據；先用 `change-impact JOB --patch-json CHOICES` 看欄位及基底失效原因，再 `edit-decisions`，或以 `revise JOB --to NEWJOB --draft-only --patch-json CHOICES` 建未核定草稿。資料齊全後才prepare-base／完整review；[草案欄位及限制](workflow-data-contract-v1.md#板底與部分板界來源的前置診斷)不得省略。

prepare-base若因組裝後板底缺口阻擋，直接複製結果的`underside_draft`補明確選用／來源理由後交`edit-decisions --patch-json`，不用再跑diagnostic-base取得同一草案；修改後必要prepare／full仍保留。診斷及草案版本界線見共用正式資料契約。

`source-report --from-report`、板底草案與 `review_proposals.py` 使用同一份工作輸入綁定，包含當時存在的 `model.plan.json` 與 `source-composites.json`。任一綁定檔新增、移除或內容變動時須重新取得報告及草案。

未封閉樓梯候選可在 `slabs.stair_opening_bindings` 用 `approved_threshold_projection` 明列人工核定的完整孔界、原生牆面／門檻實體、投影核定依據及作用板。欄位及幾何門檻見 [RC 樓板契約](rc-slabs.md#樓梯整間孔的作用板綁定)。

已完成本案條件後，可用正式 `prepare-base` 組裝可信基底；來源補充輪廓以標準資料輸入，仍由相同 review／approve／build 驗證。`diagnose` 整理缺項與輸入漂移，`evidence-proposals` 提出可量測的來源候選，均不核定或寫模型。結構化修訂、來源符號反查、人工介入／重跑／檢查計時見 [初建與同步共用工作資料](job-workflow.md)。

決策轉入先用上述正式契約核對候選與樓板引用。`roof_component_ids` 需要實際水平上方板域 region，不能以 system、整板 shell 或標籤替代；板底與來源必須相符。補充輪廓仍需本案確認實體／參考角色。開口高度只對已採用實體檢查；已採用家族可含 reference 來源，不能按圖層略過。未採用且來源明確參考者保留 audit，用途未決者先解來源角色。已知資料阻擋會先於建築組裝／重放／SDK 回報；必要的板域生成與空間覆蓋檢查仍須執行。

## 阻擋記錄與預覽版本

判讀優先使用 `source-report <job> --output <新資料夾>` 取得來源、候選與餘段；必要時加
`--diagnostic-base` 從目前決策計算診斷材料與樓板，輸出明確不是可信基底。可用
`--source-id`／`--candidate-id`／`--layer` 縮小讀取範圍；資料欄位與命令見上述共用工作文件。
未核定草稿以 `edit-decisions --patch-json` 套用來源／版本綁定的結構化修改，避免猜測內部
API 或臨時重寫組裝器。所有提案仍需來源判讀；短線、未閉合或未建模不自動等於參考。
盤點阻擋直接讀 `source-report` 的 `issues.json`／`issue_records` 或 `diagnose`；它們已統一
為具 `code` 的物件。舊 `review.json.blockers` 可能混合字串與物件，不另寫摘要腳本猜型別。
只為盤點欄位、候選及阻擋時使用上述正式報告，不重寫唯讀資料轉接器；界面仍缺資料就回報缺項。
正式命令可加 `--summary`，完整 review／QA 仍保存在工作檔，不在工具往返重印整份 JSON。
完整審查通過後只新增或修改額外預覽檔，用 `review-presentation <job> --summary` 更新綁定；
來源、模型、決策、規則或版本改變會拒絕此路徑。取得新 review SHA 的真人核定後才 build。

## 快速決策命令

- `triage JOB [--from-report DIR] [--include-underside] [--output DIR]` 產生 `triage.json` 與一輪問題摘要 `triage.md`。預設位置為 `JOB/triage`，`--summary` 只印摘要，`--markdown` 印提問版。完整 JSON 保留群組成員、來源、量測與板底證據；舊組裝問題標示觀察狀態。
- `schema [all|SECTION] [--job JOB] [--json]` 列出可編修補丁、必填欄位、枚舉及對應驗證器。以 `--job` 帶入來源及決策 SHA，再填目前精確 ID、作用板及幾何欄位。材料採用寫入 `object_overrides`。逐件開口高度寫入採用開口的 `base_z_mm` 和 `height_mm`。部分板界寫入 `source_dispositions`，並保留作用板的來源支持證據。
- `batch-decide JOB --triage FILE --cluster CL-CAND-ID --action mark-reference --dry-run` 展開精確逐件補丁。可重複 `--cluster`，或使用 `--from-report DIR` 與圖層、家族、放置路徑（含子路徑）、厚寬區間或 `--candidate-ids-file`（JSON ID 陣列）。同圖層混合家族須縮小範圍或明示精確 ID。`exclude-scheme` 將已確認未採用方案的候選保留 reference。`select-material` 使用 `--material`、`--base-z-mm`、`--height-mm` 與必要的 `--primary-source-layer`。`set-opening-height` 接收同一 Z 基準的 `--sill-mm` 與 `--head-mm`。
- `underside-project JOB --triage FILE --cluster CL-UNDER-ID --target-slab-system SYSTEM --dry-run` 使用原始精確缺口。`--underside-draft` 可使用正式報告或 prepare-base 的當版草案，預設查找當版草案或以目前來源計算。`--group-ids` 選精確缺口，`--all-resolvable` 會列出板底不唯一的略過項目。`--roof-component-ids` 只接受真正水平上方板域 ID。使用 `--boundary-reference-only CL-PARTIAL-ID` 或精確來源 ID 保留部分板界支持。
- 兩個編修命令都支援 `--output-patch FILE`、`--dry-run` 及 `--apply --reason … --source-basis …`。工作輸入綁定涵蓋存在的模型、補充輪廓及準備基底。產生或套用時遇版本漂移須重新盤點。正式套用保存 before／after 與理由，既有核定工作走 `revise`。
