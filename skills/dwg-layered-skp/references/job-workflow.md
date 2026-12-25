# 初建與同步共用工作資料

此文件同時供 `dwg-layered-skp` 與 `dwg-skp-sync` 使用。共用核心保持單一來源；初建組裝、核定、存檔與同步的即時差異／交易流程各自執行。

## 共同讀取契約

`job_context.load_job_context` 唯讀載入既有 `document.json`、`decisions.json`、凍結 rules／profile、review 與 approval。輸出 `dwg-job-context-view-v1`，包含來源 intake、決策狀態、規則／決策及實際檔案雜湊。原檔與核定不因讀取而改寫。

- `draft`：有決策，尚無符合目前實際輸入的核定。
- `approved`：核定原話、review、本版輸入與雜湊一致。
- `absent`：舊案沒有決策；是否可同步仍由現有來源屬性與凍結規則契約決定。
- `applied_state: requires_fresh_native_observation`：工作檔不能自行證明實際套用狀態。同步繼續以當前 SKP 的實讀來源屬性核對；草稿不會代替已套用意圖。

單位、標高、作用板、主要 Tag、分類與來源角色沿用本案決策。此介面不增加物理預設、不按圖層名稱猜宿主，也不從目前 registry 補舊案規則。

## 現行基底選用

先讀專案明示 current／adopted 入口，再選用適用基底，之後才決定是否 inspect、提出尺寸或重算。
兩技能均提供唯讀入口，僅雜湊來源檔，不抽 CAD、不呼叫 SDK 或 bridge、不修改工作資料：

```powershell
python scripts/dwg_to_skp.py select-base D:/Incoming/architect.dwg --current D:/Models/current-bases.json --scheme confirmed-scheme --intent accepted-scope
python scripts/dwg_to_skp.py select-base D:/Incoming/architect.dwg --current D:/Models/current-bases.json --task rebuild
python scripts/dwg_skp_sync.py select-base D:/Incoming/architect.dwg --current D:/Models/current-bases.json --task live-sync --live-snapshot D:/Models/existing-native-snapshot.json
```

`--current` 預設為來源同層 `current-bases.json`；只讀該指標明列的 job，絕不掃歷史或以檔名、日期、mtime、件數推定採用。指標不存在／沒有本案適用項回 `new_case`，可走原 inspect；明示 current 失效、僅有被取代版本或有多個同等適用分支回 `blocked`，不得自動降級。分支衝突才按輸出的 scheme／intent 確認具體缺項，不重問有效同案參數。方案不符的候選不提供尺寸；同 source hash 也不能跨意圖採用。

來源版本指標是案例工作資料，格式為 `dwg-current-bases-v1`：

```json
{
  "schema": "dwg-current-bases-v1",
  "bindings": [{
    "id": "adopted-case-version",
    "job": "job-adopted",
    "state": "current",
    "scheme": "confirmed-scheme",
    "intent": "accepted-scope",
    "source_version_sha256": "from-diagnose-context",
    "review_sha256": "from-approved-review",
    "approval_sha256": "from-diagnose-context-file-hashes",
    "reason": "本案明示採用依據及其範圍",
    "accepted_corrections": ["本版已採用更正的案例說明"],
    "limitations": ["本案仍適用的限制"]
  }]
}
```

`job` 相對於指標目錄解析。`state` 僅 `current`／`superseded`；取代項可附 `superseded_by`。
指標依已確認的採用／取代關係維護，不因新檔案產生而自動更新。它不是新核定，也不能把工具推論寫成人類原話。
`diagnose <job>` 的既有 `context` 新增 `source_version_sha256` 及有效核定的 `review_sha256`；
`file_hashes["approval.json"]` 已提供實際核定檔雜湊。版本摘要綁定來源路徑／SHA、參照 path／SHA／status 及 units／input_units／scale_to_mm；參照順序不影響版本，讀取狀態與政策則有影響。
來源／角色／輪廓／高度／修補仍只存本案 `decisions.json`、`source-composites.json` 與已綁定配方；
`accepted_corrections` 只是導覽說明，真正可用性仍核實際輸入及核定。通用 skill 不內嵌案例 handle、座標或尺寸。

