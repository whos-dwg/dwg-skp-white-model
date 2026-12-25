# 可重用來源圖層規則

來源規則庫保存工作室／建商的圖層命名、模式及已支援的符號慣例。每次新 DWG 都要明確選用 `organization/profile@version`；不由檔名、公司名稱或舊案猜選，不使用 `latest`。加入規則庫或選用規則只是判讀依據，不是本案核定。

固定白模規範仍由核心執行：整片等厚樓板、保持原外框與孔界、牆柱及全高帷幕到當地板底、整間樓梯含平台挖空、防火門／捲簾本體不建並保留洞口與門檻來源。來源規則無權覆寫這些規範。

## 管理與選用

安裝版使用同一入口；`<skill>` 表示本技能目錄，`<library>` 是自選的規則庫目錄。

```powershell
python <skill>/scripts/dwg_to_skp.py profiles add studio-plan-v1.json --library <library>
python <skill>/scripts/dwg_to_skp.py profiles list --library <library>
python <skill>/scripts/dwg_to_skp.py profiles list --library <library> --organization studio-a
python <skill>/scripts/dwg_to_skp.py profiles show studio-a/plan@1.0.0 --library <library>
python <skill>/scripts/dwg_to_skp.py inspect input.dwg --job <new-job> `
  --source-profile studio-a/plan@1.0.0 --profile-library <library> --unit mm
