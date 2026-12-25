# 正式來源與前置檢查契約 v1

本契約身分為 `dwg-workflow-data-contract-v1`，實作於 `src/dwg_semantic/data_contract.py`。適用成對 initial／sync。Stage3 可測候選為 ADJ002-C01，repo runtime／依賴 pin 與候選同步；正式安裝未更新，仍待新的獨立驗收。下方 ADJ00201／02 的批次路徑與未傳播敘述為開發歷史；C01 使用 kit/public 說明與本份 bundled contract，不依賴那些工作目錄。


## 先選來源方案再批次材料

同圖面兩套互斥來源先比較，尚未選方案時不把所有材料候選先批次採用。來源hash相同不足以沿用別次方案；本案已有有效選擇則直接沿用，不重問尺寸／用途。逐實例／typed system辨明方案，先對照完整輪廓、轉角、柱、孔洞與板域；source-report的XY圖不是新核定。

1. `source-report JOB --output INVENTORY --evidence-map` 取得完整候選與來源；再用 `source-report JOB --from-report INVENTORY --instance-ref '{"source_file":"報告所列原來源路徑","instance_path":"完整放置路徑"}' --evidence-map --output LOCAL` 比較各方案。已有報告欠當版binding時另建，不補簽。`candidate-forms.json`／`candidates.json`保留輪廓、source IDs、typed system與角色；共享圖層不是互斥方案的唯一身分。
2. 把本案選擇與理由記在草案reason。使用JSON編輯器按 `entries[].candidate_ref.system_id`／原完整來源實例核對，將**明確未採方案**的具唯一ID候選批次設selected=true，decision只填category=reference及本案理由。逐候選記錄，不改共享layer_mapping／source ID，不順帶排除柱、其他家族或已採用材料。沒有唯一ID的profile保留來源證據，不虛構候選ID。未選方案可保留已辨識候選作2D參考，不必從recognizer刪除。
3. `edit-decisions JOB --patch-json SOURCE_CHOICES` 保存選擇與before/after。再 `source-report JOB --output SELECTED_REPORT` 取**選擇後當版**草案，先前草案因decisions變更已失效，不續用。只選已採方案與其他獨立已確認材料；category、主要圖層、base_z_mm、height_mm、footprint_confirmed及reason按本案有效資料填入。已採用柱／其他家族保留原值。材料必要值缺少或多圖層衝突仍須處理，不用套方案名稱猜用途。未決完整造型仍未選／pending，不能批次列reference。
4. `edit-decisions JOB --patch-json MATERIAL_CHOICES` → `diagnose JOB`。核沒有decision_target_unknown_or_ambiguous，核原柱／其他家族與未決造型清單；其餘真正缺項仍保留。之後才進必要prepare-base／full review及當版預覽核定。這些是草稿操作，已核定job先revise，不刪approval或挪用receipt。

**區分保留候選與退役系統：** `object_overrides[候選ID].category=reference` 是保留候選的用途選擇；`recognition.system_decisions[完整實例].action=reference` 會在下一次辨識移除該方案候選。不能先寫全方案候選覆寫再切後者，否則舊ID將失效。若本案確需整體退役，應在材料批次轉入之前處理；下一次正式辨識後重新取得當版報告／草案。既有已採用版本改選須revise，按原before/after歷程明確移除失效候選覆寫並逐筆保留理由、核未變柱／家族，不改ID讓舊核定續用。不確定的跨來源家族或角色衝突留待判讀，不以整層reference清帳。

上述沿既有source-report／draft／edit／diagnose，沒有新增方案分類器或自動形體選擇。支持批量編修同一份正式草案，不要求另寫schema轉接程式。常見預填／呈現範本另屬工具擴充，不能用推測尺寸填null。兩次同DWG固定重播只證此順序與防護，不證跨圖面普遍適用或完整省時。


## 決策轉入與早期阻擋

### 來源報告 → 明確選用草案

```powershell
python scripts/dwg_to_skp.py source-report JOB --output REPORT
python scripts/dwg_to_skp.py source-report JOB --from-report REPORT --candidate-id CANDIDATE --evidence-map --output LOCAL_REPORT
# 在 REPORT/decision-draft.json 編修：頂層 reason；只將已判讀列 selected 設 true，填 decision。
python scripts/dwg_to_skp.py edit-decisions JOB --patch-json CHOSEN_DRAFT.json
python scripts/dwg_to_skp.py diagnose JOB --summary
```

兩入口共用上述報告／草案契約。查詢成功不代表可建模；工作已核定則用 revise，不能刪 approval 來編修原 job。草案 schema 為 `dwg-source-decision-draft-v1`，綁 source version、runtime 與完整 job input hashes。`entries[]` 保留 candidate_ref、原 footprint、source_entity_ids、角色狀態、typed slab_owner_refs；此 refs 清單為報告可用的引用目錄，不是替每個候選選定板主體，也不自動寫入收高決策。`source_provenance` 保留來源／原圖層／實例／已宣告用途。預設 selected=false，decision.category／reason／高度未確認時為 null。編修只採 selected=true 的唯一候選，原輪廓／來源不可在草案中改寫；未選列及 null 不會變成來源排除。正式 edit-decisions 轉為原 audited patch，保存理由及實際 before／after，仍不核定、不生成幾何。

已支援成材的 wall_materials／columns／curtain_accessories／facade_sections／source_composite_materials 可填與候選相符 category、reason、footprint_confirmed=true、primary_source_layer、base_z_mm、height_mm；數值由來源／本次判讀提供。facade_unresolved_faces 等不是可直接拉高的材料配方，選為實體會拒絕並保留待判讀，須沿現有來源綁定材料配方續作。可逐項明確選 reference／exclude 並記理由，但只處理該候選，不順帶把支持來源整批排除，也不代表真人核定。

採用整組造型的正向出口：先沿[既有補充輪廓契約](job-workflow.md)的 `source-composites.json`（`dwg-source-composites-v1`）或已支援材料候選保存實際來源綁定輪廓，再產source-report。報告會讀取當版配方輪廓供查詢／草案，不做capture或成材；原配方驗證仍在review／prepare-base。明確採用材料候選後，在原 `facade_unresolved_faces` 候選的decision填實體category、reason及 `material_candidate_refs:[{"kind":"source_composite_materials","id":"本案材料ID"}]`，同一草案可同時選材料與原造型列。這不是把face直接填成實體：guard核引用存在、有效採用用途／輪廓、來源屬該造型、無來源角色衝突，以及引用材料輪廓聯集覆蓋完整原造型，才列 `adopted_via_material_candidates`，解除該語意待解。少量hatch／僅部分輪廓／未採用／外來來源／錯ID均保持pending，不必把已採用造型誤標reference／exclude。此解除只證明明確的語意連結與XY輪廓，不取代原材料重建、來源構造／Z／孔洞／native QA及當版核定。

