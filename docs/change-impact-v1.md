# 變更影響與重用契約 v1

`dwg-change-impact-v1` 由產品 `change_impact.py` 實作，適用 `review`、`revise`、`revise-source`、`review-presentation`。`change-impact-matrix` 輸出可執行矩陣；`change-impact JOB --summary` 唯讀查資格。通用計算 cache 命中不代表影響判定或核定。

## 影響矩陣

| 變更 | 辨識 | 材料域／洞界 | 高度、宿主、過梁 | 呈現／核定 | native |
| --- | --- | --- | --- | --- | --- |
| `notes`、已認證樓梯綁定說明 | 重用 | 重用 | 重用 | 更新追溯、重繪、取得新核定 | 重用既有 probe 結果；未觀測目前 CAD/SKP |
| 額外視覺檔、正式圖標題／說明 | 重用 | 重用 | 重用 | 重綁，必要時只重繪座標；新核定 | 同上 |
| 單筆門窗高度 | 認證辨識重用 | 相依閉包局部重放 | 開口、宿主、過梁及當地板底局部重驗 | 新版本／新核定 | 僅變動構件預檢；live 另需新觀測 |
| 牆端／接點及來源幾何 | 舊新來源閉包局部辨識 | 重建受影響域、刪除消失成果 | 開口、宿主、過梁及必要鄰件局部重驗 | 新版本／新核定 | 同上 |
| 板高／板域／孔界／來源／作用板 | 相關辨識失效 | 板、孔洞及牆柱帷幕失效 | 高度投影失效 | 重建 | 同上 |
| 來源／單位 | 重新抽取；幾何修改可核對舊新版本 | 可證明的來源閉包局部重建；單位等變更回退 | 依資格重驗／重建 | 新版本／新核定 | CAD/SKP live 仍需新觀測 |
| 規則／精度／產生器與相依 | 相依成果失效 | 失效 | 失效 | 重建 | 新 kernel 預檢；live 新觀測 |
| CAD/SKP 實際改動、刪除或漂移 | 新觀測 | 依實況比較 | 依實況比較 | 變更時新核定 | 必須重新觀測，舊 snapshot/cache 不具權威 |
| 未知欄位或未證明的物理變更 | 保守核對／重算 | 失效 | 失效 | 重建 | 預檢及適用新觀測 |

ADJ-003-02／03／04 已實作普通來源 draft 與正式 generated prepared-building-base 的認證門窗高度、牆端／接點及局部來源修訂路徑。板的局部物理路徑仍待後續。`implemented_local_paths` 列出 `opening_height`、`source_junction`；相容欄位 `local_physical_paths_implemented=false` 表示尚未完成全部物理局部情境。

## 資格與欄位界線

必須有現版完整 review 的本機 HMAC 認證收據，且實際輸入／產物完整。逐項核對來源與參照檔實況、規則快照、分類、決策物理投影、精度、程式／Shapely／GEOS、sync 產生器及 native kernel 檔身分。新增或刪除物理輸入也失效。外來 JSON 的 `validated`、`approved`、`trusted`、自算 checksum 不能授權重用。

決策投影只排除根 `notes` 的 string，以及固定規範下、已有來源／作用板綁定且非空的 `slabs.stair_opening_bindings[ID].reason` 與其精確生成鏡像 `evidence.slab_owner_binding_reason`。鏡像修改必須與綁定說明一致；所有其他 reason、evidence、來源、孔界、目標板、未知欄位及非法值仍保留於物理身分。沿用現有 `cut_identity`，未重做樓梯幾何判定。

新 `revise` 仍保留既有固定白模規範採用要求；舊案若需採用規範，回退完整 review。純文字路徑不繞過這項物理契約。選取開口版本的追加／刪除保護維持，說明投影與物理修改分開核對。

圖文只接受既有可視附件。新／變動結構化 JSON 證據必須完整 review，已綁定的結構化證據不能藉移出圖文清單刪除。正式 `review.md/svg` 不接受任意替換；以 `--render-review` 從已認證幾何重繪，或以 `--display-json` 輸入嚴格 `dwg-review-display-v1` 的 `title`、`caption` 字串。尺寸、來源、洞界等欄位不得塞進 display 契約。