輸出 `dwg-base-selection-v1` 保留每筆 source／references／scheme／intent 匹配、不選理由、核定範圍、限制及 `reuse_level`：

| reuse_level | 可採用範圍與下一步 |
| -- | -- |
| delivered_artifact | 當版核定、delivery QA 及實際輸出雜湊均相符，僅沿用那份交付；不是新建模成功。 |
| recipe | 核定及完整輸入相符，從 `reuse_inputs` 指向的本案完整配方 revise，不只摘舊尺寸／部分輪廓。重算及新預覽仍重新審查／核定。交付缺檔或 QA 不符會明示原因，不能冒充成品可用。 |
| parsed_source | `--task reinterpret` 只重用來源解析；不沿用舊用途、尺寸或成品，更正另列 `prior_accepted_corrections` 供追溯。 |
| live_bound_intent | 僅定位到既有 snapshot 的實際開啟模型來源／決策／規則／profile 綁定，可優先於指標中較新版本；不換模、不套用。plan/apply 仍須當次 CAD／SKP 實讀及漂移檢查。 |
| none | 無適用項或衝突；依 `next_action` inspect 或解決明示缺項。 |

`--task rebuild` 最高只重用 recipe，執行本次新版本建模，不交回舊成品；`--task reinterpret` 最高只重用解析資料。
live-sync 必須有既有原生 snapshot 的 `root.source_manifest`／`root.decision_context`；舊版僅在 exact applied payload 可恢復完整綁定時可定位。僅相同 job 路徑、同 source SHA 或外部自稱已核定都不足。
選版不搬移／覆寫來源、不變更當前模型、不轉移舊 approval、不擴張歷史限制；記錄 QA 沿用不等於本輪新 SKP 實檔讀回或速度 PASS。

## 日常入口與就緒層級

先用現有正式入口取得資料，避免另寫讀取／交付腳本：

| 需要 | 入口及實際證據 |
| -- | -- |
| 找現行基底／可交付檔 | `select-base --summary` 核 source／intent／current／approval；`delivered_artifact` 另核 recorded QA 與 actual output bytes。檔案存在、輸入一致、核定有效與 QA 綁檔是不同條件；可靠 OS bytecopy 後仍核該身分，不按 mtime 採用。 |
| 核工作輸入／未決用途 | 兩技能的 `diagnose <job> --summary` 只讀 saved classification 與決策；回有界 source／version／approval state／issues／next_action，不寫 sidecar、不做辨識或幾何、不代表實檔 QA。完整 `diagnose` 保留 context file hashes。 |
| 查來源／局部證據與改草稿 | `source-report`、`edit-decisions --patch-json`、`decision-history`；已核定版本用 `revise`，只追加且保留原件用 `revise --additive-scope-json`。 |
| 完整審查後只改額外預覽 | `review-presentation --summary`；仍須當版認證及新預覽核定，additive 仍須完整 preservation review。 |
| 生成及交付結果 | `build --summary` 與既有 delivery QA；摘要不取代實檔保存／釋放重讀及必要影像。 |

`dwg_to_skp.py doctor --summary` 會真載入／初始化／結束既有 SDK；
`readiness.native.validation_scope=SDK_load_initialize_terminate_only` 不包含幾何 probe、Save 或 fresh-read。
同步 `doctor` 僅核本機依賴與宣告契約，不連線、不驗實際 bridge 能力。
兩者的 authority 狀態只核私有 key 可讀及長度，不代表 receipt／output 可寫，
`output_write_tested=false`、`modeling_ready=null` 明示尚未檢查的層級。

缺 key 時可明確執行初建入口 `prepare-authority --summary`，僅補缺的 private directory／key。
既有有效或無效 key 都不覆寫／輪替，不改 ACL、不重簽舊 review；權限或路徑錯先修正輸出的具體問題。
本次補建缺失 key 後仍須 `review <job> --force-full --summary` 建當版認證，不重簽舊 review。
既有 key 可讀僅代表 authority 可用；doctor／prepare-authority 不知道 job 的認證資格，
先用 `diagnose <job> --summary` 核輸入並沿用／檢查既有當版認證；合格呈現變更走 `review-presentation`。
只有認證缺失／失效或真實輸入漂移才需完整 review，不能讓舊 runtime 收據取得新資格。