`candidate-forms.json` 的 records 列角色、來源參考／處置、實際關聯材料 ID、原輪廓及 uncovered_footprints；assemblies 保存所選整組的各候選輪廓與開端點，不把閉合空腔自動填成材料。未解造型回 `candidate_form_requires_semantic_review`；已採用家族被來源角色壓掉回 `candidate_role_conflict`，均保留 candidate/source IDs 與下一步。只有候選自身具用途及理由的 reference／exclude 可結案，圖層／來源 reference 不足以消掉未解造型。`coverage_state=historical_unverified` 表示觀察舊模型 XY，不能稱當版覆蓋證明；即使 current，XY 同類且共享來源的覆蓋量也不證明高度、構造或原生 QA。局部圖橙色 form_gap 同樣保留此有效性界線。

`slab_boundary_supports` 列 typed system owner、角色、來源總長與支持板界的局部長度／partial_boundary_support，僅是 XY 原線與配置 extent 的證據，不是實體材料或板底 coverage。system／shell／region 不互換；後續仍需當版板域與既有收高驗證。

`--from-report` 只接受新產出且未篩選報告。`reuse_binding` 核來源參照／單位版本、實際 job 檔案集合與 bytes、runtime 和報告產物 hashes；必要 source freshness 及當前便宜前檢保留，不辨識、不組裝、不 prepare_slabs／material／SDK。此為診斷重用，不是安全認證或核定 receipt。舊報告缺可靠 binding 明示不可重用，不能補簽；來源／分類／決策／規則／配方／review／model 等真漂移就另建報告。`--diagnostic-base` 與 `--from-report` 不並用；需要當版重算時另產報告。

現行 `check_inputs`／`check_context` 共用候選的實際轉入設定，先核下列可由資料判定的條件。`edit-decisions` 可保存 pending 草稿，非法引用／數值不寫入；已核定工作沿 `revise --decisions-patch`，仍需當版 review／預覽核定。

- 開口分為 `adopted`、`reference_unused`、`role_unresolved`（關閉自動辨識時保留 `automatic_disabled`）。已確認家族覆寫優先於來源圖層；明示原始開口與來源覆寫亦是有效目標。只有已採用實體要求高度 coverage。未採用且角色明確參考／排除的候選保留 audit；用途未決回 `opening_source_role_unresolved`，不能默認參考。binding 須精確指向已採用開口，保留 token、單位、基準、作用範圍及覆寫理由的原驗證；量測／leader 空間關係仍由原幾何驗證。
- 補充輪廓先核來源版本、ID／來源綁定及實體／參考決策。只有整層 reference 無法代替新增補充候選的用途決策；`composite_role_requires_decision` 回候選與正式編修下一步。
- `wall_under_roof.height_projection_regions[].roof_component_ids` 可用唯一舊字串或 `{kind:"region",system_id,component_id}`。system 與 shell 不能當實際板底；失效／歧義、floor／riser、cap 與實際 bottom 不符、來源不屬目標均阻擋，回 `expected_kind`／`expected_role`、欄位、ID 與下一步。typed refs 在原收高引擎解析為實際 ID，audit 保留 canonical 引用。
- 只有配置與舊 payload 時，檢查只代表提供的資料。板域尚未展開或樓板決策已改時，`deferred_checks` 明示需當版板域；review／prepare-base 先用既有 slab 引擎生成必要板域，再檢引用，拒絕後不進建築 assembly／replay／material conditioning／SDK。此步明列 `required_geometry_scope`，不稱 metadata 可判所有幾何。來源／範圍／尺寸真變仍走原完整防護。
- 已知資料阻擋沿原 blocked review 保存；組裝後才發現的阻擋保留原明細，SDK 標記 `skipped_existing_blockers`，`skipped_review_stages` 明列未跑範圍。合法資料仍進原組裝、空間檢查與 SDK。sync 除 intent-revision 優先分流外，資料與參數檢查先於 CAD context／橋接讀取。

## 版本與既有介面

| 資料／操作 | 版本與必要內容 | 缺項或錯誤 |
| --- | --- | --- |
| `document.json` | 既有 normalized document；`intake` object，`units="mm"`，來源路徑／版本與 `entities`、`resolved_instances` object arrays | 未正規化、錯型別、非法 Z 阻擋依賴其幾何的操作；沿用既有來源新鮮度檢查 |
| `decisions.json` | `dwg-skp-decisions-v2`；`source_sha256` 與來源一致；`layer_mapping`、`object_overrides` 為 object of objects | 尚待決策可缺檔或保留 null；不能生成依賴該值的模型。已提供的非法值是 error |
| context | `dwg-job-context-view-v1`；保留來源、決策狀態、檔案版本與核定界線 | 讀取不遷移、不核定；非有限決策值可供診斷，該內容 digest 為 null，仍為 draft |
| source report | `dwg-source-report-v1` 不變；新增 `data_contract`、`preflight`、`slab_references` | 正常輸出仍保存 sources／candidates／remainders／issues；不授予建模權限 |
| issues | `dwg-typed-issues-v1`；`issue_records[]` 具 `code`，本次檢查另具 `field`、`state`、`blocks` | 保留既有 raw issues；summary 按 code／欄位分組，不能當成已證明共同根因 |
| decision edit | `dwg-job-decision-patch-v1`；來源、原決策檔 hash、reason、edits | 新增寫入前的基本型別／引用檢查；pending 可存草稿，error 不寫入 |

`schema` 不存在的既有決策仍可讀，`preflight.compatibility.limitations` 明列無版本的限制，不改寫舊核定。已宣告但不支援的決策版本回報 `decision_schema_unsupported`。本契約是現有資料的邊界規約，未宣稱完整驗證所有既有幾何／QA 欄位。

## 識別、來源相依與資料型別