python <skill>/scripts/dwg_to_skp.py profiles verify-job <new-job>
```

開發 checkout 可用 `python tools/source_profiles.py ...` 管理規則，或設定 `PYTHONPATH=src` 後用 `python -m dwg_semantic.pipeline ...`。規則庫預設為 `$CODEX_HOME/dwg-source-profiles`（未設定 CODEX_HOME 時為 `~/.codex/dwg-source-profiles`）；`DWG_SKP_PROFILE_LIBRARY` 或 `--library`／`--profile-library` 可明確指定其他目錄。查詢不存在的規則庫會回傳空清單，不建立目錄。

`add` 對相同身分、版本及內容可重複執行。相同版本但不同內容會拒絕，修正時須增訂版本。`list` 可查到每個版本的完整 selector 與 SHA-256；`show` 顯示實際慣例。管理入口只讀寫 JSON，不連接 CAD／SKP。

## 規則格式

```json
{
  "schema": "dwg-source-profile-v1",
  "profile_id": "plan",
  "organization": {
    "id": "studio-a",
    "name": "已確認的工作室名稱",
    "kind": "studio"
  },
  "version": "1.0.0",
  "description": "已核對的平面命名慣例；仍需核對本次來源證據。",
  "layer_semantics": {
    "architectural_wall_add": ["glob:A-AW-*"],
    "structural_add": ["glob:A-RC-*"],
    "reference_add": ["glob:A-ANNO-*"]
  },
  "symbol_conventions": [
    {
      "id": "plan-door",
      "meaning": "door_opening",
      "layer_patterns": ["glob:A-DR-*"],
      "entity_types": ["INSERT", "BLOCK_REFERENCE", "LINE", "ARC", "LWPOLYLINE"]
    }
  ]
}
```

`organization.kind` 為 `studio`、`developer` 或 `other`。公司 ID、profile ID、版本只使用小寫英文、數字、點、底線、連字號；不可含路徑片段或使用保留檔名。身分由組織、profile、版本共同決定；不同組織可各自有 `plan@1.0.0`。

`layer_semantics` 支援 `architectural_wall`、`structural`、`wall_finish`、`opening`、`curtain`、`curtain_accessory`、`sanitary`、`reference`、`excluded_from_wall_recovery`、`fire_protection_ignored`。其中 `structural` 是結構線索，牆／柱仍按實際幾何判讀。欄位加 `_add` 會增補通用詞；未加時替換該類詞清單。一般 ASCII 詞按文字邊界匹配，中文按子字串匹配；`glob:` 明確使用不分大小寫的完整圖層模式。仍須檢查互相重疊的規則與來源證據。

新格式同時提供同類替換清單與 `_add` 時，一律先替換再增補，不依 JSON 欄位順序改變結果；符號慣例最後增補開口詞。舊格式保留原本合併行為。

符號目前只支援 `door_opening`、`window_opening`、`fire_protection_opening`，將已確認的圖層慣例加入開口判讀。`entity_types` 列實際可接受的來源類型：`LINE`、`LWPOLYLINE`、`POLYLINE`、`ARC`、`CIRCLE`、`INSERT`、`BLOCK_REFERENCE`、`SPLINE`、`ELLIPSE`。此欄不授權新幾何演算法，也不提供門高、洞寬、宿主或作用板；這些仍需本案證據。新增符號演算法須另實作並驗證，不以自由文字宣稱已支援。

所有層級採允許欄位清單。規則庫拒絕物件 handle、來源 ID、絕對輪廓／座標、標高、構件尺寸、model defaults、板系、孔洞／降板作用板、exact-ID 覆寫及核定紀錄；這些資料留在來源綁定的 `decisions.json`。不能把整份舊案 profile／decisions 改個公司名稱後加入規則庫。

## 首次 inspect 的固定資料

新工作會保存：

| 檔案 | 用途 |
|---|---|
| `rules.json` | 本案有效規則，供辨識與同步共用 |
| `rules.base.json` | 當時基礎規則快照 |
| `source-profile.json` | 明確選用的規則內容；無選用時不建立 |
| `rules-binding.json` | 選取模式、DWG 來源雜湊、基礎／有效規則雜湊及 profile 身分 |
| `job.json.rules_binding` | 綁定檔的 schema 與 SHA-256 固定值 |

新工作亦保存 `rules_binding_required: true`，防止部分檔案遺失時被當成舊案。選用來源規則時，`document.source_profile_binding` 保存相同的已驗證身分，供初次模型來源屬性使用。

規則／profile 雜湊採 UTF-8、排序鍵、無多餘空白的 canonical JSON SHA-256；拒絕重複 JSON 鍵與非有限數值。原本的 review／approval 仍另外綁定檔案位元組雜湊。每次讀取會驗證快照、身分、來源及規則重現結果，缺檔或不符即停止，不以目前規則庫補檔。檔案雜湊是可重現與一致性檢查，不是使用者的核定簽章。

既有工作不受規則庫新增、版本停用、路徑移動或當前預設規則更新影響。review／approve／build 都使用凍結資料。`revise` 保留同一來源規則快照並清空核定；需改用另一來源規則時，明確建立新的 inspect 工作與預覽，不直接改綁定或借用舊核定。

## 具體待確認內容

新格式的來源規則會在 `classification.json` 的 `audits.source_profile_review_requests` 記錄：

- `layer_not_in_selected_profile`：本次多出的圖層、建議用途及完整來源 ID。
- `ambiguous_layer_semantics`：同一圖層被不相容的規則同時命中。
- `parent_child_layer_conflict`：巢狀葉件的原圖層、父圖層、有效圖層、實例路徑及雙方用途。Layer 0 合法繼承有效圖層，不視為顯式子圖層衝突。
- `parent_layer_evidence_ambiguous`：不同來源出現同樣的父件 handle／路徑、用途又不相符，無法唯一對應。優先使用相符來源的父件；仍不唯一時列出候選，不跨來源猜選。
- `symbol_evidence_mismatch`：符號 ID、預期類型、實際物件類型及受影響來源 ID。

request ID 依問題證據產生，來源 ID 留在本案。review 將未解決內容列為 blocker。一般新圖層／符號可在本案 `layer_mapping` 或 exact-ID `object_overrides` 指定 `category` 與具體 `reason`；自動建議只有 category，不能代替確認原因。父子衝突須逐件 `object_overrides`，或沿用該 exact instance path 的 `recognition.system_decisions` 及原因；整層預設不能批次掩蓋巢狀衝突。這些只是待核定方案，仍須使用者對完整預覽的核定。

## 舊案與舊 --profile

- 舊工作沒有任何新綁定／快照時，`load_job_rules` 原樣讀其 `rules.json`；不合併新預設、不讀舊 profile 路徑、不查規則庫。缺 `rules.json` 會停止。`job_profile_binding` 回傳 `None`。
- 新工作未選 profile 也會固定基礎及有效規則；仍驗證綁定，`job_profile_binding` 回傳 `None`。
- 原有 `--profile path.json` 繼續支援舊規則合併（物件遞迴合併、清單替換、`_add` 增補）與明確的候選牆／開口高度；新建工作會把該檔快照固定，身分標記 `kind: legacy_file`、`version: unversioned-file`。不由目前外部檔案更新既有工作。
- 舊 case profile 的標高、逐圖層座標／輪廓確認及來源特有樓板系／孔洞／降板決策，只有其 `source_sha256` 與本次來源相符時才提出。未綁定或不同來源時保留 skipped 狀態，不能因圖層同名繼承。舊案已存的 `decisions.json` 不會因此被改寫。
- `--profile` 亦可直接指定新格式檔案；它採相同嚴格 schema、版本與雜湊驗證。不可同時指定 `--profile` 與 `--source-profile`。

## 共用 Python 接口

```python
from dwg_semantic.source_profiles import load_job_rules, job_profile_binding

rules = load_job_rules(job_path)             # dict；綁定不符 raise WorkflowError
identity = job_profile_binding(job_path)    # dict 或 None；亦先驗證全部快照
```

新格式 identity 含 `kind`、`selector`、`profile_id`、`organization`、`version`、`profile_sha256`、`selection_mode`、`effective_rules_sha256`、`binding_sha256`。舊指定檔的身分省略 organization／selector，使用檔案內容雜湊與 `unversioned-file`。兩個接口皆不依賴當前規則庫。

同步器應在規劃及套用邊界驗證，將有效規則與 profile 身分納入決策／增量索引與模型來源狀態；來源／決策／規則任一改變仍須按同步契約處理。其他建立工作修訂的入口應在複製既有 `rules.json`／`job.json` 時一併呼叫 `copy_job_rule_snapshots(parent, destination)`，不可遺失固定資料後改走 legacy。

合成範例位於 repository 的 `examples/source-profiles/`，包含同工作室的兩版命名與另一建商。它們不是實際公司的規則，不會自動加入使用者規則庫。