尚不知道 job 時，同步入口 `status --context` 只呼叫既有 health／`inspect_white_model_context`，
讀 source_manifest／decision_context／root／model identity、modified 與 leaf edit 狀態，不遍歷 mesh。
這是 discovery，輸出 `plan_allowed=false`／`apply_allowed=false`；以綁定找 source／current／intent 後，
仍做當次 fresh preflight／plan／apply。缺 context capability 則明示停止及下一步：可從已知 source/job 查基底，
需要更新 bridge 時另依明確授權安排，不在日常流程自動安裝或重啟。單純 `status` 保持 health 行為。

## 初建：正式基底準備

```powershell
python scripts/dwg_to_skp.py prepare-base <job> --output <job>/prepared-building-base.plan.json
python scripts/dwg_to_skp.py review <job>
```

`prepare-base` 使用現有辨識、建模及幾何整理引擎，建立 RC 組裝／板底收高之前的基底。尺寸及分類必須已由本案決策提供；既有固定規範的暫時板底包絡仍來自實際 RC 決策，最終由正式 review 做當地板底驗證。無尺寸或未解來源仍阻擋，不寫入可送審基底。

成功輸出 `ready_for_review`，不核定、不寫 SKP。正式 review 先獨立重跑同一來源／決策配方，比對基底、衍生高度與分類範圍；之後完全相同的本機已驗證計算可依下述收據重用，再執行 RC、收高、來源完整性及原生預檢。衍生規則的數值是配方結果，不冒稱使用者逐件指定。

已核定工作須先 `revise`；輸出拒絕覆寫。由此組裝器產生的基底，在新修訂按本版條件重新準備，舊基底與核定留在原工作中。

### 顯式來源補充輪廓

必要時指定 `--composites-json <file>`，格式如下。這是本案候選資料，幾何推導與建築用途仍需依據及核定。

```json
{
  "schema": "dwg-source-composites-v1",
  "source_sha256": "actual-source-hash",
  "components": [{
    "id": "job-local-unique-candidate-id",
    "category": "architectural_wall",
    "source_entity_ids": ["exact-placed-source-id"],
    "source_layer": "actual-source-layer",
    "footprint": {"outer": [[0,0],[1000,0],[1000,150],[0,150]], "holes": []},
    "reason": "本案源線與輪廓推導依據"
  }]
}
```

可提供 `source_layers`、`semantic_subrole`。高度、基底、主要 Tag 與輪廓確認仍在 `decisions.object_overrides[candidate_id]`／本案圖層決策內；不由此輪廓檔夾帶。來源 ID 必須存在且不重複，分類限已支援的建築材料；幾何須有效，其他特殊構造仍按原支援能力處理。

成功準備後保存為 job 的 `source-composites.json`，每次辨識刷新再接回候選，並納入 review／approval／build 輸入雜湊。正式核心不新增案例 handle、絕對座標、容差或來源圖層特例。

## 兩技能的輕量診斷

### 只新增補件的另版修訂

`revise <adopted-job> --to <new-job> --decisions-patch <patch> --additive-scope-json <scope>`
沿用同一來源／已採用配方，新意圖仍走當版 review、預覽與真人核定。scope 是本案範圍，
不是核定文件；`additive_revision` 是 revise 產生的保護綁定，不能由 edit-decisions 手填。
scope 的必要欄位：