| 對象 | 識別／引用 | 來源與關係依據 |
| --- | --- | --- |
| 原始或展開來源物件 | 非空 string `entity_id`／`id`；舊資料沿用 `entity_key()` 的來源、instance path、handle 組合 | `source_file`、原／有效圖層、instance path；重複圖塊 handle 不是共同物件 ID |
| 一般材料、柱、開口等候選 | `candidate_ref={kind,id}`，若屬系統亦有 `system_id` | `source_entity_ids:string[]`，以及現有 geometry evidence；有些尚未解決的記錄沒有可唯一選取的引用 |
| 帷幕 hatch profile | `candidate_ref={kind:"facade_hatch_profiles",system_id,loop_index}`，loop index 為非負 integer | 可沒有 `id`；保留 profile 自身的 source IDs、footprint、loop type |
| 材料構件 | 既有 `groups[].id`、category、source IDs、Tag、高度 | 構件 ID 與候選 ID 不視為同一型別；保留產生器既有關係欄位 |
| 材料餘段 | `source_entity_id`，以及 `component_ids`／原 `component_or_boundary_ids` | 保留 status、geometry_validation、原來源線；不因短小或未覆蓋便自動歸為 reference |
| 開口宿主 | 既有 `opening_patches[].host_ids:string[]` | 必須存在於來源／提供的 payload 且屬 architectural／structural wall；未知宿主不能以名稱推測補齊 |
| 樓板作用範圍 | system、shell、region，見下節 | source IDs、annotation IDs、system ID 與實際 payload 各有不同用途 |
| 編修與版本 | `source_sha256`、context `file_hashes`、patch `expected_decisions_file_sha256` | `edits[].path` 是 string／非負整數的路徑陣列；核定仍由現行 review／approval 綁定 |

識別不能用異質資料的通用 `row['id']` 取代。`--candidate-id` 保留，僅接受唯一的一般 ID；重複 ID 必須改用完整型別引用。候選缺少穩定識別證據時 `candidate_ref=null`，仍可按來源或圖層閱讀，不虛構 ID。

## 單位、Z 與尺寸

- `intake.units` 描述已正規化來源幾何，須為 mm。若有宣告 `input_units`，`scale_to_mm` 須為相符的有限正數。
- 舊資料缺 `input_units` 時保留已正規化 mm 與合法既有 scale 的可證明範圍；不反推原圖單位，輸出 `original_source_unit_not_declared; normalized_mm_only` 限制。
- 決策 `*_mm` 值已是 mm，不再乘來源 scale。`floor_datum_m` 是既有 m 基準欄位。Z=0 有效，負的基準 Z 合法；bool、字串、NaN／Infinity 不是合法數值；高度／厚度／寬度須大於零。
- 既有未提供 `base_z_mm` 的物件保留原模型 Z=0 行為；二維來源沒有 Z 時保留其既有平面語意。提供的 Z 必須有效；斜面投影與實際宿主覆蓋仍交既有幾何驗證，未新增推測。
- `base_z_mm + height_mm = top_z_mm`。開口相符容差沿用 .001 mm；slabs 依既有 `HEIGHT_TOLERANCE_MM` 檢查。
- 既有 `opening_annotation_bindings` 沿用原 note parser、單位與 `reference_z_mm`。可在 footprint／空間配對前查出已綁定窗台、窗高與窗頂矛盾；空間關係、leader 與完整覆蓋仍須後續正式驗證。
- 樓板沿用 `_profile()` 的純數值規則，包括 `default_200` 的既有 200 mm 厚度政策；`explicit_required` 缺厚度、缺標高／範圍／角色／確認則 pending。

## 三種樓板引用

```json
[
  {"kind":"system","system_id":"upper"},
  {"kind":"shell","system_id":"upper","component_id":"whole:upper"},
  {"kind":"region","system_id":"upper","component_id":"cell:upper:0"}
]
```

`slab_references(config,payload)` 只列 config 內的系統、payload 中實際 boundary_mesh 外殼，以及 construction_cells／prism 展開域。沒有新外殼或展開域證據時，不建立相應引用。`slab_zone_id` 與整板的 XY 投影不自動等於一個展開材料域。

```python
from dwg_semantic.data_contract import slab_references, resolve_slab_ref
catalog = slab_references(decisions["slabs"], payload)
system = resolve_slab_ref({"kind":"system", "system_id":"upper"}, "system", catalog)
shell = resolve_slab_ref("whole:upper", "shell", catalog)  # 舊字串須唯一
# resolve_slab_ref(shell, "region", catalog) -> WorkflowError
# resolve_slab_ref("unknown", "system", catalog) -> WorkflowError
```

`expected_kind` 必須明示。錯類、未知、重複或跨類歧義均拒絕。既有 `applies_to_system_id`／`applies_to_system_ids` 操作仍只接受系統 ID 字串；不能塞入 shell／region ID 或引用 object。需從已解析的 system reference 取得 `system_id`。舊核定不補足缺少的 shell／region 證據。

## 前置檢查與阻擋時點

| 操作 | 基本檢查失敗後行為 |
| --- | --- |
| initial `review` | recognition、建模 recipe、RC 組合與 SDK 前停止；仍保存既有 blocked review／model.plan／摘要，`preflight_only=true`、groups 空、SDK status=`skipped_basic_preflight`；保護原輸入 |
| initial `prepare-base` | recognition／組裝前回 blocked，不寫 base 或衍生決策 |
| sync `plan` | 原 job／參數先檢查，錯誤先於 CAD capture 與 native snapshot；已提供 CAD 選取／整模資料的非法 Z 先於 native／delta 幾何檢查 |
| `source-report` | 不要求決策檔。尚待高度等決策仍輸出來源與候選；`--diagnostic-base` 只在模型基本前置條件成立時才計算組裝，否則保留 pending／error 明細 |
| `diagnose` | 唯讀回傳前置結果與既有 review 狀態，不建立幾何或核定 |
| `edit-decisions` | 套到記憶體後檢查 error，成功才寫草稿；pending 不阻擋存檔 |

本次 preflight 的 `status` 為 ready／blocked；`decision_state` 為 consistent／needs_decisions／invalid。`issue_records[].field` 是可閱讀的欄位定位，`source_entity_ids`／candidate_id／component_id 指出作用範圍。相同欄位的缺高度合併來源清單，保留逐筆作用範圍；不產生數百個相同欄位訊息。

既有 source report 的 `needs_decisions`／`diagnostic_ready` 名稱不變；請用其 `preflight` 判斷 pending 與非法資料，不能把查詢 exit 0 當成已可建模。建模 blocked 與 sync 基本錯誤的 CLI exit 為 2；來源查詢成功可為 0。同步的實際模型宿主／漂移／交易保護仍由現有 native observation 與幾何入口判斷。

## 可直接使用的例子

下列兩個正式入口共享 `source-report` 的旗標；`JOB` 必須已有 normalized document、classification、rules，可以沒有 decisions。

