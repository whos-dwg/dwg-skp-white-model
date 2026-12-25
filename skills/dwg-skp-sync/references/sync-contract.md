# 同步資料契約

## 動作前路徑判斷

兩個正式入口均提供 `preflight <job>`；日常先前檢，通過後才要求選取。例：

```powershell
python scripts/dwg_skp_sync.py preflight D:/Models/job-001 --task geometry-sync --scope selection
python scripts/dwg_skp_sync.py preflight D:/Models/job-001 --task repair-missing --source-entity-id source-bound-material-id
python scripts/dwg_to_skp.py preflight D:/Models/job-001 --task intent-revision
```

`geometry-sync` 比對同意圖的 CAD 幾何；`repair-missing` 先從既有 `source-report` 取得本次來源 ID，以可重複的 `--source-entity-id` 明示已採用配方材料範圍，缺 ID 時不要求真人選取，未採用來源直接轉修訂。參考改實體、新增採用或改用途均屬 `intent-revision`，回 `revise_review_approve`，不用先選 CAD，也不生成 live plan。正式 `plan --action add_missing` 同樣攜帶這些 ID；重 plan 前另核實際選取與明示範圍及已核定實體材料一致。 判讀修訂的既有可執行入口為初建 skill 的 `scripts/dwg_to_skp.py revise <job> --to <新job> --decisions-patch <來源／版本綁定修改.json>`，再 `review <新job>`、展示當版預覽並取得該 review 的真人核定；不覆寫原 job 或轉移舊核定。

預設用隨包 `ReadCadContext2026.ps1` 讀當前主文件的原生命名路徑、`BLOCKEDITOR`、`REFEDITNAME`、`ActiveSpace`、`CMDACTIVE`；不 SendCommand、不取頂點、不清 Pickfirst、不退出編輯。任務已知要操作放置圖塊或巢狀定義時，先帶 `--cad-scope placed-block|nested-definition`，前檢直接列出缺完整 instance_path／世界變換，不請真人選取。BEDIT 即使 ActiveSpace=1 也拒絕。未知欄位回需實讀哪些證據，不當成 false。通過支援路線後，局部 plan 才讀完整選取及每個 handle 的原生 owner；目前僅接受 owner=`*Model_Space` 的原生非 INSERT 物件（其世界實例路徑為空、owner 到世界為 identity）。定義 handle、重複 owner、INSERT 或巢狀實例缺完整世界變換時拒絕；handle 唯一與 WCS bbox 都不足。這是明示支援限制，沒有新增巢狀圖塊同步模式；可走正式來源 revise/review，不請真人重選相同無效路徑。

SKP 沿用 health 與新增窄 `inspect_white_model_context`，只讀 `model.guid/path/modified`、來源根既有綁定／完整 world_transform 與來源葉件編輯狀態；不遍歷 mesh。缺此能力回具體缺項及相容更新下一步；前檢不安裝或重啟。30 秒內 CAD／SKP／health 證據均需具時區。只有 `plan_allowed=true` 才取 Pickfirst；`--scope auto` 回可用範圍，真正空／非空選取後仍檢查相應能力，不擅自換模式。

`--current <明示指標> --scheme <方案> --intent <意圖>` 重用 G1 select-base，實際開啟模型綁定優先於 registry 較新版本。沒有指標仍核指定 job 的實際核定／來源／意圖，不掃歷史。舊案缺完整綁定、編輯或 owner 證據時明示缺項，既有歷史核定不自動改寫。

已命名但 modified=true 的模型可留在當前已綁 live 路徑，不代表允許覆寫／換模。未儲存模型不自動另開磁碟副本。`--scope saved-copy --confirmed-base <明確確認的基底檔>` 只在目前實讀模型 modified=false、path 與確認基底相同、來源／意圖及既有 delivery QA／檔案 SHA 相符時，提示另版 revise/review；本前檢不複製、開檔、生成或授權修訂。不同 GUID/path 或未儲存修改不能由舊磁碟交付代替。

已有正式實讀資料可用 `--cad-context-json`、`--skp-context-json`、`--bridge-health-json` 輸入；都是觀察，並非核定或收據。CAD context 格式：`observed_at_utc`、`document.path`、`context.{block_editor,refedit_name,active_space_code,command_active}`；選取後的 owner 讀取另有 `placement_read=true` 與完整 `placements:[{handle,owner_block,owner_id}]`。SKP 使用既有 snapshot 欄位加 `source_leaf_edit_open`；health 增 `observed_at_utc`。缺 owner 時正式 plan 才用相同窄 adapter 讀 owner，不讀新幾何。所有檔案必須來自實際讀取，不能手填或改時間冒充。