```json
{
  "schema": "dwg-additive-revision-v1",
  "current": "absolute/path/current-bases.json",
  "scheme": "explicit-adopted-scheme", "intent": "explicit-adopted-intent",
  "confirmed_base": "absolute/path/adopted.skp",
  "reason": "本案只追加材料的範圍與依據",
  "protected_component_ids": ["every-original-solid-and-reference-leaf-id"],
  "material_scope": {
    "protected_candidate_ids": ["every-original-material-candidate-id"],
    "added_candidate_ids": ["exact-new-material-candidate-id"],
    "relations": [{"protected_candidate_id": "exact-original-material-candidate-id",
      "added_candidate_id": "exact-new-material-candidate-id", "reason": "本案原材優先承接的已確認關係"}]
  }
}
```

G1 必須唯一選到該 job 的有效交付／QA；G2 saved-copy 前檢實讀目前模型 path、modified=false、
來源／意圖與根座標。缺基底、未儲存修改、來源／配方／QA／實檔漂移都先拒絕，不切換模型。
新增候選與保護集合須精確且互斥。`material_partition` 仍需明示 enabled、完整 priority_categories
及 reason；每個正交集另需 exact 原件／新候選關係。新 ID 較早或類別優先較高都不改原件，
微小正交集也實際裁新增材料；交集來源覆蓋放 root audit，不反向寫入舊件來源。

支援實讀的 root→category／assembly container→leaf 平坦組織；原 root／父容器 identity、
Tag、原件完整 provenance、原 approval 屬性、實際面環／孔環、線段端點、anchor 點及 transform
逐項保存。參考幾何限現有 writer 的直線邊／metadata anchor；曲線、巢狀實例、容器變換、
額外圖像／文字／尺寸／剖面／導線等明確拒絕，不靜默扁平。原件重分件、收高、來源家族
或父組織需要改動時走完整意圖修訂。現有獨立 recipe replay、union／孔洞／Z、overlap、
新件封閉性及原生 QA 都保留；交付以讀取的基底副本追加，不 clear／重寫受保護舊葉件。
這不是對目前開啟模型的 live apply，也不覆寫原 SKP。

### 正式來源報告與草稿編修

`source-report <job> --output <不存在的資料夾>` 同時提供來源清單／註記、候選及來源餘段。
`--source-id`、`--candidate-id`、`--layer` 可重複，未知完整 ID 會拒絕。預設候選來自現存
辨識，明列仍須目前審查；`--diagnostic-base` 以本案決策更新辨識、驗證固定規範並計算
診斷基底及板域，保留每筆問題。診斷輪廓不是可信基底、不能 approve 或直接 build。

候選是異質集合，不保證每筆都有共同的 `id`。例如帷幕 hatch profile 使用 `system_id`／
`loop_index` 及原生來源欄位；`--candidate-id` 只匹配原生有 `id` 的種類，不合成識別碼。
下述 typed issues 的一致索引不代表 candidates 也有相同 schema。

三類 selector 對同一候選分別匹配後取 AND；同類的重複值取 OR。`--source-id` 使用
`source_entity_ids`，`--candidate-id` 使用原生 `id`。`--layer` 優先使用有效的
`source_layers`／`source_layer`；沒有有效直接欄位時，從既有來源索引按完整
`source_entity_ids` 回查圖層，不因 profile 缺 layer 或 id 欄位漏列。多個可確認來源圖層
取 OR；同一完整來源 ID 對應互相衝突的圖層、來源參照未知／缺失或無法取得有效圖層時，
相關候選的 layer 查詢以 `WorkflowError` 明列「候選圖層無法判定」，不寫可誤認完整的新報告。
已被其他 selector 排除的候選不參與這項回查；無 selector 時保留原生異質內容與欄位。

例如同一候選綁定來源 `source:a`（Layer A）與 `source:b`（Layer B），
`source-report <job> --output <new> --source-id source:a --layer "Layer B"` 可選到該候選：
source 與 layer 各自對同一候選成立，並不要求兩條件由同一來源實體提供。
`sources.json` 的原生來源列仍各自套用 source 與 layer 條件，與候選範圍分開解讀。
未知完整 source／candidate ID 及既有 output 仍拒絕，不退回全量；查詢不修改 job 輸入／
`decisions.json`，既有獨立 performance 觀測 sidecar 不屬於輸入修改。

