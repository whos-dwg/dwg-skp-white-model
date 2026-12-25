# DWG 分層 SKP 白模

使用同包 `scripts/dwg_to_skp.py`。先讀 `doctor --summary`。已知工作用 `diagnose JOB --summary`，有 current／adopted 指標先用 `select-base` 核對來源、意圖、核定及實檔 QA。局部更新目前模型或同步 CAD 選取改走 [dwg-skp-sync](../../dwg-skp-sync/SKILL.md)。[工作與修訂入口](job-workflow.md)

## 第一輪：集中判讀並取得決策

1. 新案依序跑 `inspect`、完整 `source-report`、`triage --from-report DIR --include-underside`、`propose-slab` 和 `render-preview`。核對參照、版本、模型空間、單位及作用範圍。保留世界 XY、原始／有效圖層與完整放置 ID；必要時用 `source-report --evidence-map` 按 ID 定位。無可信單位且 CLI 無法繼續時，以現有證據列入同一清單，待確認後完成受阻的診斷。
2. 用一張清單呈現每項待決策的編號、位置、來源證據、建議及合理選項。確認範圍限以下未定事項，沿用有效既有決策與適用預設。

   - [ ] CAD 單位／換算倍率。
   - [ ] 上方樓板是否複製、複製範圍及板底、門高、窗台與窗頂的未定值。
   - [ ] 降板註記單位（例如同一標記對應 50 或 500 mm），以及上下板各自的板緣、孔界和降板控制界。
   - [ ] 仍有實質多解的混合角色，以及欠缺圖證項目的草案處置。預設可證明者建 3D，未能證明者保留 2D 參考並記錄來源 ID、理由及影響。

   禁止分輪逐項詢問或把圖面查核交給使用者。Codex 先比對 90° 門扇弧、窗框分格、同一平面的標記與圖符，以及門窗兩側宿主對齊，僅把查證後仍需真人裁決的結果列入清單。
3. 收到明確答覆後，用 `batch-decide --plan PLAN.json` 批次處理精確候選。用 `underside-project` 依缺口群組和實際上方板域產生板底及部分板界補丁。用 `schema SECTION` 取補丁範本，先查 `--dry-run`，再 `--apply --reason … --source-basis …`，或匯出後交 `edit-decisions JOB --patch-json PATCH.json`。變更後重取當版 triage。已核定工作用 `revise` 另版。[選用與板底契約](contracts-and-schemas.md)

### 重用已審查的圖層慣例

- 用 `profile export REVIEWED_JOB --output PROFILE.json [--name LABEL]` 保存同層一致的角色與開口尺寸。混合圖層及一致的板厚只供判讀。匯出內容限圖層名稱、慣例與摘要。
- 用 `profile apply NEW_JOB --profile PROFILE.json --triage TRIAGE.json --summary` 檢查比對。群組須能在當版 triage 精確定位至單一來源圖層。未匹配、用途衝突、混合層、互斥方案與樓梯仍須按新案核對。省略 `--summary` 可看完整比對與補丁。材料優先序預設只提供建議，明示 `--include-material-partition` 才列入補丁。
- 預設與 `--dry-run` 都是預覽。可用 `--output-patch PATCH.json` 保存綁定新案來源及決策版本的稽核補丁。核對後用 `profile apply … --apply [--reason …]` 或 `edit-decisions NEW_JOB --patch-json PATCH.json` 寫入草稿。實體角色僅登記用途，輪廓、宿主、板域與樓梯孔界仍由新案提供證據。變更後重取 triage，按當版預覽取得真人核定。

## 第二輪：預覽核定、建模與原生驗收

1. 用 `prepare-base JOB --output JOB/prepared-building-base.plan.json`，再用 `review JOB --prepared-base-plan JOB/prepared-building-base.plan.json --summary`。組裝後如有新板底缺口，沿用 prepare-base 回傳的 `underside_draft` 與診斷，核對已確認範圍及剩餘實際缺項。
2. 當版 `review` 確認原生預檢通過、零阻擋並取得有效 `review_sha256` 後，用 `render-preview --3d` 產生同版 3D 白模，再請真人核定。展示彩色平面、實體／參考範圍、來源覆蓋、標高、逐孔及上下作用板。收到對當版的明確同意才 `approve --confirmation … --review-sha256 …`、`build`。
3. 交付前檢查 `build` 自動產生的 `<stem>.delivery_overlay.png` 與 `delivery_qa.json`，逐項核對來源 CAD 對照重開 SKP 的差異。核對座標、Z、可編輯葉群組、來源、Tag、Untagged 幾何、封閉性、材料、體積、門窗淨空、實際板厚及可見狀態。差異未解先修正並重新審查。[建模完整流程](workflow.md)

## 固定白模規範

- 樓板缺其他厚度依據採 200 mm。採真正整片等厚材料殼，保持來源外框及孔界，量測實際表面法向厚度。折線／叉號按來源開口區界判讀，明確降板、無孔、圖例或已核定覆寫優先。每個樓板孔獨立確認作用板。樓梯孔涵蓋整間及平台，以實際牆內面和門檻閉合。[樓板實作](rc-slabs.md)
- 牆、柱、全高帷幕依當地上方板底分段收高，保留原基底、門窗洞及窗台。板域外或孔域缺實際板底時需確認精確投影。防火門與捲簾只保留 2D 洞口／門檻證據。過梁依真正宿主牆面、牆厚及頂高。獨立配件依用途定高。
- 同一牆系的確認外圈扣除內圈，保持空腔。核對實測線距、來源 Z、平面性、原圖層和每個巢狀實例。修補保留原幾何、容差及實際影響。共享圖層只決策到精確候選／來源 ID，保留同層其他構件。短線與未閉合輪廓仍需來源判讀。[來源與幾何驗證](recognition-preflight.md)
- 葉群組使用來源 Tag，分類存於父群組與屬性。Layer 0 預設使用有效圖層，仍保存原圖層及實例。保留來源歸帳與造型覆蓋，兩者皆須可追溯。未支援物件及來源缺項列入交付檢查。