```powershell
python skills/dwg-layered-skp/scripts/dwg_to_skp.py source-report JOB --output OUT --source-id "source:alpha"
python skills/dwg-skp-sync/scripts/dwg_skp_sync.py source-report JOB --output OUT2 --layer "Layer Alpha"
$profileRef = '{"kind":"facade_hatch_profiles","system_id":"system:panels","loop_index":1}'
python skills/dwg-skp-sync/scripts/dwg_skp_sync.py source-report JOB --output OUT3 --candidate-ref $profileRef
```

本批最終合成 JOB 與實際 launcher 原始輸出位於 `work/example-contract/cli-r2/` 下的 `cli-input/`、`cli-output/`、`cli-commands/`。本案一般 `skills/.../runtime` 尚未傳播本輪 src 修改；本次可執行的成對測試入口位於同目錄 `launcher-r2/skills/`，不是正式安裝。

有效尺寸例：`{"category":"opening","base_z_mm":815,"height_mm":925,"top_z_mm":1740}`。`height_mm:null` 是待決策；`height_mm:false`、`height_mm:-1` 或 `top_z_mm:1750` 是非法／矛盾輸入。通用合成生成器與例證見 `tests/test_data_contract.py`。

編修例（SOURCE_SHA／FILE_SHA 須取目前 context／檔案版本）：

```json
{
  "schema":"dwg-job-decision-patch-v1",
  "source_sha256":"SOURCE_SHA",
  "expected_decisions_file_sha256":"FILE_SHA",
  "reason":"依本來源確認開口高度",
  "edits":[{"op":"set","path":["object_overrides","opening:1","height_mm"],"value":2100}]
}
```

以上為 ADJ-002-01 的前置契約。ADJ-002-02 的來源、關係與共同根因查詢擴充如下；仍不包含新來源辨識、局部證據圖、完整編修追溯或正式兩案建模。第2級通過不代表原生模型或 SDK 驗收。

## ADJ-002-02：正式來源查詢

initial／sync 的 `source-report` 共用下列選取。每類重複參數是 OR，各類之間是 AND；保留既有「在同一候選上，各條件可由不同來源成員命中」規則。raw direct sources 仍須逐筆同時符合各類條件，因此 source A＋layer B 可命中一個跨 A／B 的 profile，但沒有符合交集的直接來源；其來源會明列為必要相依。

| 選取 | 型別／行為 | 不足或歧義 |
| --- | --- | --- |
| `--source-id` | normalized `entity_id`／既有 `entity_key()` string | 未知 ID 拒絕；handle 不是 source ID 別名 |
| `--layer` | 原／有效圖層依既有規則取值，string | 保留舊合法空查詢，`selection.unmatched_layers` 明示不存在的圖層；無法從候選來源判定圖層則拒絕 |
| `--instance-ref` | JSON object，恰有非空 string `source_file`、`instance_path` | 缺來源檔、只給 handle、未知路徑均拒絕；不以 handle 猜圖塊 |
| `--candidate-id`／`--candidate-ref` | 一般 string ID 或前述異質 typed reference，兩者同類 OR | ID 重複／無法唯一解析則拒絕；loop_index 不接受 bool |

實例以 Windows 路徑等價規則比較來源檔，以 `/` 分段的完整 instance path 比較實例。選取已由來源階層證實的父路徑包含其子路徑；`one` 不匹配 `one-extra`。來源檔不同而 path／handle 相同，仍為不同實例。

`selection.json` 分列 `direct_source_ids`、`direct_candidate_refs`、`dependency_source_ids`、未解析候選來源及 selectors。candidate 只回匹配項目。`sources.json` 保留註記、`source_refs` 與顯式相依 `dependency_sources`。未篩選時預設以 `dwg-source-ref-v1` 綁定工作目錄的 `document.json` 與 SHA-256。使用 `load_report_sources(report_dir, job_dir=None)` 讀回直接來源列，篩選報告和指定 `--include-sources` 的報告也支援同一讀法。餘段按直接選取範圍回傳。`source_count`／`source_counts_by_layer` 為全來源統計，`selected_source_count`／`selected_source_counts_by_layer` 為本次直接範圍。

### 輸出與實際證據

| 檔案／schema | 可直接取得的內容 |
| --- | --- |
| `source-evidence.json`／`dwg-source-evidence-v1` | 每一作用來源的 source_ref、direct／dependency、instance、宣告角色／理由／決策路徑、requested 高度與其 missing／valid／invalid 狀態、材料或邊界對應、覆蓋、處置與實際證據位置 |
| `relations.json`／`dwg-source-relations-v1` | 具型別的 nodes、具方向的 edges、各節點的可直接閱讀 relations、未解決欄位；保留 evidence 與 validity |
| `root-causes.json`／`dwg-source-causes-v1` | 先列可證明缺項、數量、作用來源／構件、處置入口，再索引 issues 明細；未能證明共同原因者明示 unknown |
| `issues.json` | 逐筆 typed／raw issues、來源與版本基準、分組摘要；每個選定 issue index 在根因組中恰出現一次 |
| `remainders.json` | 部分／未知／不可用覆蓋與 disposition；unknown 的 uncovered_length_mm 是 null，短線不自動 reference |
| `source-report.json` | 以上摘要、selection、evidence_basis、artifact 名稱到實際檔案的映射與完整檔案位置 |

證據位置是 `{artifact,pointer}`，pointer 為該 JSON 檔案中的位置，artifact 可用主報告 `artifacts` 直接解析。例如 `/final_source_accounting/records/0` 指向原 producer 的量測記錄；決策 path 仍為可送入既有編修介面的路徑陣列。

角色視圖僅抄錄既有 layer／object 決策與理由，不新增角色判定。重複 handle 的舊 object override 不套到多個實例，會標示被忽略的歧義。`representations[]` 直接帶出對應構件／邊界／開口的類型及實際上下界，requested 尺寸不混作實際生成高度。相關關係以 `relations_ref={artifact:"relations",pointer:"/nodes/N/relations"}` 指回同份 relations.json 的完整原關聯陣列，避免把整板的全部相依逐來源重複展開；主報告 artifacts 提供檔案位置。既有 ref／category／height／validity／evidence 保留，局部圖與根因讀原 relations，不依賴此重複 inline 陣列；外部讀取者若曾直接讀 representations[].relations，須沿 relations_ref 解析。

### 保存成果與覆蓋可信範圍