## 正式入口

以下使用產品 src 的同一正式 parser；本批未發布 repo 打包 runtime 或正式安裝。

```powershell
python -m dwg_semantic.pipeline change-impact-matrix
python -m dwg_semantic.pipeline change-impact JOB --summary
python -m dwg_semantic.pipeline revise JOB --to NEW_JOB --decisions-patch notes.json --summary
python -m dwg_semantic.pipeline edit-decisions JOB --patch-json notes.json --summary
python -m dwg_semantic.pipeline review JOB --summary
python -m dwg_semantic.pipeline review-presentation JOB --summary
python -m dwg_semantic.pipeline review-presentation JOB --display-json display.json --summary
python -m dwg_semantic.pipeline review-presentation JOB --render-review --summary
python -m dwg_semantic.pipeline review JOB --force-full --summary
python -m dwg_semantic.pipeline change-impact JOB --native-state-changed --summary
```

`notes.json` 沿用 Stage3 的 `dwg-job-decision-patch-v1`：必須綁來源、原決策檔 hash、reason 與 typed edits。舊核定不能轉移；已核定版只能 `revise`。`display.json` 例：

```json
{"schema":"dwg-review-display-v1","title":"本輪預覽","caption":"本輪說明"}
```

`--force-full` 關閉計算 cache 重用、blocked-diagnostic 重用與已認證計算免重放，供全算對照；來源與核定保護仍適用。它不表示已實際觀測 CAD/SKP。

## 原因、計數及追溯

正式 review/revise/presentation 的 summary 附 `change_impact`，列變更類別、理由、重用、失效、重算、未執行與實際呼叫次數，完整資料於 job 的 `change-impact.json`。`performance/*.json` 的 stage entry 與次數來自實際函式呼叫。revise 的 stage 與 `component_calculations` 都合併進入 review 前已執行的 prepare-base 工作，與外層 revise 的實測紀錄一致。材料 stage 包含巢狀呼叫，不能加總當成構件數或耗時。圖文檔讀取、native kernel 檔 hash 及座標重繪不計為材料重算。

`recognition`、`material_geometry_stage_calls`、`geometry_replay`、`sdk_preflight` 與實際 `sdk_component_probe` 分列；呈現為 `presentation_render`／`presentation_coordinate_draw`。`native_preflight_evidence` 明示繼承的 probe 狀態；沒有 native 狀態觀測時一律為 0 並要求 live 操作重新觀測。被重用的 blocked 診斷另回報當輪 0 次與原始紀錄，不冒用第一次計數。

純文字更新新決策 digest、decision context、預覽與 review 身分；幾何計算審計內的原輸入 digest 保留為歷史，不改標成重新計算。`change-impact.json.calculation_provenance` 記原認證 review 與新追溯界線。完整幾何、來源與阻擋結果仍綁實際檔案，操作開始／結束檢查漂移。所有路徑都不授予新核定。

## ADJ-003-02：單筆門窗高度

完整來源計算保存 `dwg-opening-height-replay-v1`：切洞前材料及原引擎實際建立的開口 ID、來源 ID／handle、宿主與 XY 鄰接。關係建立不依圖層名稱猜測，也不以舊高度裁掉未來可能受影響的宿主。認證 review 的物理決策快照與實際 model.plan 同受完整 review／HMAC 綁定；外來 recipe 或 validated 標記無法授權局部重算。

局部資格只允許一個確定開口的有效 `object_overrides[ID].height_mm/base_z_mm`、確實只作用於單一開口的全域 opening_height，或 typed 註記 binding 的單一 target `reference_z_mm`。所有其他物理欄位與未知欄位（包括空 object）、規則、來源、精度、產生器及 kernel 必須保持一致。不同開口共同承受同一高度輸入、缺少認證 recipe、移除尺寸輸入等無法證明的範圍回退完整 review。