輸出 `source-report.json` 為索引與輸入雜湊。`sources.json` 保留來源識別與註記，未篩選時
以 SHA-256 綁定工作目錄的 `document.json`。若需直接攜帶原生來源列，可加 `--include-sources`。
`candidates.json` 保留完整候選及用途種類；`remainders.json` 保存實測未覆蓋線域、
沿已辨識帷幕空腔邊的長度與其餘長度。沒有「小於固定長度即參考」的規則，不修改來源、
孔界或用途。已確認的作用板、宿主及物理值仍來自本案決策。輸出後重新核對輸入與來源。

`issues.json`／`issue_records` 是具 `index`、`code` 的一致物件清單；保留 `raw_issues`
供追溯，不要求呼叫者重新處理舊 `review.json.blockers` 的字串／物件混合格式。
未要求診斷組裝時明列使用既有 review 的問題，並非重驗目前決策；有診斷組裝時列當次問題。
`--summary` 的 `issue_groups` 提供各 code／field 數量及影響來源、構件數，不重印完整 ID 清單。

未核定草稿可用 `edit-decisions <job> --patch-json <file>`，沿用下述
`dwg-job-decision-patch-v1`；來源及舊決策檔 SHA 必須相符，衍生高度欄位禁止手填。
命令保存修改收據於 `decision-edits/`，不自行核定，不跑幾何。已核定工作使用 revise。

`review-presentation <job>` 只綁定額外的 `presentation-files.json` 圖文。原正式審查、
來源／規則／模型／決策與 runtime 必須和本機真實完成的完整審查一致；本機驗證收據
以工作包外的隨機金鑰驗證，外來 JSON 自稱有效或複製核定不足以啟用。沒有收據或金鑰
即回完整 review。此入口零辨識、零幾何重放、零 SDK probe；保留來源新鮮度及結束時漂移
檢查，產生新 review SHA，仍需目前版本真人核定。正式 review 圖文變動不走此路徑。
純預覽路徑只允許額外的視覺／文字展示檔更新；已綁定 JSON／CSV 等結構化來源證據
仍須保持原位元組，新增結構化證據需完整 review，不用副檔案包裝規避來源檢查。

認證金鑰預設位於使用者私有持久 state：Windows 為 `%LOCALAPPDATA%/dwg-skp/validation-authority`，
不隨 TEMP 或工作包移動；非 Windows 使用 `XDG_STATE_HOME` 或 `~/.local/state`。
可明設絕對私有 `DWG_SKP_AUTHORITY_DIR`，不得放進 job、打包或提交 key。
`--summary` 的 `validation_receipt` 與 change-impact 的 `authentication` 分別顯示當版認證與重用起點狀態，
可區分缺 record、缺 key／讀寫失敗、內容不符與 MAC 不符；先處理所列原因，再依 `next_action` 完整驗證，
不重新簽署舊 review、不反覆重試純呈現。runtime 更新後第一次完整 review 仍是必要工作。
只新增補件的 additive job 保留完整 preservation review 限制，`review-presentation` 會明確拒絕。

完整 review 也只重用來源、分類、決策、runtime 與基底完全相同且已獨立重放的基底證明；
RC 整合、整體候選與原生檢查仍照受影響範圍驗證。收據不等於核定，不替代實檔 QA。
`--summary` 保留完整檔案，只減少命令標準輸出的重複資料；原監測事件持續保存。

### 來源候選與結構化修訂

`evidence-proposals <job>` 唯讀列出多來源候選的主要 Tag 支撐長度與來源未覆蓋餘段。需要接點或微斜端面推導時，另外明示本案 `--maximum-junction-extension-mm`／`--maximum-host-deviation-mm`；兩者沒有跨案件固定修補值。候選保留原材料、增加面積、來源延伸長度或端面偏差，仍須確認用途、宿主及主要圖層，不能直接冒充來源原線或已核定修補。此入口只支援實際共面線網；複雜或證據不足的 L／T 接點仍待解。

`recognition.source_network.opening_host_alignment_overrides` 可按完整開口候選 ID 保存 `{tolerance_mm, reason}`，只作用該開口；不存在的候選 ID 會拒絕，不能用全域放寬取代局部量測。