正式 `plan`（含共用 live 入口）會當次重做任務／編輯／來源綁定及能力前檢；`apply` 仍需另一份更新 Pickfirst／完整 CAD、當前 CAD 編輯／owner、實際 SKP 幾何與決策漂移檢查，再單 Undo。計畫來源另綁定本次 CAD context 的 observed_at_utc；apply context 必須嚴格晚於該時間與既有 sync_selection／sync_model 觀察時間的最大值。仍在30秒內的 plan 前 context 也拒絕重放。前檢不替代這些 guards，也不構成套用、核定或原生 QA。

## 共用核心與入口

唯一權威原始碼為 `src/dwg_semantic`。`tools/package_skill.py` 發布到 `dwg-layered-skp/scripts/runtime/dwg_semantic`；`dwg-skp-sync` 僅攜帶入口、相依清單與同步文件。新 `dwg_semantic.sync` CLI 呼叫 `live_workflow`，舊 `pipeline.live_repair_*` 是同一函式的相容匯入。幾何規劃、live CAD、牆系、SketchUp client 與世界座標讀回橋接均共用，不另寫幾何求解器。

`scripts/core-dependency.json` 採 `dwg-skp-sync-core-dependency-v1`，指定同層技能 `dwg-layered-skp`、`scripts/runtime-manifest.json` 原始檔SHA256、全部runtime與橋接器的逐檔SHA256。安裝與薄入口都先驗證，缺失／漂移時停止。共用 `.deps` 或 Python 環境提供 Shapely；`DWG_SKP_DEPENDENCIES` 可提供第三方依賴，不能替換已驗證的幾何核心。不依賴此專案的絕對路徑或歷史work。

開發發布：以 `tools/package_skill.py` 重新打包共用核心及同步相依清單；先用 `tools/install_skill.py --target <skills>/dwg-layered-skp --dry-run` 檢查，再正式安裝核心；接著以 `--skill dwg-skp-sync --target <skills>/dwg-skp-sync` 同樣先dry-run再安裝。安裝器備份既有技能、檢查確切目標與逐檔雜湊。維護發生在開發發布，日常同步不執行它。更新技能不會更新正在運作的SketchUp外掛；`status` 若版本不符需另外安排橋接維護，不在未儲存模型上自動重啟。

## 已發布輸入／輸出

### 大型請求與相容邊界

橋接器與 Python client 沿用 UTF-8 JSON-lines、協定 2.0 及完整原計畫，不壓縮、不刪來源或網格證據。
橋接器以 `health.max_request_bytes` 公告每個請求的上限，目前為 128 MiB（134,217,728 bytes）；
client 取公告值與本機 128 MiB 的較小值，在建立該操作連線前檢查完整序列化大小。
舊橋接器未公告時仍按原 32 MiB 判斷，小請求保持相容，大請求須先安排已授權的橋接維護，
不自行安裝、重啟或重送 apply。回應上限仍為原 32 MiB。

接收端超限在 JSON 解析與模型操作前拒絕，錯誤列出已收到 bytes、上限及階段。
若尚未取得 request ID，client 仍以識別不符拒絕，但會附上未採認的遠端錯誤供定位；
這不會把 nil／錯誤 ID 或錯誤回應當成成功。來源新鮮度、plan seal、完整來源／目標漂移與刪除、
資格及單次交易／回讀契約保持。版本或 runtime 身分變動後仍須正常重規劃；是否需新模型基準由原資格契約判定。

### 等待與結果未確認

正常 public apply 的通訊預設最多300秒；health及其他讀取預設15秒，連線與送出各最多15秒，
且都包含在各請求從連線開始的同一截止時間內。分段回應不會重設截止時間。
Python connection 的明示 `timeout` 為有限正秒數，覆蓋該呼叫的總通訊時間；在 public apply 傳入時同樣用於其 health 與 apply，
連線／送出的15秒上限仍保留。JSON序列化及本地前檢不計入通訊等待；不放寬來源新鮮度或其他guards。

失敗診斷包含 method、request_id、phase及 transmission。connect失敗代表該請求未送出；
sendall失敗可能已部分送出，receive失敗代表完整請求已送出，均不能據此判定模型沒變。
apply送出後若逾時、斷線、回應損壞／超限或識別不符，結果未確認，保留session並先讀真實狀態，不能自動重送或要求重啟。
正常workflow只在取得匹配ID且schema／plan SHA／action／status／verified均符合的收據後保存收據與發布索引；
不從snapshot合成原生收據。原生成功後索引或收據落盤失敗的既有診斷與不重送契約維持。