閉包由開口到宿主／實際鄰件、共用物理來源材料、再到共用宿主的其他開口反覆展開。因此改一個窗高可以重算同牆的相鄰門與多個／跨來源宿主及過梁。閉包使用原 `prepare_model` 的開口切割／既有縫隙過梁引擎；來源辨識與無關材料 partition／構件生成不重跑，原來源 Tag 分配仍使用完整來源身分。之後沿用原材料條件化、`resolve_building_revisions`／板底收高及構件 native 預檢；未改變的整板／遠端材料保留。

全域 overlap、join、完整開口淨空、來源歸帳、固定規範與整板殼驗證仍執行並列原因。整板驗證會由原 recipe 重建 Z 截面作比較，屬明示的讀回驗證，不宣稱跳過這項幾何驗證或整流程加速。這些檢查不發布或替換未受影響材料幾何。

`change_impact.mode="local_opening_height"` 及 `opening_height` 列出目標、閉包開口／宿主／過梁、失效、重算、重用及實際 native 預檢構件。完整 `component_calculations` 從材料生成、開口／宿主計算、材料條件化與高度收合的實際函式進入記錄；summary 附各 stage 構件次數。普通 draft 的 `geometry_replay=1` 表示一次局部開口重放；generated prepared-base 的 `geometry_replay=2` 包含局部候選重放及獨立來源重算，均非全模重放。native 預檢只收真正變動的最終構件，完全相同且 kernel 相同的既有檢查可沿用。

目前局部路徑適用普通來源 draft，以及下節有認證來源與可重建 recipe 的 generated prepared-base。任意 prepared-plan／歷史父版 snapshot、selection-opening 追加契約保留原完整重建／驗證閘。`building_slab_cuts.enabled:false` 可沿用開口及來源接點局部路徑；啟用 cuts 的板件變更見 ADJ-003-05，門窗高度及牆端來源變更見 ADJ-003-06。板底計算若需原整模失敗語意，明示 full fallback。Stage4 全矩陣與整批獨立驗收尚未完成。

局部結果與新決策／來源 context 經既有 R1 發布版本核對後才綁 review；阻擋結果不簽認證、舊核定不轉移。純圖文路徑仍為 0 辨識／材料／重放／SDK，從局部結果再做純圖文亦重設當輪旗標。

## ADJ-003-03：generated prepared-base 的獨立局部計算

必須由真實 `prepare-base → review` 建立完整認證；模型的 `prepared_base_binding` 須綁實際基底檔案與零阻擋驗證，基底有現版 `assembly_recipe` 及切洞前 recipe。正式 revise 若資格成立，複製認證基底並直接局部重算，省去原來 revise 先全量 prepare-base 的路徑；合法 draft 的 edit-decisions → review 亦適用。單靠 prepared／validated 字樣、saved-plan 或自製 hash 不能啟用。

`prepared_opening_height.py` 使用兩次原引擎計算：候選以認證切洞前材料重建開口閉包；獨立驗證從實際來源及認證分類重新產生該閉包的材料與開口，不讀候選最後輪廓。兩者各自合併未變的認證域，經共同 `finalize_building_base` 重建來源歸帳、決策 context、衍生高度及 canonical recipe，完整基底與決策必須相同。接著各自計算受影響板底高度；原 prepared 驗證器用綁定完整輸入的記憶體計算 context 比較幾何及審計，仍執行全域來源、淨空、overlap／join、固定規範與整板驗證。外來 JSON 無法提供此 context。

新基底、模型及決策逐檔以 R1 的預期序列化版本發布，檔案或來源漂移時不簽新 review。新基底通過後更新本機獨立計算認證，其 proof 綁新基底與完整來源／決策／runtime；移除此認證仍可用原完整來源重建驗證 recipe。parent 檔案及原核定不改，新版本須另核定。