`evidence_basis.state` 為 current／stale／unverified／unavailable。保存成果的 current 指來源、完整 review input hashes、自身 review digest、model 檔案版本與 runtime 均匹配目前輸入，**不代表新算幾何、原生 QA 或新核定**。缺完整舊版本證據為 unverified；有失配為 stale；沒有 model.plan 為 unavailable。舊核定不改寫。

只有 current accounting 內存在有效的 source_length_mm／uncovered_length_mm 量測才列目前數字：未覆蓋為 0 且來源長度大於 0 是 complete；有正的未覆蓋長度是 partial；生產者確有零長度量測標為 not_lineal，不當成材料覆蓋完成。無記錄、沒有線性量測是 unknown；失配、重複記錄或無法解析對應為 unavailable。目前數字均為 null 時，不表示長度為零。舊 status、reason、geometry_validation 保存在 observed_record 供查閱，保留其有效性限制。

building 的開口與宿主保留 `opening_host`／`opening_cuts_host` 方向和既有 audit 位置；source／candidate／component／opening 使用不同型別。slab system、whole shell 與 construction cell／prism region 各有獨立節點。whole shell 的高度是 envelope，不能當成每個 region 的厚度；XY 投影不建立 region。`height_projection_region`／`height_cap_region` 只列既有投影／帽域引用，沒有域記錄時明示未解決，不假裝有實際板域。

沒有宿主、height bounds 或 actual audit 時回傳 unresolved，不推測補齊。正常查詢不呼叫來源辨識、模型 recipe 或 SDK；明示 `--diagnostic-base` 才可能組裝，且仍受 whole-job 基本前置檢查約束。`--underside` 僅執行下述必要樓板／局部2D診斷，不執行建築組裝或SDK。若當次診斷重新產生 classification，另存 queried-classification 以維持指標所指內容；不寫回 job。

### 共同根因與 compact 查詢

共同缺高度須由**本次基本驗證器確實回報為必需但缺失**的來源證實，再依同一決策 path、來源檔、角色與基準分組。非法數值、reference 不需高度或可依既有板底規則推導的高度，不能當成缺值。相同 issue code 不足以證明共同原因。來源依賴缺失與顯式宿主 record 不存在，也只依目前文件／提供的 payload 佐證，不能推論 live CAD／SKP 沒有該宿主。

不同原因分組，未知原因維持 unknown；相同未知觀測可合併顯示重複次數，`common_cause_proven=false`。`issue_count` 是觀測筆數，affected_source_count／affected_component_count 是去重作用數，不混用。`action` 提供 edit-decisions 的 path 或來源／宿主核對入口，不自動編修、核定或將缺料宣告為 reference。

```powershell
$entry = 'skills/dwg-skp-sync/scripts/dwg_skp_sync.py'
python $entry source-report JOB --output OUT --layer A --summary
$instance = '{"source_file":"D:/drawings/vendor.dwg","instance_path":"assembly/one"}'
python $entry source-report JOB --output OUT2 --instance-ref $instance --layer A --summary
$profile = '{"kind":"facade_hatch_profiles","system_id":"facade:one","loop_index":0}'
python $entry source-report JOB --output OUT3 --candidate-ref $profile --summary
```

`--summary` 先給 cause_summary／cause_groups（至多五組）、作用數、覆蓋與關係數、版本限制，再給少量 issue preview；完整 groups／明細在檔案中。一次查詢可同時回答角色、餘段、宿主與高度，不需額外腳本拼接。本次不提供局部圖、完整 before／after 編修追溯；不支援的關係欄位也不以幾何推導補齊，保留原檔位置供後續實作。

正式查詢量測及必要原件見 `work/example-contract/query-report.md`。這是查詢命令數與必要往返紀錄，未聲稱效能加速。一般 skills/runtime 與正式安裝仍未傳播本輪 src；可執行測試副本版本及適用證據見報告。

## ADJ-002-03：局部證據圖與決策追溯

本段是 C01 現行擴充。兩入口都提供 `source-report --evidence-map`、`edit-decisions --patch-json`、`decision-history --edit-id`；建立新版本的 revise 仍由 initial 入口執行。repo 成對 runtime／pin 已傳播，正式安裝未改。

### 局部圖

`--evidence-map` 產生 evidence-map.svg、evidence-map.json；有既有 optional review 依賴 matplotlib 時同時產生 PNG。`--map-bounds XMIN YMIN XMAX YMAX` 指定有限且遞增的 mm 範圍；`--issue-index N` 可重複，按本次 query 已選定 issues 的 index 聚焦。兩者也會啟用局部圖。跨查詢引用 issue index 前須核對輸入版本。

圖例區分原線／context、saved candidate、材料 XY、歷史／未核實材料、可定位未覆蓋線及既有 conflict footprint。無 id profile 以 system／loop 顯示，保留真正 typed reference。圖內編號對照右側 ID，SVG tooltip 與 JSON 保存完整值、證據 pointer、viewport 與輸入版本。

預設依直接來源、候選與問題 footprint 取局部範圍；超大分散來源會繞第一個可定位物件裁切局部，並記錄 automatic_local_crop。可用 map-bounds 指向另一區。context 只顯示 viewport 內合理數量的線。渲染只用既有 SourceIndex、footprint 與裁切；不呼叫 recognition、building recipe 或 SDK。

缺口優先讀既有 current remainder WKT。另可對 current 的實際來源線與已綁定材料／開口 footprint 做呈現用差集，但其來源總長及未覆蓋長度必須與既有 accounting 在原容差內一致；有未解析 RC subtraction 時不使用此捷徑。這不建立新的 accounting 或建模判定。只有長度沒有形狀、資料失配或幾何不足時列 unavailable，不畫猜測缺口。conflict 只讀現有問題的明確 footprint，不自行判斷模型衝突。stale／unverified 材料用 historical 樣式，不能標為當前已驗；原線仍有目前輸入版本。

`evidence-map.json` schema=`dwg-local-evidence-map-v1`，保存 bounds_mm、source_sha256、observed_source_sha256、input_file_hashes、material_evidence_state、notes、unavailable[]、可見圖層 counts 與實際 clipped geometry WKT。沒有可定位幾何時 status=`no_localizable_geometry`。XY 投影仍不代表實際 slab region 或 native QA。

### 成功修改的前後內容

既有 patch schema 不變。新紀錄位於 `decision-edits/EDIT_ID.json`，schema=`dwg-decision-edit-v1`：

