# Whole-model delta sync

DWG 磁碟雜湊與 SKP 基準相同時，須取得完整 Pickfirst 快照證明實際空選取才進入整模。`EMPTY_SELECTION`、count/returned_count 為 0、objects 為空、truncated 為 false、同一來源路徑及 30 秒新鮮度均須成立。有選取走局部模式。

DWG 已存檔且雜湊異於目前 SKP 根基準時，`--mode auto` 與 `--mode model` 完整掃描，包括未選取的構件。`--mode selection` 會阻擋。前檢若回傳 `saved_source_pending: true`，`plan` 可省略 `--selection-json`，由完整 CAD 讀取確認資料及 Pickfirst 狀態。整模比對驗證 FingerprintGuid，舊案使用來源路徑、原圖層基準及單位驗證。來源或 XREF 缺失、XREF 漂移與未支援的結構性變更會要求 revise 或重新審查。

## 規劃與套用

```powershell
python scripts/dwg_skp_sync.py plan D:/Models/job-001 `
  --selection-json D:/Models/op-001/actual-empty-selection.json `
  --output D:/Models/op-001/plan.json
```

預設 `--mode auto`。完整讀取目前 AutoCAD 的記憶體資料庫，包含未儲存修改、定義與放置實例，不使用舊正規化文件冒充現況；不全選、不儲存、不重載參照。隨包 .NET 唯讀器使用已安裝 AutoCAD 2026／.NET 10 SDK離線編譯，來源與組件雜湊固定快取，不改 SECURELOAD、TrustedPaths 或執行原則。缺環境就停止。

SketchUp 使用 `inspect_white_model_global`，health須有 `whole_model_sync_version: 1.0` 及 `slab_sync_version: 1.0`。完整讀取實體與樓板mesh；對模型內全部群組、components、面、邊、參考線、變換與屬性另作完整簽章，供提交前偵測整模漂移。計畫的 `action: synchronize_model`、`snapshot_mode: whole_model`、`difference_summary` 分別列出替換／刪除目標、新建件及未變件數。詳細來源家族與未變件ID保存在計畫內。

有差異只刪除 `targets`、建立 `create`，需要的新分類容器在同一筆交易內建立。`source.saved_source_advance` 綁定 SKP 舊基準、磁碟新雜湊及 CAD GUID。更新交易同時寫入 SKP 根屬性 `active_source_sha256`、`active_source_version_guid` 和 journal，幾何與基準隨 Undo 一起回復。只有 DWG 重存時，仍以單筆交易推進基準。`up_to_date` 代表幾何與基準皆相符，回傳 `unchanged`。

套用前再次完整讀取目前 CAD，另存新檔，必須晚於規劃讀取且在30秒內：

```powershell
python scripts/dwg_skp_sync.py cad-read D:/Models/job-001 `
  --output D:/Models/op-001/cad-before-apply.json
python scripts/dwg_skp_sync.py apply D:/Models/op-001/plan.json `
  --confirm-sha256 <plan_sha256> --receipt D:/Models/op-001/receipt.json `
  --current-cad-model-json D:/Models/op-001/cad-before-apply.json
```

第二次完整 CAD 內容、圖面身分與路徑須相同。存檔推進時比對範圍固定為完整資料庫，兩次讀取均可有選取。SKP 重新完整讀取，模型身分、根、來源、容器、幾何與屬性須與計畫相符。Python 與 Ruby 核對磁碟 DWG 和 XREF 雜湊，Ruby 另驗證 SKP 根的有效舊基準。任一漂移須重新規劃。驗證通過後執行單筆 Undo 交易，失敗則整筆 abort。

## 構件與語意邊界

- 依唯一來源實例ID／唯一handle追溯已有牆、柱、帷幕、配件；不用最近距離。完整CAD缺少已綁定的來源才可刪除其模型件；空／截斷讀取不能作刪除依據。
- 原生封閉材料輪廓／封閉線網才可補建。新內圈須證明同一來源實例、同圖層、同Z並唯一位於牆外圈內，作空腔處理。無唯一分類或高度證據、非共面、碰撞、來源歧義會停止整筆計畫。
- 固定規範按同步完成後的實際板底求高；頂板變更與受影響牆柱、全高帷幕同一筆提交。既有可追溯門洞、過梁、窗台垂直淨空保持。已綁定封閉開口來源可更新平面尺寸並沿用已證明淨空。新門窗或模糊側界／符號須以局部開口／牆系流程確認，不猜新淨高。
- 整片樓板支援規則見下節。樓梯、設備、未綁定註記與CAD參考線不改寫。其他受保護構件來源變更會停止；參考來源另計 `reference_only_source_count`，不宣稱已更新參考圖面。
- `document.json` 保留核定來源及構件 ID 基準。未儲存 CAD 改動記在新構件的 `model_sync_source_state`。同步每次從 SKP 根讀取有效雜湊，缺少 `active_source_sha256` 時沿用 `source_manifest.source_sha256`。

整模模式需要完整掃描，因此保留有選取時的局部加速。它是既有來源白模的差異同步，不是整棟重建，也不是雙向CAD編輯。

## 整片樓板、孔洞與降板

已有來源綁定的 `floor_slab`／`overhead_slab` 按原建模的整片 recipe 更新外框、孔洞及降板區界。來源幾何 Z 的差值保持既有模型標高偏移；已明確綁定的 AFF 註記沿用既有數值解析。不能以2D線的零Z猜頂板高度，不能用外接框、舊網格或最近樓層推導新決策。

變更樓板必須能重建為 `whole_uniform_thickness` 單一閉合殼，保留原來源厚度（通常200 mm）、孔洞穿透、降板與階差側壁；沿用同一樓板引擎的材料差集及名義等厚檢查。對比使用實際回讀三角網格各Z區間的材料，而非僅比材積或屬性。候選網格、完整邊界面與材料 cells 必須一致；原生面朝向、材積、座標及來源屬性回讀通過才提交。

新增板可使用既有 `decisions.json` 的明確來源綁定系統；新畫的平板只在同來源圖層有唯一平板模板、角色及來源平面到模型標高關係時可繼承。新增孔洞、降板或多個可能樓層不能自動猜，需先確認系統決策。未保留完整 recipe 的舊樓板可保持未變；若來源變了則停止。鎖定、巢狀手工幾何、部分來源遺失、不連通單殼或材料碰撞均停止整筆同步。

同步仍不修改既有 `document.json`／核定決策；變更板將已證明的設定與當次來源保存在 `model_sync_slab_state`。新增、刪除及連帶牆柱都在同一次 Undo；無差異的板保持其原生實體與屬性。局部模式仍把樓板當板底依賴，不能藉局部 action 寫入樓板。
# 選定原線網材料家族

正式保存 `native_line_faces_v1` 與單一 `source_material_family` anchor 的來源家族，會由共同 producer 重放原材料、實際 partition、既有開口與必要板底規則。預設來源合併及保留 owner 主要來源兩種政策均保留真相依；交集消失時清除獨立覆蓋。cold 比較不需要預造 index，legacy 成品輪廓不自動升格。新增用途、來源／目標漂移、缺構造／部分缺來源仍阻擋。資料格式與正反例見[核心技能的原線網構造契約](../../dwg-layered-skp/references/native-source-families.md)。