`opening_height.prepared_base` 明列是否實際獨立重算、重建構件與新基底版本；`independent_local_building_recipe_replay=1`、`independent_local_height_validation=1` 分列。相同圖層的遠端材料不生成、不條件化、不收高，未變板沿用；整板 recipe 讀回驗證仍保留。SDK 預檢只收實際變動的最終構件，開發測試的 native 邊界替身不代表真 SDK／SKP 驗證。

ADJ-003-05 已補上停用 cuts 的放行，以及板件變更造成的牆柱、帷幕／附屬件 RC 切除殘餘與審計。ADJ-003-06 補上啟用 cuts 的單筆門窗高度及已支援牆端來源局部修訂；selection-opening 與缺來源重建證據的歷史 native／parent snapshot 維持原防護。

## ADJ-003-04：牆端／接點與目前來源修訂

```powershell
python -m dwg_semantic.pipeline revise-source OLD_JOB --to NEW_JOB --source CURRENT_CAD --backend auto --summary
python -m dwg_semantic.pipeline revise-source OLD_JOB --to FULL_JOB --source CURRENT_CAD --backend auto --force-full --summary
```

入口經原 `extract_document` 重新取得當前完整來源，確認實檔及參照 hash 與抽取相符。backend 沿用 `auto/autocad/json` 的原抽取契約；normalized JSON 是明確提供的來源資料，沒有 CAD／SKP live 觀測權威。舊 job 的 review、正規化來源、物理產物、規則、runtime／精度／kernel 仍須完整認證。只有此來源修訂入口能把舊來源當成歷史計算依據；一般 notes／預覽的來源 freshness 閘未放寬。

`source_revision.py` 以來源檔路徑、完整實例路徑與原 handle 作唯一對照，保留 CAD 的原 handle／實例／圖層字串，重綁新版本 entity ID 及可證明的候選 ID。候選 hash 只用認證幾何重算身分，不辨識遠端材料；無法證明、重複或歧義身分具名失效。來源檔 SHA 改變本身不再強迫重算全部材料。

閉包從舊、新實際範圍開始，以原宿主搜尋距離納入完整來源與共用候選，再加入開口、宿主、接點、柱與必要鄰件。新位置才接觸的材料會加入，消失的舊候選／片段會移除；不裁切來源曲線，也不靠同圖層推定相依。局部呼叫原 recognizer、來源材料組裝、開口／過梁與板底引擎。coupled network 另沿用原完整 domain 的來源分區及必要唯讀 context，未變的屋頂來源可作 context，沒有重建屋頂板。

prepared 路徑從當前來源獨立組裝受影響域兩次，合併認證未變域後，核對新基底／決策並使用原 prepared 驗證器。不存在先全量 prepare-base 再截取局部的步驟。未變整板 faces／cells 不重建；來源 ID 重綁時只更新其來源中繼資料及對應構造 hash，仍由原整板驗證器核對幾何。來源集合改變使 Tag 配置更名時，未變材料重綁 Tag，幾何沿用。

新版本更新來源、分類／預覽、規則綁定的來源版本、決策、模型、基底／recipe、decision context 及新 review；原規則內容不換版。沿用 R1 預期發布內容核對，parent 不改、舊核定不轉移，外寫或目前實檔漂移不簽新認證。新基底能由完整來源重建，後續完整 review 亦須一致。

`change_impact.mode="local_source_junction"`，完整報告含 `source_revision`：added／deleted／modified、穩定實例、舊新 bounds／ID、舊新候選／構件、相依／唯讀 context、重用／失效／刪除、實際重算與 native 入參。`recognition_source_entries`／`recognition_candidate_entries` 及 `component_calculations` 記真實函式進入；`independent_local_source_recipe` 與完整 replay 分列，入口前置抽取、辨識及 prepare-base 工作均計入。

全域來源索引、精度線網正規化驗證、認證辨識 QA、overlap／join、開口淨空、來源歸帳、固定規範與整板 recipe 驗證仍執行。精度驗證會對完整相關線網作 noding／位移核對，沒有 polygonize 產生遠端候選或材料；該成本明列為 `global_source_precision_validation`。呈現只讀已產生的候選座標，不隱藏材料重建。此處不宣稱端到端加速。