```json
{
  "edit_id":"工具回傳的32位hex",
  "source_sha256":"來源版本",
  "prior_decisions_file_sha256":"原實際檔案版本",
  "result_decisions_file_sha256":"新實際檔案版本",
  "reason":"本次理由",
  "changes":[{"op":"set","path":["notes"],"before":{"exists":false},
              "after":{"exists":true,"value":"新內容"},"changed":true}],
  "publication":"committed",
  "approval_granted":false
}
```

remove 的 after.exists=false，明確區分原不存在與 JSON null；連續修改同一路徑保存順序 before／after。只保存實際路徑的內容，不複製整份來源或決策。bool／number 的 JSON 型別差異也算變更。source、衍生規則、核定／版本身分欄位受保護；空理由、來源／原檔版本失配、非法尺寸不寫入。

工具編修使用同 job 的排他鎖並在換檔前重檢來源、輸入與核定狀態；先持久保存完整 delta，再原子換 decisions。換檔前失敗保留原決策及 not_applied 紀錄；失敗時不把外部編修覆寫回舊快照。成功換檔後若最後 publication marker 無法寫入，完整 prepared delta 仍在，結果明示 applied_from_prepared_record；history 按實際目前檔案版本解析，不會假稱沒有修改。排他鎖與版本重檢是本工具的檔案編修保護，不是任意外部儲存系統的交易服務。

`decision-history JOB --edit-id ID` 是唯讀入口，回傳理由、前後路徑、實際檔案版本與 apply_state。新版本之後的紀錄標為 historical；來源仍以保存的 normalized source identity 比對。既有舊 audit 沒有 before／after 時標為 legacy_record_without_before_after，不反填舊證據。

`revise --decisions-patch` 先驗 patch，再於獨立新 job 保存 parent_job 與 delta。保留既有 seed／review 路徑，另記 final_path_states 與新 job 最終決策檔版本，分清 requested patch 與後續既有規範處理。review 失敗保留 revision_failed，不改為成功；blocked 草稿仍沒有新核定。原已核定 job 不能用 edit-decisions 改寫。

```text
INITIAL source-report JOB --output MAP_OUT --layer WALL --evidence-map --map-bounds -500 -500 11000 1000 --summary
SYNC edit-decisions JOB --patch-json PATCH.json
INITIAL decision-history JOB --edit-id RETURNED_ID
INITIAL revise JOB --to NEW_JOB --decisions-patch PATCH.json --summary
```

正式入口不需要案例專用查詢或修改 helper。public/create-demo.py 僅準備公開合成輸入及 patch 範本；不可把它當工具功能或原生模型驗證。C01 公開讀取邊界與獨立必跑建議見 kit/public/TEST-INSTRUCTIONS.md；整批獨立驗收與 Stage3 commit 由主控後續派工。ADJ003～005 與兩案原生整合仍保留。

### 操作內準備與 compact 輸出

同一次命令可共用當前純幾何／來源表示；各 validator 仍自行判斷，新的命令／不同 job 不繼承準備結果。`--summary` 的問題及原因群最多預覽 5 筆，來源／相依／重算 scope 以計數呈現，保留版本、退出狀態與完整證據位置。`full_result_file` 指向 `performance/command-result-*.json` 中本次完整 response；既有 review／issues／relations／root-causes 檔與不加 `--summary` 的完整 JSON 契約不變。型別化 cause 的 kind／決策 path 與未知 null 保留，不能把摘要計數當作省略驗證或模型核定。


## 板底與部分板界來源的前置診斷

`source-report JOB --underside --output NEW` 在兩入口皆可用。metadata錯種類、缺投影輪廓／底高／來源及已知錯誤remainder角色先回報；實際region需展開時只做既有樓板準備與2D差集，不組裝建築、不跑replay或SDK。`spatial_check=not_executed`附原因，不能當零缺口；其他語意pending不遮掉獨立可算的板域。`diagnose`仍僅metadata，`deferred_checks`會明列未做空間驗證。

`underside-diagnostics.json`包含：

- `roof_regions[]`：`ref={kind:region,system_id,component_id}`、當版`bottom_z_mm`、`footprint.outer/holes`與來源ID。system／whole shell不能代region；不從整板envelope猜局部板底。
- `uncovered_regions[]`：作用component、來源、局部`footprint`及面積。多區形狀為`{parts:[{outer,holes},...]}`；讀取者應保留parts，不能一律索取outer。候選輪廓的basis明列`current_declared_candidate_contours_not_final_material`，未執行最終分材、洞口或native品質驗證；prepare-base另對實際基底檢查。
- `boundary_supports[]`：typed system owner、來源總長／支持長、支持及餘段WKT、`partial_boundary_support`、是否已有building材料採用。支持板界不表示全線材料覆蓋。沒有可讀線段列unavailable；不把缺幾何當完整。

已有精確純建築基底時，可明示加`--prepared-base-plan PATH`，對同一document／source的留存輪廓做板底觀察，補足候選尚未展開的過梁等範圍。此時basis為`explicit_retained_geometry_observation_not_current_recipe_validation`、`observed_base.qualified=false`，不重放、不轉移舊receipt／核定。基底path/hash隨診斷綁定，報告／草案重用時原檔漂移拒絕。它是使用者明示的版本幾何比較，不能冒稱當前決策已全算；真改材料後仍需新組裝／獨立review。此參數不可與diagnostic-base／from-report並用；後續直接from-report重用已綁觀察。

新案沒有舊基底，或prepare-base已被實際殘餘缺口擋住時，使用`source-report JOB --diagnostic-base --underside --output NEW`。在原基本／語意guard允許下，它真組裝一次未核定建築幾何，basis為`current_assembled_building_base_before_independent_review`，再從實際輪廓輸出精確缺口及同一綁定草案；不發布可信base。完成草案後沿edit-decisions→prepare-base→review。若R1語意仍pending，組裝不執行，報告明列candidate basis／未解限制；先正式解決語意，不能清pending或把舊幾何改稱current。診斷組裝及後續必要獨立重算各自計成本。

未篩選報告可供正式草案編修。保留原報告檔案，另複製`underside-draft.json`為CHOICES：

```json
{
  "id": "uncovered-height-scope",
  "kind": "projection",
  "selected": true,
  "footprint": {"parts": [{"outer": [[0,0],[10,0],[10,2],[0,2]], "holes": []}]},
  "decision": {
    "roof_component_ids": [{"kind":"region","system_id":"CURRENT_SYSTEM","component_id":"CURRENT_REGION"}],
    "cap_z_mm": 0,
    "source_entity_ids": ["ACTUAL_ROOF_SOURCE"],
    "reason": "Replace with this job's confirmed bottom, source and scope evidence"
  }
}
```