| 資料 | 權威與檢查 |
|---|---|
| 既有 `job/document.json` | immutable base；`intake.source_path/source_sha256/units/scale_to_mm/dependencies` 與模型根一致；每次plan/apply重新核對來源及參照檔案實際SHA256 |
| CAD Pickfirst JSON | 真實 `success/status/document/selection_source/selection_count/returned_count/truncated/context/objects/observed_at_utc`；完整物件handle、索引、圖層、原生geometry與WCS bbox；30秒新鮮度；不過濾原始快照 |
| `cad-wall-system-scope-v1` | 本次真實確認的user_scope_quote、wall_layer、preserve_openings、每個handle的roles及opening配對；詳見同步流程 |
| `dwg-skp-live-snapshot-v1` | 橋接器從目前模型實讀GUID/path、root payload／座標、容器、目標與非目標實體、受保護樓板及mesh簽章；一般模式只輸出局部完整網格 |
| `dwg-skp-live-repair-plan-v1` | 計畫本文涵蓋 model、source、targets、create、write_policy。發布與套用使用[單份 v2 信封](sync-contracts.md)，以 plan_sha256 綁定 body_json。 |
| `source.live_cad_revision` | 新CAD輪廓的獨立覆寫，含原生快照、幾何簽章、來源與被替換來源關係；不把新handle插入舊正規化document |
| `source.sync_selection` | 新同步入口的選取觀察證據；geometry_signature及完整selection_snapshot都納入plan雜湊；所有CAD驅動動作在套用前重讀完整選取，live revision另加原生幾何驗證 |
| `dwg-skp-local-query-v1` | 由同一CAD幾何核心產生世界XY範圍、完整來源識別碼、顯式目標與選取策略；橋接器以實際來源匹配、完整牆系、舊目標外框擴大查詢，不採最近距離猜測 |
| `local_read`／`model.local_read` | `dwg-skp-local-read-v1`：canonical query、伺服端擴大XY範圍、全域輕量inventory_sha256、實際納入entity_ids及protected_entity_ids；所有欄位納入plan canonical hash；套用前重新查詢與逐欄比較 |
| apply receipt | 共用橋接器回傳實際新增persistent IDs、Undo、驗證與未儲存狀態；CLI要求新的receipt路徑；提交後持久化失敗須報回結果，不能當未套用再重試 |

plan/apply不可把已錄製快照視為當前新鮮選取。核對雜湊只證明資料一致，真正的讀取仍由受控CAD／SketchUp工具完成。`remove_wrong` 使用當前SketchUp明選葉群組及簽章，不要求CAD選取。

## 局部讀取與漂移檢查

有 CAD 選取時，`plan` 預設呼叫窄介面 `inspect_white_model_local`；`health` 除既有協定2.0與固定規範版本外，必須宣告 `partial_snapshot_version: 1.0` 及該operation。缺能力時停止，不能自動回退全模型。`--full-model` 保留為局部計畫的舊版診斷；實際空選取的整模同步使用下節獨立完整證據。

每次查詢都重掃目前根與群組的輕量清單：persistent ID、父層、名稱、Tag、材質、鎖定／隱藏、世界變換、材料／受保護葉件的實際世界外框、definition GUID、子物件數與provenance hash。全域清單的簽章處理結構／版本漂移；不將definition GUID或modified布林值冒充完整面網格簽章。Group.bounds已含自身變換，僅再套父層世界變換；逆縮放葉件與旋轉容器也按實際世界範圍查詢。

範圍種子聯集包含CAD新輪廓、所有來源識別碼匹配（包括遠端同來源件，防止重複補建）、明選目標及完整來源牆系。橋接器先擴大到舊目標完整外框，再納入實際XY外框相交的修正構件與受保護樓板，跨全部Z高度以保留板底／開口依賴。大型樓板只作依賴，不以整片樓板外框擴大種子。遠端群組及參考線不作完整面網格讀取；所有真正相關構件都仍使用同一套世界座標mesh／材積驗證。