具名限制：來源單位／scale／路徑、角色／平面／transform 或資料庫／profile context 改變、來源身分無法對照、缺認證 recipe、沒有閉包外可重用域、當地辨識或板底失敗語意不能獨立證明時，回退完整 review。selection／歷史 native snapshot、明確 source-composites 及非 generated prepared-base 保留原防護。停用 cuts 與可證明綁定的來源板框／孔框由下節處理；啟用 cuts 的來源接點路徑見 ADJ-003-06。實際 live 同步仍須新的 CAD／SKP 觀測、漂移與刪除檢查。

## ADJ-003-08：目前候選相依、切洞身分與完整性

局部來源辨識除舊新幾何／共同來源閉包外，亦沿正式候選參照展開：宿主、wall／door、切洞前牆、來源候選與相關 void／column 等 typed 邊。只有有來源的候選定義及明確參照參與；任意說明、QA 歷史與全域來源清單不作相依邊。受影響候選及其審計一併失效／取代，無關記錄保留。只為辨識所需的未變板來源列為唯讀 context，不因此生成板件。

合併以候選 ID 或審計的自然鍵（如 `wall_id`／`void_id`）更新當版記錄，並對 context 重新產生的相同記錄去重。分類、recognition、source dispositions、各項 counts 與 QA 均從完整合併結果更新。`invalidated_recognition_candidate_ids`、`candidate_context_source_ids` 與實際來源／候選工作次數可供核對。

切洞仍使用原 boolean／candidate 引擎。modifier 按正式 ID 排序，結果 polygon 與序列化 rings 正規化；每片 ID 為原牆 ID 加 `/door-cut/` 與原 `stable_id` 的幾何 hash 後綴。同輪廓在列順序或 ring 起點／方向改變時身分不變；其他片段新增不改未變片段 ID。來源換版仍經原對照重綁，不能沿用舊核定。

辨識 QA 必須拒絕指向不存在牆／開口的 cut audit、無效的切洞前牆參照、重複或不符實際輪廓的片段 ID；每個目前實際受洞口影響的牆須有一筆有效 audit，包含平面材料完全被洞口移除的情形。原 overlap 檢查保留。這些全域完整性與相交檢查列入 `global_recognition_validation`，沒有全模重辨識或建構遠端材料。

runtime 變更後必須建立目前版本的新完整基準 review。C01 的 token／review 不能當 C02 的權威。HMAC、runtime／kernel、R1 預期發布內容、來源／刪除／漂移保護及 prepared 獨立來源驗證均維持。TEST-01-C01 的 FAIL 已封存；C02 開發回歸不替代新 TEST02。

## ADJ-003-09：當前 primary plan domain 與完整來源處置

來源修訂重新從完整目前來源取得 primary-domain 依據。`classifier.primary_plan_domains` 與完整分類共用原 curtain／oversized-opening／architectural-wall fallback 規則及 domain records，沒有完整材料辨識。局部與 force-full 都使用刷新的 `audits.plan_domains`；域未解析時仍沿原契約視全部來源為 active。

以原 `active_plan_ids` 分別檢查舊、新域及來源，將 active／outside 身分改變的來源加入辨識失效閉包。來源自身移動、域擴張與收縮均要重新判定，不能沿用舊 active 集合。`primary_plan_domain_change` 列出舊新 domain、became-active／became-outside 來源；`recognition_scope_source_ids` 包含必要辨識變動，與材料／板建構範圍保持區別。未變板不因辨識域狀態改變而重建。

合併後的全域 QA 與 `source_accounting` 使用同一個目前 active 集合，逐筆保留全部 placed leaves、原層／完整 instance／handle 與來源處置；active＋outside 必須等於 placed 數量。辨識外域不等於最終建模排除：有明確 source-bound 方案的材料、板孔及標高證據仍依其既定方案歸帳，不能為計數相等刪除來源或改孔 owner。