上例只是欄位形狀，ID／輪廓／底高必須取當版實際證據；`cap_z_mm:0`不是預設。實際模板所有列`selected=false`，底高及理由未知為null。projection只能補`decision`四個欄位，原`id/kind/footprint`不可改；底高須等於選定水平overhead region，來源須支持各region且不超出其來源聯集。投影只約束既有垂直材料高度，不能延伸RC／移孔／移外框。

partial列為`kind:partial_boundary_source,id:<完整來源ID>,selected:false,decision:{status:null,reason:null}`。只有經本案確認其為參考支持證據，才選`status:reference`及理由；已有building材料採用不提供此捷徑。轉入會把該來源從板系統的完整材料來源清單分離，保留原完整來源ID清單、所有support量測及原evidence，另保存明確reference disposition；不把所有細線整批參考或整批實材。`scope:unmodeled_remainder`要求實際building材料provenance，不能拿純板界證據替代。無法明確判讀則保持未選、待解。

CHOICES頂層需非空`reason`；runtime、來源版本、完整輸入hash及原診斷產物均綁定。`change-impact JOB --patch-json CHOICES`唯讀列出changed paths、原影響矩陣、prepared base失效原因及下一步；這是預告，不授予舊base／QA重用資格。`edit-decisions JOB --patch-json CHOICES`沿既有audit保存before/after。已核定工作轉initial `revise JOB --to NEWJOB --draft-only --patch-json CHOICES`；預設revise仍自動走prepare/review。

`--from-report`可重用當版未篩選報告的板底診斷；來源／分類／決策／規則／runtime／產物漂移拒絕，不重算或補簽。新修正必須另建當版診斷；同命令樓板packet按document/config傳遞。必要的組裝、獨立replay及最終SDK關卡仍保留，不能承諾固定只計算一次。


### prepare-base精確阻擋直接草案

組裝後精確板底檢查未通過時，prepare-base同命令把**當次已算出的**完整diagnostic及未選用草案存於job/performance/underside-blocked-<id>/，回傳`underside_draft`、`underside_diagnostics_file`、`underside_result`。summary保留這些檔案入口。草案仍是dwg-underside-decision-draft-v1，`binding_kind:blocked_prepare_base`明示這是精確阻擋來源；模板理由／未知底高仍null，所有selected=false。

保留該資料夾原產物，複製草案到CHOICES，按既有欄位明確選用／理由／typed region／底高／來源後，用`edit-decisions JOB --patch-json CHOICES`；需要時先用change-impact --patch-json預告。這條路徑不再為草案組裝或計算2D。缺完整資料則依原阻擋／未執行原因補足，不改用近似或補高度。修改決策之後依原相依重新prepare-base及完整review，包含必要獨立重放；不是承諾整案只算一次。

underside-result.json採既有runtime／source version／完整input files及必要artifact hash/digest binding。來源／決策／規則／runtime／原草案／診斷產物漂移、缺binding舊結果、錯型或改輪廓均拒絕，重取當版必要阻擋即可；不從舊command-result或歷史diagnostic補簽。該bundle只供原草案編修，不是完整source-report，不能拿來from-report產生來源／板關係，也不帶approval、可信base、review或native QA資格。一般source-report／diagnostic-slabs完整重用契約不變。


## 已知資料整理與提案圖的可執行範本

同包 `scripts/review_proposals.py` 是薄範本；直接使用現有 bundled runtime 的來源相依、draft guard、既有 SVG／PNG renderer，不增加建模／認證引擎。同步技能也呼叫此同一範本。它只讀 job，輸出到**全新**目錄，不改原草案／核定；正式變更仍交 `edit-decisions` 或已核定版本的 `revise --draft-only`。兩種原 schema 的 `decision` 不能改叫 `value`。

### A 先比較互斥來源，再選材料

沿既有正式入口，無需新適配器：

```powershell
python scripts/dwg_to_skp.py source-report JOB --output REPORT --summary
python scripts/dwg_to_skp.py source-report JOB --from-report REPORT --output COMPARE --instance-ref '{"source_file":"ACTUAL_SOURCE_PATH","instance_path":"EXACT_INSTANCE_PATH"}' --evidence-map --summary
# 或重複 --candidate-ref，必須用 candidates.json 的完整 typed ref（包含 system_id/loop_index）。
```

以該 job 已確認方案的 source_file＋instance／typed refs 選源；另一套逐候選具理由保留reference，沿 R1 決策草案正式轉入，再取得當版新報告／草案才批次採材料。結構柱、其他已採用家族與採用方案的未決造型保持；沒有唯一ID或用途未決就留證據，不整系統退役／批次reference清帳。報告失效就重取必要小報告，不能手改binding。

### C／D 草案預填、明確選用及轉入

```powershell
python scripts/review_proposals.py choices JOB --draft REPORT/decision-draft.json --output PREFILL
# 板底亦支援既有精確阻擋草案，直接指定原 underside-draft.json，無額外 assembly/spatial。
python scripts/review_proposals.py choices JOB --draft ORIGINAL_DRAFT --selections SELECT.json --output CHOSEN
python scripts/dwg_to_skp.py change-impact JOB --patch-json CHOSEN/choices.json --summary
python scripts/dwg_to_skp.py edit-decisions JOB --patch-json CHOSEN/choices.json --summary
```

第一步產出 `choices.json`、`selection-template.json`、`proposal-template.json`、`issues.json`。複製 selection-template 的當版 source_version／expected_decisions_file_sha256，填本案 reason／entries；source entry 範例如下：

```json
{"candidate_ref":{"kind":"columns","id":"EXACT_ID"},"selected":true,
 "decision":{"category":"column","footprint_confirmed":true,"primary_source_layer":"ACTUAL_LAYER","reason":"本案明確用途與輪廓確認依據"}}
```

範本不自動設 selected／footprint_confirmed／approved。只預填該 job 精確候選既有覆寫，以及全部來源唯一一致且角色吻合的有效高度／基底；不套 default／別案答案。既有有效值及其額外語意欄位保留。缺值列missing，多義／衝突列conflict，與既有值矛盾的輸入列existing_value_preserved，不覆寫。先看 issues 及原輪廓，再確認必要值；不支援成材的完整造型仍列selected_choices_incomplete，正式 edit 也會拒絕，不以reference清掉。

板底 entry 用原 `kind`／`id`，例如：

