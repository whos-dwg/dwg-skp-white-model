# 正式來源與前置檢查契約 v1

本契約身分為 `dwg-workflow-data-contract-v1`，實作於 `src/dwg_semantic/data_contract.py`。適用成對 initial／sync。Stage3 可測候選為 ADJ002-C01，repo runtime／依賴 pin 與候選同步；正式安裝未更新，仍待新的獨立驗收。下方 ADJ00201／02 的批次路徑與未傳播敘述為開發歷史；C01 使用 kit/public 說明與本份 bundled contract，不依賴那些工作目錄。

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

角色視圖僅抄錄既有 layer／object 決策與理由，不新增角色判定。重複 handle 的舊 object override 不套到多個實例，會標示被忽略的歧義。`representations[]` 直接帶出對應構件／邊界／開口的類型、實際上下界及相關關係，requested 尺寸不混作實際生成高度。

### 保存成果與覆蓋可信範圍

`evidence_basis.state` 為 current／stale／unverified／unavailable。保存成果的 current 指來源、完整 review input hashes、自身 review digest、model 檔案版本與 runtime 均匹配目前輸入，**不代表新算幾何、原生 QA 或新核定**。缺完整舊版本證據為 unverified；有失配為 stale；沒有 model.plan 為 unavailable。舊核定不改寫。

只有 current accounting 內存在有效的 source_length_mm／uncovered_length_mm 量測才列目前數字：未覆蓋為 0 且來源長度大於 0 是 complete；有正的未覆蓋長度是 partial；生產者確有零長度量測標為 not_lineal，不當成材料覆蓋完成。無記錄、沒有線性量測是 unknown；失配、重複記錄或無法解析對應為 unavailable。目前數字均為 null 時，不表示長度為零。舊 status、reason、geometry_validation 保存在 observed_record 供查閱，保留其有效性限制。

building 的開口與宿主保留 `opening_host`／`opening_cuts_host` 方向和既有 audit 位置；source／candidate／component／opening 使用不同型別。slab system、whole shell 與 construction cell／prism region 各有獨立節點。whole shell 的高度是 envelope，不能當成每個 region 的厚度；XY 投影不建立 region。`height_projection_region`／`height_cap_region` 只列既有投影／帽域引用，沒有域記錄時明示未解決，不假裝有實際板域。

沒有宿主、height bounds 或 actual audit 時回傳 unresolved，不推測補齊。正常查詢不呼叫來源辨識、模型 recipe 或 SDK；只有既有明示 `--diagnostic-base` 才可能計算，且仍受 whole-job 基本前置檢查約束。若當次診斷重新產生 classification，另存 queried-classification 以維持指標所指內容；不寫回 job。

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