最後的實際門肢承接驗證沿用同筆來源綁定容差，仍核對原宿主、淨空與實際接觸長度。候選 ID、理由或有限正數不符即拒絕；其他開口保留原容差，不借用這筆設定。

`revise <job> --to <new-job> --decisions-patch <file>` 在重建基底之前套用結構化修改。格式為 `dwg-job-decision-patch-v1`，含 `source_sha256`、`expected_decisions_file_sha256`、非空 `reason` 及 `edits`。每筆 `{op: set|remove, path: [欄位名或清單索引,...], value: ...}`；來源 ID 含斜線時仍是一個完整 path 元素。來源及舊版決策雜湊必須相符，衍生高度規則不得手填。輸入與凍結規則先複製到獨立暫存並核對來源版本，再發布新工作目錄、準備基底及 review；不複製 approval、不覆寫舊版本。`decision-edit.json` 納入本版核定綁定。檢查失敗保留新工作或暫存以供診斷，不偽裝完成。

`source_symbol_dispositions` 反查已辨識的有界樓板符號是否有來源綁定的實際扣洞，或明確單件不留洞決策；整層 reference 不足以略過。局部閉合區查找另沿實際來源線、實際 Z 平面執行，查找用包圍範圍不會當成孔界。此檢查仍只涵蓋已支援並辨識的符號形式，不宣稱可辨識任意 CAD 圖例；作用板仍由本案指定。

局部叉號反查保留兩個來源角色視圖：完整邊界，及牆／柱／門窗等已確認材料界。投影類分割線不得令跨格叉號消失；第二視圖仍須唯一完整原線閉合區，保存略過的內部分割來源與既有辨識精度造成的實測位移，不補 bbox／凸包或新增閉合線。強叉號若仍無唯一區界，保留 `source_symbol_review_requests`，正式樓板檢查要求明確來源綁定的扣洞或單件不留洞決策；整層參考不能消除此待解。高度投影的分區重疊以實際交集檢查，避免大面積加減的浮點誤差冒充重疊；不放寬既有實體重疊容差。

初建：`dwg_to_skp.py diagnose <job>`；同步：`dwg_skp_sync.py diagnose <job>`。

診斷讀取工作輸入、來源新鮮度及既有 review，列出輸入漂移與問題群；保留逐筆問題及索引。群組表示相同問題類型，不宣稱已證明共同根因。不重跑幾何、不連線 CAD／SKP、不核定、不套用、不改工作檔。`inputs_consistent` 僅表示本次可檢查的工作輸入一致，並非已通過幾何、支援範圍或實檔驗證。

## 計時與重用證據

初建 inspect／review／prepare-base／build，以及同步局部 plan／整模 plan／apply，在工作或操作輸出旁的 `performance/<operation-id>.json` 留下獨立紀錄。每次紀錄操作、結果、階段深度、耗時與未歸類部分。巢狀階段不重複加總；inspect 內的 review 另以 parent_operation_id 連結，兩個操作總時間不可相加。

這是命令函式內部耗時，不是端到端建模時間、使用者等待或純 LLM 時間。工作外的觀察與等待須另有時間線，不能以剩餘秒數冒充。

批次驗收可用 `monitor begin <events-dir> --case <name> --category manual|checking|execution|user_wait|other --label <activity>` 與 `monitor end <events-dir> <span-id>` 記錄外部活動，再用 `monitor summary <events-dir>` 彙整。manual 是明確標記的人工式判讀／編修區間，`operator` 分 agent／user／tool；未觀察的人類工時及純 LLM 時間不推算。缺少結束事件保留 incomplete，不以當前時間補結束。

執行正式命令時設定 `DWG_SKP_MONITOR_DIR`、`DWG_SKP_MONITOR_CASE`，可加 `DWG_SKP_MONITOR_REASON` 註明重跑原因；最外層命令自動記錄每次嘗試，內部 review 不重算成另一輪。summary 按操作列執行次數、首次後的重跑次數與失敗／阻擋，保留每次原因。耗時以不重疊區間彙整；命令中的檢查另列 inclusive 檢查時間，不能與命令時間相加。使用者等待只扣除沒有其他活動重疊的部分，未記錄區間明列未歸類。觀測寫入失敗只警告並保留紀錄缺口，不觸發建模或同步重試。