全域域依據檢查列為 `global_primary_plan_domain`，舊新與合併後 membership 檢查列為 `global_primary_plan_membership`；原全域索引、精度及 QA 成本保留。它們不生成遠端候選／材料，不構成端到端加速聲稱。HMAC／runtime／kernel、R1、漂移／刪除與 prepared 獨立來源／完整 recipe 驗證均維持。TEST01／02 FAIL 封存，C03 開發通過仍待新 TEST03。

## ADJ-003-10：最終 prepared 產物的當前基底驗證依據

來源／開口／板件的局部 prepared 路徑，仍先獨立重建受影響域、合併認證未變域，再以原 validator 驗目前基底及最終實體。共用 `validate_prepared` 在使用該實際 checked base 完成驗證後，將其 `assembly_recipe`、`prepared_base_validation` 與完整 checked `building_replay_base` 綁入最終模型；不能從 `deepcopy(previous)` 留下父版來源或 recipe marker。沒有重算全基底或只改 digest 字串。

`base_model_digest` 仍須符合此次驗過的基底；`prepared_base_binding` 的 file hash 指向自身發布的 prepared-base 實檔，其 validated digest／validation 指向同一 checked base。local／full 若實檔 layout 或合理操作內容不同，逐一驗自身引用及作用 scope，不能要求所有 operation-specific hash 逐 byte 相等。當前配方、來源及驗證依據必須正確，所有實際幾何／候選／QA／處置／counts 及完整 recipe replay 仍須等價。

此更新只在實際 prepared 驗證使用 checked base 時發生。純 notes／preview 沿認證圖文重綁路徑，保留其合資格的歷史計算依據與零物理重算語意；歷史 native checks 仍按原資格繼承，不改標本輪新 probe。HMAC／runtime／kernel、R1／漂移／刪除與父版保護不變。TEST01～03 FAIL 封存；C04 待 TEST04，沿用未供本輪開發建模的 C03 原 raw pair 與隔離 private spec。

## ADJ-003-11：共用當前來源證據的所有權

在相同 `validate_prepared` 完成位置，基底擁有的 `assembly_recipe`、`prepared_base_validation`、`automatic_recognition_transfer` 與完整 checked `building_replay_base` 綁到這次真正驗過的基底；空 transfer 陣列亦須取代父版值。transfer 保留原「實際採用材料／開口／consumed sources」語意，包含切除前已採用的材料，不從全部 classification ID 或剩餘最終 groups 猜集合。`counts.source_entities` 是當前輸入計數，亦取 checked base；其餘 solids／references／blockers 等計數仍由最終模型產生。

其餘欄位有限核對如下：`source_manifest`、document／classification digest 使用目前來源 context，原 validator 已檢查；final decisions digest、`decision_context`／`initial_component_index` 經原 final binding 產生。groups／faces／cells／洞／高度、source accounting、cut／roof／slab／固定規範與幾何 audits 屬最終模型，不以基底覆寫；native 檢查及重用 trace 按原同 kernel／相同 probe geometry 資格保留歷史。基底實檔 binding 仍由 caller 對自身發布內容與 checked digest 綁定。

必要全刪除案例的 scoped 空材料／開口 delta 使用原格式的空 opening recipe，供既有合併移除失效記錄；未變材料仍沿認證域重用。刪除造成舊精度 bucket 只剩遠端來源時，保留其目前 global precision audit，僅做既有 noding／位移檢查，不生成遠端候選。全域成本仍分列，沒有全 prepare-base／全辨識後 filter。

TEST01～04 FAIL 封存。C05 的 `public/fixed-scheme` 是 ADJ-003-11 明確授權的固定真來源輸入，去除 prepared／derived 結果及所有認證；新 TEST05 須在新 path 真抽取並建立 fresh review，再獨立重播 local/full。沿用 TEST04 已成立的陌生判讀／Q1／preview／native 基準證據，不把此固定回歸稱為新陌生判讀，也不取代 Stage7 兩案。

## ADJ-003-05：板件、孔洞及 RC 切除相依