```json
{"kind":"projection","id":"EXACT_DRAFT_ENTRY","selected":true,
 "decision":{"roof_component_ids":[{"kind":"region","system_id":"EXACT_SYSTEM","component_id":"EXACT_REGION"}],"reason":"本案已確認的板底作用關係"}}
```

只有明確 typed region 唯一解析且底高一致，才預填該已知cap／region來源聯集；不同高差或未定owner列missing_or_height_conflict，不猜最近板／全案統一高度。來源仍須符合原region guard；需要較窄來源時可直接編修原正式choices再由edit guard核對。原 footprint 的outer／holes／parts不可改。partial_boundary_source仍須明確status／reason，不自行選reference。預填不是角色核定，修改後必要prepare/full／獨立重放保持；已核定job須另版。

### B 板域／孔洞／候選造型的提案呈現

```powershell
# typed輪廓：保留候選原來源與輪廓，不轉成材料。
python scripts/review_proposals.py present JOB --report REPORT --candidate-ref '{"kind":"columns","id":"EXACT_ID"}' --output FORM_VIEW
# 明確人工提出且已完整給定的 slabs.systems/extent/openings；不推導／補接外框。
python scripts/review_proposals.py present JOB --report REPORT --slabs-json SLAB_PROPOSAL.json --output SLAB_VIEW
# 任意明確提案輪廓：複製 proposal-template.json，填 entries，保留完整來源／版本欄位。
python scripts/review_proposals.py present JOB --report REPORT --proposal PROPOSAL.json --bounds XMIN YMIN XMAX YMAX --output LOCAL_VIEW
```

SLAB_PROPOSAL直接採既有`{systems:[...]}`（extent／openings footprint及source_entity_ids），不自行加樓層／孔位／厚度／接線。`PROPOSAL.entries[]`為`{label,footprint,source_entity_ids,reason}`，可附完整candidate_ref；有typed ref時幾何及來源必須逐欄等於該候選。無typed ref者明示人工提案，只檢查有效已知輪廓與本案來源，不宣稱已由圖面推導／唯一核定。unsupported/missing geometry明確停止，孔界不填平、parts不取第一片。

輸出 `evidence-map.svg/png/json`、`proposal.json`；原提案outer／holes／parts／來源原樣保存在proposal.json，顯示只作XY投影，SVG採evenodd孔界。圖面標示 **PROPOSAL ONLY／No approval or native QA**；來源版本、viewport及完整來源/typed refs在JSON，局部bounds之外的圖形不代表不存在。共用renderer圖例僅呈現證據樣式，不是材料採用／QA。板框不完整、造型用途未決、量測／接線／板作用判讀仍由本案處理，本範本不替代該部分15支個案腳本。

原資料／報告與runtime／必要artifact漂移仍拒絕；本範本不搬舊approval／receipt，不建新快取或調度服務。不以新小報告、繪圖及預填的wall時間承諾整案省分鐘。
## 多項決策與組裝後缺口

先執行 `triage JOB --output DIR` 或取得未篩選的 `source-report`。`batch-decide --plan` 與單一 `--action` 擇一，整批共用命令所指定的一份 `--triage` 或 `--from-report`。計畫可用操作清單或含 `reason` 與 `operations` 的物件。以下 ID 與圖層值須換成當版證據所見。

```json
{
  "reason": "已確認這批來源用途、洞口尺寸及材料優先序",
  "operations": [
    {"action": "dispose-blockers", "clusters": ["CL-BLOCK-EXAMPLE1"], "role": "reference"},
    {"action": "set-opening-height", "clusters": ["CL-BLOCK-EXAMPLE2"], "sill_mm": 900,
     "head_mm": 2100, "lintel_primary_source_layer": "已核對的宿主來源圖層"},
    {"action": "set-material-partition", "priority_categories": ["column", "structural_wall", "architectural_wall"]}
  ]
}
```

- `batch-decide JOB --triage DIR/triage.json --plan PLAN.json --dry-run --output-patch PATCH.json --summary` 匯出單一版本綁定補丁。用 `--apply` 或 `edit-decisions JOB --patch-json PATCH.json` 進入草稿稽核。相同編修只寫一次，互相衝突的編修會使整批停在寫入前。
- 來源報告模式以 `selector` 或操作欄位指定 `candidate_ids`、`layer`、`family`、`instance_path` 或毫米厚度範圍。使用精確 ID 或同質候選。各操作可補 `reason` 及 `source_basis`。
- `dispose-blockers` 只接受 `missing_or_invalid_category` 與 `unresolved_footprint` 的精確候選／置入來源 ID，需選 `reference` 或 `exclude` 並記理由。開口用途、待判輪廓及過梁歧義的阻擋群組列出 `linked_candidate_cluster_ids`。可直接使用可定位的阻擋群組 ID，批次只展開阻擋指到的候選。排除方案後，只有各擁有候選均有明確用途的專屬葉件繼承參考或排除。共用或獨立來源仍按原規則審查。
- 邊界證據、材料及過梁使用各自的來源。開口用途或高度操作的 `lintel_primary_source_layer` 須明示實際宿主圖層，組裝仍驗證宿主與過梁。
- `schema material_partition` 提供完整決策範例。優先序只能使用本次真人確認的材料類別與順序，並提供非空理由。分配僅作用於相同來源與相同 Z 區間，保留原材料聯集與孔洞。

```text
underside-project JOB --from-review JOB/review.json --group-ids COMPONENT_ID --target-slab-system SYSTEM --reason "已核對缺口及上方板底" --output-patch PATCH.json
```

也可指定本工作 `model.plan.json`、`.blocked-diagnostics` 或正式組裝後板底草案。命令核對當版綁定並讀取實際未覆蓋輪廓與上方板域。適用缺口涵蓋牆、柱、帷幕及過梁等既有組裝構件。缺口須明示 `--group-ids` 或 `--all-resolvable`，板底須明示 `--target-slab-system` 或 `--roof-component-ids`。不同底高或缺來源的缺口仍需更精確的選用。已有這份精確診斷時，可直接編修並執行受影響的驗證。

`DWG_SKP_TMP_DIR` 可指向工作區暫存，預設 Temp 不可寫時使用工作內 `.tmp`。整圖讀取編譯優先使用現行讀取器快取，預設 AppData 不可寫時轉工作內 `.reader-cache`。NuGet 與 .NET 未明設的暫存、套件、HTTP 快取及 CLI home 放在可寫的讀取器快取中。明示 `DWG_SKP_READER_CACHE` 和私有 authority 設定仍由操作者控制。
