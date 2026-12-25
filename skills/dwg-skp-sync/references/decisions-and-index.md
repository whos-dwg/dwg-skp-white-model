# 統一決策與依賴增量辨識

所有構件共用 `sync_decisions.resolve_job_context`。`decisions.json` 是本案意圖；已核定 review／approval 及 SKP 根 `decision_context` 固定其版本。牆柱、帷幕、開口與樓板的 provenance、來源修訂與成功交易紀錄是實際套用狀態。幾何仍使用原本各自的牆系、開口、板底收高與整片樓板引擎。

凍結工作檔的讀取與核定有效性由兩技能共用的 `job_context.load_job_context` 處理；它提供記憶體相容視圖，不改舊檔。同步的 `resolve_job_context` 再加入當前 native applied binding，只有一致且已核定的決策才可供差異規劃。初建不據工作檔自行聲稱已套用。

同步必須讀本案 `rules.json` 及存在時的 `rules.base.json`、`source-profile.json`、`rules-binding.json`／`job.json` pin。共用 `source_profiles.load_job_rules(job)` 與 `job_profile_binding(job)` 驗證；不讀目前 registry 代替凍結版本。舊案缺少 rules、核定或模型綁定時列缺項，不從目前通用預設補猜。無決策檔的歷史模型只能沿用可追溯的 native recipe 與原 job rules。

草稿編輯、已套用意圖與本案決策衝突會寫出 `status: review_required` 的差異計畫，包含 applied／requested 雜湊與具體欄位；該計畫不可套用。核定依然屬原本 review／approve 流程，不能為了完成同步偽造確認。舊模型只有在目前根 payload digest 與 job 的完整 `model.plan.json` 一致時才能恢復舊決策綁定。規劃後的決策、規則、核定或 runtime 變動會在派送 native write 前阻擋。

整模成功驗證後，以原子置換發布 job 的 `sync-component-index.json`。索引記錄精確來源實例、上次成功來源狀態、構件及依賴、完整實際 native 讀取證據、決策／規則／runtime 身分及 checksum。初次建模保存來源簽章及構件 seed；第一次整模比較仍完成 native 驗證後才建立可重用索引。單改草稿或規劃失敗不能更新索引。索引寫入失敗時回報 `component_index.status: not_published`，不能重試已提交的模型交易。

每次整模規劃及套用均完整讀取實際 SKP 幾何與參考內容；快取屬性不能代替幾何證據。手動修改、Undo／Redo、模型 GUID／path／根狀態變動，及來源／決策／規則／runtime 差異會使索引失效或重建。損壞、缺少或不相符的索引採完整 planner，保留漂移檢查。來源內容的新增、修改、刪除以完整實例 ID 與幾何／語意內容決定，重畫換 handle 不用最近位置承接舊洞口。

門窗來源依賴宿主牆家族，側牆、窗台與過梁一起處理；頂板依賴取舊、新範圍並連動牆柱及全高帷幕。樓板的外框、孔洞、降板、標高註記為同一整片系統的依賴，不拆殼、不移孔。新增不明圖層與父子層衝突沿用 profile 的本案待確認檢查。沒有唯一角色／尺寸證據時停止，不能以索引補猜。

`incremental_recognition` 分開回報來源差異與舊／新影響範圍、重用／重算家族及樓板數、`recognition_seconds`、`recomputation_seconds`、`native_full_read_seconds`。native `read_stats.native_full_read_seconds` 是完整實際讀取的成本。成功寫入為索引取得額外完整回讀，其成本也存在收據中；不要將辨識或重算改善宣稱為整個端到端同步的加速倍數。局部模式保留原本 stateless bounds／局部網格加速。

索引與決策綁定要求橋接器 `decision_context_version: 1.0`、`component_index_version: 1.0`。維護更新不自動重啟 SketchUp；日常同步缺能力時回報具體版本缺項。

已採用的 `opening_height_bindings` 保存於 native provenance，註記來源是構件依賴的一部分。`follow_source` 按原先已核定的語法、目標及基準重新解讀當前值，連動淨空、窗台及過梁；`confirmed_override` 的原來源值變動則需局部確認。缺 token、刪除、單位改義、作用範圍不唯一或超出實際宿主／板底時停止。新語意不由附近文字自動承接；純標註選取仍不會自行切到整模。

這類型別化高度綁定的開口目標來源若刪除、移位或改變內容，須局部重新綁定，在產生可套用計畫前停止；不能只填回材料卻保留失去目標的高度證據。沒有新型別化綁定的歷史開口仍沿原有來源輪廓同步契約處理。

初建產生的局部拓撲 witness 由同一核心再次核對原線及候選輪廓。條件不成立時提出局部確認，不能用持久補丁填住新的洞口。索引只有在驗證成功後更新；未變來源仍維持原有 no-op 與實際模型漂移檢查。

矩形牆端採用的 `source_endpoint_evidence` 同樣納入完整來源依賴。原生端線或支持牆線的內容改變時停止並要求局部確認；未變時保留已採用輪廓，不反退成原短牆。這些來源簽章不能代替當前 SKP 幾何讀取。

稀疏更新會保留未變側牆的舊證據，已變分件則帶有新來源修訂。共同開口按已套用的來源修訂選取證據；同一修訂若互相矛盾仍阻擋。較新的修訂時間不能取代幾何驗證，採用範圍須與實際家族的垂直淨空一致。

必要輸入缺失會在 native 操作前回報。初建的阻擋診斷重用不套用於同步 native plan／apply；觀測或收據失敗不能引發第二次交易。高度、拓撲與人工／檢查／重跑觀測的欄位見共用 `job-workflow.md`。