既有 `review-performance.json` 保留逐階段重用／重算與理由。找不到精確 runtime＋輸入 key 表示沒有可用的精確記錄，不推斷究竟是冷入口、版本變更或清理。同步仍沿用目前構件索引的失效原因與實際完整／局部讀取契約；持久快取不代替幾何實讀。

## 門窗高度來源綁定

本案可設定 `opening_annotation_bindings`，schema 為 `dwg-opening-height-bindings-v1`。它擴充既有型別化註記機制，不改 AFF／FFL／RC 板底的意義。舊案沒有此設定時沿用原行為。

`conventions` 每筆有唯一 `id`、完整匹配的 `pattern`（具名 `value` capture）、`meaning`（`clear_height`／`sill_above_floor`／`head_above_floor`），及明示 `unit` 或來源的具名 `unit` capture。`value_scale` 是已宣告編碼語法的比例，不代表通用門高；若有 `width` capture，須明示 `width_scale_mm`。不從編碼尾碼猜物理意義，不以 CAD XY 單位替代文字單位。

`bindings` 每筆有唯一 `id`、完整 `annotation_source_id`、`convention_id`、`target_ids`、本案已確認的 `reference_z_mm`、`policy`（`follow_source` 或 `confirmed_override`），以及有理由的 `relation`。關係支援 `explicit_source_scope`、`leader_attachment`、`measured_width_and_scope`。共同註記可以明確綁定多個目標。

幾何候選需本案 `proposal_settings` 的 `maximum_distance_mm`、`maximum_width_error_mm`、`minimum_score_margin_mm`；僅寬度與唯一作用範圍同時成立才提出候選，距離本身不授權綁定。引線須指向唯一候選。`evidence-proposals` 顯示此資料，仍須寫入本案決策才能採用。

寬度比對以完整淨空 `width_basis: clearance` 為預設；只有來源慣例明示時才用 `assembly_axis` 或 `leaf_span`。門扇／軸線可能比完整開口窄，不能默默代替洞寬。候選保留採用基準與實際量測值。

涵蓋已辨識門窗組及有可確認來源輪廓的原始開口。`opening_height_binding_audit` 逐目標列來源綁定、本案明示值及待解項；存在適用但未綁定的候選、缺 token／單位／基準或多解時阻擋，不用預設值掩蓋。原始文字、實例、來源解釋、採用範圍與覆寫政策保存於開口及相關材料的 provenance。已解析的欄位不代表抽取器已涵蓋任意 CAD 註記，抽取 coverage 另列。

## 局部拓撲證據

`evidence-proposals --maximum-junction-extension-mm <本案範圍>` 另列 `local_topology`：直線來源的 L／T 材料連續候選、原線共面性、退化／不支援來源、材料增減、量測與孔洞衝突。曲線不以取樣弦線冒充直線接點。候選按原界與局部材料支持生成，不直接改模型。

來源 composite 可保存 `topology_evidence`，必須與完整來源 ID 及候選輪廓一致。每次組裝重新驗證原線與材料／開口條件；無法重現時阻擋。原始來源、樓板外框與既有孔界不動，材料只取尚未覆蓋的候選部分。原證據條件變更須重新判讀，不重放舊補丁。

同一入口的 `endpoint_adoptions` 只對矩形牆的短端，尋找共面、同寬、正交位移且位於本案延伸範圍內的原生封閉線。提案記錄原輪廓、增加材料、替代輪廓、實測位移、精度位移及完整來源簽章。採用時在該候選 object override 的 `endpoint_evidence` 保存證據，`footprint` 必須一致；侵入既有門窗或孔洞即拒絕。這項能力不補任意開放線網、曲線或缺少原生端線的牆端。

## 無效重跑防止