套用前重新從當前模型建立同一局部查詢、全域清單簽章、範圍與成員，以及實際局部mesh context。移入／新增／刪除、來源／Tag／變換或局部同外框幾何變動都會阻擋；新構件的所有mesh頂點與目標須在已證明範圍內，Python與Ruby雙邊檢查，避免小查詢漏掉鄰件。來源檔／參照SHA256及兩次新鮮CAD選取仍各自核對。通過後才開始同一筆Undo交易，回讀、失敗abort與不儲存政策維持原樣。

全域清單是輕量資訊，並非每個遠端面的逐點比對；完整幾何漂移檢查針對所有局部依賴。外部程式未提交交易、且遠端幾何在同一不相交外框內變動時，不能藉GUID宣稱已逐面證明遠端幾何不變；遠端幾何保持不相交就不影響本次寫入。一般來源葉件仍在編輯中時局部模式直接阻擋，請使用者退出；分類容器可保持編輯層級。依據：[definition GUID的更新時機](https://ruby.sketchup.com/Sketchup/ComponentDefinition.html#guid-instance_method)、[observer交易通知時機](https://ruby.sketchup.com/Sketchup/ModelObserver.html)、[instance bounds座標](https://ruby.sketchup.com/Sketchup/Drawingelement.html#bounds-instance_method)。本流程不自動關閉編輯狀態、不重啟目前模型。

`doctor.contract.snapshot_mode: local_geometry`、`inventory_mode: stateless_actual_bounds` 表示此發布能力。每份計畫／收據的 `read_stats` 揭露實際掃描群組、完整網格構件及參考件數，供檢查個案是否仍覆蓋很大範圍。來源或同牆系本身覆蓋整層時，安全閉包仍可能需要讀取很多構件；不以固定縮小範圍換取加速。

## 整模差異讀取

空選取路由與完整操作見 [整模同步](whole-model-sync.md)。`dwg-cad-model-snapshot-v1` 要求完整目前記憶體資料庫、同源path/fingerprint、完整native-extract計數、complete=true、truncated=false、Editor.SelectImplied數量0與30秒新鮮度。未完成讀取、未解參照、截斷或無法解析都阻擋，不能當作來源已刪除。

`model.global_read` 為 `dwg-skp-global-read-v1`，綁定完整模型（含參考邊與components）的實際幾何、變換與屬性清單SHA256。health須有whole_model_sync_version=1.0與inspect_white_model_global。計畫action=synchronize_model，差異為targets/create與必要create_containers；`source.sync_model`綁定完整CAD幾何簽章、圖面及讀取時間。套用前第二次完整CAD必須較新且內容相同，Ruby另驗證新鮮觀察摘要；SKP也完整重讀比對，之後才啟動單筆Undo。

無差異計畫status=up_to_date、targets/create均空，通過新鮮度與漂移檢查後回傳unchanged，不開交易、不新增Undo。未變構件不作metadata刷新；變更構件保存model_sync_source_state作下一次來源基線。原intake與來源檔案雜湊不被改寫。來源檔、新門窗缺淨空及樓板語意邊界仍見整模流程。

整模發布另需 `slab_sync_version: 1.0`。樓板在讀取時保留於 protected_entities，但只有 synchronize_model 的完整計畫可將來源綁定的板列為目標。`model_sync_slab_state` 保存可重建的原始來源設定與本次來源基線；孔洞／降板實際材料仍由模型面網格驗證。頂板更新後的實際候選板底供牆柱收高，兩者共用一筆交易。局部修補的分類範圍維持不含樓板。

正常初建的板件 category 保持 `slab`，父容器依原 writer 的 `slab_role` 分為 `floor_slab`／`overhead_slab`。
更新這類既有板時保留實讀父 ID；橋接器須確認同一來源模型根／manifest、根下的實際父容器、唯一原板目標、
相同板角色與系統，以及新舊來源綁定，才接受該角色容器。名稱相似、錯層、外來父、缺來源或偽造總成均不取得資格。
一般同類容器與原專屬總成契約保持；父身分／漂移、鎖定與mesh檢查仍在交易開始前，回讀再核原父內的實際葉件。

## 持久索引的後續掛鉤

目前不建立 `components.sqlite` 或持久網格快取，因此 `component_index: false` 仍屬實。初次建模未來可另輸出 `manifest.json`（來源與模型版本）、`components.sqlite`（來源對應、空間索引、幾何快取）、`relations.json`（牆系／開口／樓板依賴）及 `revisions.jsonl`（追加修訂）；這些不是本次局部讀取的前提。將來若採快取，仍須由來源／參照雜湊、模型GUID／root payload及實際修改狀態失效，並保留目前提交前的真實範圍查詢與局部mesh驗證。