`review`、`revise`、`change-impact --summary` 與 `revise-source` 支援 `slab_change`，結果 mode 為 `local_slab_change`。決策可修改既有 system 的板高、厚度、zone 明確下界／落差、extent、孔界／作用板／來源、riser 與既有 typed 註記綁定；未知欄位或混入其他物理／說明變更仍具名全算。來源、規則、精度、runtime、kernel、父版完整產物與 HMAC 身分要求不變。

完整計算保存原材料條件化後、RC 收高與切除前的 `building_replay_base`，以及原板引擎的 `dwg-slab-replay-v1` 配方。局部計算對有相依關係的 owner／作用板反覆展開，僅將選定 system 送入原 prism、drop／riser 與整板殼引擎，合併認證的其餘 system。選定整板殼仍由原引擎完整建構。材料閉包使用舊、新實際展開 cells，在共同 Z 事件間求材料差異後投影；整板 XY 外框不作為整片實心板。新暴露域與新位置均參與搜尋，再沿原來源、宿主、開口與過梁閉包展開。原暫時屋頂最高包絡若改變，所有依賴該包絡且未明定高度的材料會誠實列入，不承諾每次皆有遠端重用域。

受影響材料從原來源及分類重建，使用原開口、板底收高和 RC boolean 引擎。啟用 cuts 時僅接受明確選定且有來源的牆、柱、帷幕、附屬件與過梁；板和 reference 仍不可作切除目標。原材料、實際 cutter、Z 切片、全移除／殘餘構件、來源歸帳及高度規則一起更新。完全遭切除的材料仍從認證的切除前 recipe 找回，不能從上一版殘片猜回。固定規範先用原引擎驗證實際殘餘等於原材料減去目前 RC，成立後才以原材料驗名義高度及明確附屬件尺寸；實際殘餘另受切除審計驗證。停用 cuts 不再因設定非 null 而回退。

generated prepared 會獨立再建構受影響板 system 與來源材料域；候選與獨立計算須逐項相同，再交原 prepared 驗證器及綁完整輸入的記憶體 context。新版完整基底仍可移除本機認證後，用原 `verify_assembly_recipe` 從完整來源重新建出。正常局部路徑不先全量 prepare-base。若局部板底或構造失敗需要原整模失敗語意，明列 full fallback 並重建完整基底，不能使用已失效的舊 prepared 配方。負厚度與不存在的作用板在原 typed 前置檢查即拒絕。

`revise-source` 沿用當前完整抽取與歷史認證。單一來源閉合輪廓必須與歷史明定 extent／zone／孔界完全相同，並有同一來源檔、完整 instance、原 handle 的唯一目前對應，才自動把該明定輪廓更新為目前抽取的輪廓。來源 ID 換版會更新已知收高／切除衍生 ID，原 CAD handle、instance 與圖層不變。只局部辨識改動的來源，並更新基底中的原線 reference；其餘材料辨識和幾何沿用。多來源拼界、綁定無法證明、刪除輪廓或板框與建築材料共用來源的混合變更具名全算。system 增刪、selection 與歷史 native snapshot 的原防護保留。

來源綁定樓梯孔更換作用板時，只能移除與認證舊來源計算完全一致、且未被使用者另改的舊自動鏡像孔；再由原 standard binder 從目前來源候選生成新作用板孔。直接更改生成孔而與來源候選矛盾，仍阻擋。純樓梯說明、notes 與 preview 沿原零物理計算路徑。

完整報告列 system、實際 region、來源閉包、失效／重算／重用／刪除構件與 native 入參。`slab_system_construction_entries`、`slab_shell_construction_entries`、`rc_material_cut_entries`、`rc_global_validation_entries` 和 `slab_dependency_metadata_rebindings` 分列實際工作；prepared 的 `independent_local_slab_replay`／`independent_local_slab_building_replay` 與完整 replay 分開。未變幾何只更新 cutter／屋頂來源與 Tag／追溯時另列，不建構遠端材料或殼。