來源搜尋尺度依本案證據凍結。`rules.opening.maximum_component_extent_mm`（預設12000mm）
同時供獨立與耦合門組辨識；本案可用 `recognition.settings.maximum_opening_component_extent_mm`
明示覆寫。`maximum_swing_edge_offset_mm`（預設100mm）是門弧／葉片的候選匹配上限，仍受
原5%半徑相對條件約束，不是可填補的宿主誤差。這些設定不改單位、不改來源點，不放寬材料、
有限承接或最終洞口QA；組裝提案、局部相依與同步從同一來源設定合併器取得參數。

`prepare-base`／`review` 只重用「相同 runtime、輸入與參數且已阻擋」的診斷；回傳 `run_guard.action: reused_blocked_diagnostic`、原診斷時間與 `native_validation_performed: false`，不冒充新預檢。重用前仍核對來源新鮮度，成功結果照常執行現有驗證。`.blocked-diagnostics` 是可丟棄觀測資料，不是核定。

輸入／相關高度或拓撲決策改變會失效；必要重現可用 `--rerun-reason` 記錄理由。缺輸入先停止；同一工作同操作仍在執行時不重複啟動。輔助步驟須先驗證語法與輸入，再以其實際退出狀態控制相依步驟。守門紀錄不重試原生寫入。

同步規劃仍實讀當前 CAD／SKP，apply 不使用這個診斷重用器；結果不明或提交後收據／索引失敗維持停止，不自動再次套用。

## 發布與相容性

先在權威 `src/dwg_semantic` 修改並驗證，再由 `tools/package_skill.py` 同時產生初建 runtime 與同步相依清單。保持單一核心，兩個發布入口配對驗證。資料／來源／幾何簽章、舊案核定、局部範圍、新鮮度、未變件保留、單筆 Undo 與回滾仍按原契約執行。


### 先完成決策的修訂草稿

一般配方工作可用`revise JOB --to NEWJOB --draft-only --patch-json CHOICES`（`--patch-json`為`--decisions-patch`別名）。只發布未核定的新輸入版本、原編修audit及明確下一步，移除衍生高度；不複製舊approval、review、plan、prepared base、cache或receipt，不自動prepare/review。不能與force-full、additive scope或已有base-model／opening-base快照修訂合用；這些保護路徑沿原完整契約。原job不變，資料齊全後在新job用正式prepare-base／review取得當版結果與必要認證。

先`change-impact JOB --patch-json CHOICES`查看實際變動path及階段影響。非衍生決策改變會使組裝配方所綁prepared base失效；來源／分類／規則／runtime／geometry／QA漂移也仍由原guards檢查。首次`record_missing`只是尚無合格receipt，不能替舊base／plan補簽。未提供patch的draft-only也不取得資格。

`prepare-base JOB --output NEWJOB/prepared-building-base.plan.json`仍需明確output，job根檔名固定、既存base不可覆寫；`--rerun-reason`僅記重算理由。固定規範先展開必要樓板packet，實際基底的板底缺口／partial來源未解時不發布可信base；metadata問題先擋，空間問題誠實計必要2D。板底草案、parts輪廓及來源角色欄位見[共用資料契約](workflow-data-contract-v1.md#板底與部分板界來源的前置診斷)。

## 兩輪快速建模

第一輪用 `inspect` 及 `triage --include-underside` 一次盤點候選角色、作用板、樓梯孔界及缺少尺寸。以 `triage.md` 為提問起點，對照局部來源圖與未覆蓋範圍。收到確認後，用 `batch-decide`、`underside-project` 與 `schema` 轉入正式決策。一次套用會更新來源版本綁定中的決策檔 SHA，下一次選群組前請重取盤點。[命令與欄位](contracts-and-schemas.md#快速決策命令)

第二輪用 `prepare-base` 及 `review` 建立實際候選，提交當版核定預覽。遇到組裝後板底缺口，可將 prepare-base 傳回的當版草案直接交 `underside-project --underside-draft`，再完成需要的基底與完整審查。取得真人當版核定後才 `approve`、`build` 和實際 SKP 重讀驗收。