native 預檢比較實際消耗的 faces／擠出輪廓、高度及條件化輪廓輸入；同認證 kernel 下，幾何未變的既有檢查可沿用，歷史檢查不改標成新 probe。`native_geometry_inheritance` 明列資格及純中繼資料變更。開發測試的 native／抽取替身不構成真 SDK、DWG、SKP 或 live 成功。

全域 overlap／join、開口淨空、來源歸帳、整板 recipe、固定規範仍執行；RC 來源與固定規範驗證也會用原 boolean 引擎重新核對全部已選目標，列為全域驗證，並未跳過遠端驗證成本。此增量證明局部建構減工，不宣稱整流程加速。所有產物仍經 R1 預期發布版本與漂移核對，舊核定不轉移。Stage4 全矩陣、新獨立 L3／適用 L4、主控驗收及一次 commit，與 Stage5～7 全部目標均保留。

## ADJ-003-06：啟用 cuts 的門窗高度與牆端來源修訂

`building_slab_cuts.enabled:true` 不再單獨造成這兩條路徑全算。除原開口／來源資格外，須有認證的切除原材料、實際目標及 cutter 審計、切除前來源材料 recipe；目前 operation、明確且不重複的 targets／categories 必須與認證原件吻合。未知設定、非法類別、缺配方或舊產物遭改動不能啟用。`cut_replay_evidence` 只檢查重建條件，授權仍來自原 HMAC、完整輸入與 kernel 身分，不採信 JSON 自稱 trusted／validated。

局部計算從原來源或認證切洞前材料生成宿主／開口／過梁，再沿用原收高及 RC 引擎。`merge_cut_audit` 合併受影響原件、殘片／全部移除、Z slices、volume、來源與高度規則；失效集含舊 RC 殘片，roof audit 也移除已消失的舊輸入 ID。未變板完全沿用；同層遠端材料及其既有 RC 殘餘不生成、不收高、不再作輸出切除。全域 RC 驗證仍可重新核對遠端目標，成本另列。

`rc_target_binding` 只在舊版明確選取某來源材料全部既有切除前片段，且沒有其他未選材料共用該來源時，將完整來源選取綁到目前候選／開口片段。當前材料的來源須完全落在原已選來源域；新增未授權來源不能混入。穩定 handle／instance、來源 hash 與候選幾何 ID 換版時，更新 targets 及追溯；消失片段記入移除集合。部分片段選取保留精確 ID；若原目標消失而無法證明目前對應，原引擎回退全算並具名阻擋，不會默默丟棄或擴大成整個宿主。

generated prepared 仍獨立從實際來源重建材料閉包並計算收高／切除，再交原 prepared 驗證器；新版基底仍可完整 source replay。正常局部路徑沒有全 prepare-base 或板生成。全算對照使用相同認證範圍的目標重綁；其前置材料準備列為 `full_rc_target_binding_recipe`／`full_rc_target_binding_conditioning` 或 `full_source_rc_target_binding`，納入入口總計。原 kernel 或其他身分不符時，即使形狀資格看似成立，也不能用舊局部配方作目標重綁。

`change-impact --summary`、review／revise／revise-source 的既有 `opening_height`／`source_revision` 附 `rc_cut_replay`、target rebindings、移除目標／構件、`native_geometry_inheritance` 與實際 native 入參。`rc_target_metadata_rebindings` 及 component stage 區分目標身分重綁與材料建構；歷史 native 檢查不改標成新 probe。來源、規則、精度、runtime、kernel、R1 預期發布內容及漂移／刪除保護、舊核定不轉移均維持。

有限開發證據涵普通／prepared 各一組實際改變切除結果的窗高與來源脫離，另含 coupled 候選換版、部分選取保護、正式 parser、非法／偽造／缺配方、獨立來源不一致、重綁後來源漂移及 kernel 不符。來源抽取／native 使用明示替身。仍保留 mixed／legacy／selection、無法對應的來源型別與原整模失敗語意之具名保護；Stage4 全矩陣及新獨立驗收、Stage5～7 目標未縮減。此處只證明建構減工，不宣稱整體加速。
