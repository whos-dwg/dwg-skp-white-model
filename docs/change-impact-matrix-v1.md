# ADJ003-C05 變更矩陣與證據界線

本表整理已有限採認的 ADJ00301／R1／02／03／04／05／06、00308 候選身分、00309 primary-domain、00310～11 共用 prepared 當前驗證／來源追溯修正。TEST01～04 均 FAIL 封存；TEST04 的實體及其餘當前證據相等，但 local 最終 transfer 留失效牆 ID 並漏新版候選。C05 取代待驗候選，仍待新 TEST05 固定真來源重播、主控驗收及一次 Stage4 commit；開發回歸不重判舊測試。機器契約由正式 `change-impact-matrix` 輸出，詳細資格見 `change-impact-v1.md`。

| 原矩陣七列 | 正式行為／資格 | 普通／generated prepared、cuts | 已採認開發證據／獨測重點 |
| --- | --- | --- | --- |
| 說明文字 | 僅 notes 與已證明來源綁定樓梯孔的 reason 投影；其餘物理身分、檔案及 HMAC 須吻合。更新追溯與新 review，不轉移核定。 | 兩者可用；cuts 啟停皆可，未變實體沿用。 | 00301／R1；`test_change_impact` 的 explanation、own-write drift。辨識／材料／重放／SDK 真為 0，全算物理、Tag、來源與阻擋一致。 |
| 預覽圖文 | `review-presentation` 的明確 display／附件只重綁或重畫；結構化證據檔不能偽裝成圖片或說明。 | 兩者可用；來源／物理／版本漂移拒絕。 | 00301／R1；preview、smuggle、render／write drift。座標繪製與幾何計算分列；不把既有收據當 live 觀測。 |
| 單筆門窗高度 | 認證切洞前 recipe，單筆垂直值／單一來源註記 target。閉包包括完整 XY 宿主、共用來源、相鄰開口與過梁；原引擎局部計算及 named global checks。 | 兩者可用；cuts false 放行，true 須認證原件／目標／來源 recipe。prepared 獨立來源重建及原驗證。 | 00302／03／06；`test_opening_height_local`、`test_prepared_opening_height_local`、`test_rc_local`。真 faces／洞界／高度／Tag／source／blocker 及 cut／roof audit 等價，遠端不生成。 |
| 牆端／接點 | `revise-source` 當前完整抽取＋歷史認證，以來源檔／完整 instance／原 handle 對照；舊新範圍、候選與宿主相依閉包。metadata-only 換版另列。 | 兩者可用；cuts 啟停皆支援已有配方；完整選取可來源重綁，部分片段不擴張。 | 00304／06；`test_source_revision_local`、`test_rc_local`。脫離／新接觸、新增刪除、coupled、hash／候選 ID 換版與新基底完整 replay。 |
| 板高／範圍／孔／來源 | 認證材料／板 recipe；舊新實際 cells 三維材料差異與來源／開口閉包。system、整板殼、展開 region 保持型別；來源輪廓須可證明綁定。 | 兩者可用；cuts 啟停、drop／riser／孔 owner、完全切除後恢復；prepared 獨立板與材料域。 | 00305；`test_slab_local`。樓梯孔 reason 與 footprint／來源／作用板分開；手改鏡像與來源矛盾阻擋，合法 owner 重建。遠端同層 system／材料不生成。 |
| 來源／單位／規則／精度／產生器 | 一般 reuse 對來源／xref 漂移失效；需新抽取。單位／scale／角色／transform／資料庫 context、規則、精度、runtime／kernel 差異具名拒絕或完整重建，不能用旗標或 cache 免驗。 | 適用全部；歷史認證僅供既定來源修訂入口，不能授權未知目前狀態。 | 00301～06 的偽造／missing recipe／rules／precision／unit／runtime／kernel／source drift。`test_rc_local` 另驗形狀合格但 kernel 不符不能重綁舊 target。 |
| 實際 CAD／SKP／漂移／刪除 | `--native-state-changed` 必須失效並要求新觀測；離線 review／cache 不宣稱目前模型有效。既有 live sync 仍逐次讀取／套用前檢查、刪除及新確認。 | 本批只驗資格與界線，不增加同步交易或宣稱新 native 套用成功。 | `test_change_impact` 的 native-state query；既有觀測契約沿用。真同步、Undo／Redo、原生讀回／相容等 Stage6／ADJ005 保留；Stage7 原兩案完整流程保留。 |

## 共同保護與成本

- 未知或混搭欄位維持物理；selection-opening、歷史 native／parent snapshot、缺來源 recipe、明確 source-composites、無法對照的輪廓／部分 target 與原不支援型別保留具名完整重建或阻擋。
- 原來源歸帳、完整開口淨空、overlap／join、整板 recipe、固定規範及 RC boolean 驗證仍執行。來源修訂亦保留全域索引／精度 noding／QA；它們不發布遠端新材料。
- 報告含入口前置工作、實際 stage／component entries、原件／失效／重用／刪除、native 入參與繼承資格。巢狀 stage 不能當唯一幾何件數或累加耗時；只證明建構減工，未宣稱整體加速。
- R1 在自身寫入前 pin 預期序列化內容，寫後及簽發前檢查；外部漂移不簽新 review、不採納外寫內容為自身成果。舊核定不轉移。

## 採認與新測試

00311 的 `test_prepared_current_transfer` 以原引擎驗候選拆分／合併／刪除及空集合，獨立對照實際基底材料／開口、當前構件鏈結與 consumed source 範圍；同處核當前 recipe／proof／replay base、來源數及 final sync binding。測試明示 L3 source/native 邊界，歷史 native checks 保留原觀測記錄。新 TEST05 可讀 C05 `public/fixed-scheme` 的授權固定輸入，自建新認證；不讀原 sealed test／private／其他答案，不再生成新 DWG 或重做陌生問答。

00310 的 `test_prepared_publication_evidence` 核對來源改版、開口及板件 prepared 最終配方／來源 proof／checked replay base／自身 file binding，並實際完整來源重建；notes／preview 保留認證歷史計算依據且零物理，引入的發布漂移仍拒絕。其抽取／native 為明示 L3 邊界。本輪不新造 raw、不做原生建模；TEST04 沿用 C03 公開原 raw pair，原 private spec 持續隔離。

00309 的 `test_primary_plan_domain_revision` 涵域外幾何／非線性註記、域擴張／收縮及來源移入。完整分類域由原規則刷新，active 變動加入相依，QA／counts 同一集合且所有來源保留；source-bound 材料在辨識域外仍可按明確方案建模。原 TEST02 真 raw 只供開發 fresh-runtime 回歸；新 TEST03 使用另一份原生 raw，必含真外域來源。

00308 的 `test_recognition_revision_integrity` 驗目前參照完整性、切洞 ID 到完整輪廓的穩定性、ordinary／prepared／enabled cuts 的完整 local/full 等價。原 TEST01 raw 的回修使用 owner 自建的新 runtime 基準與真抽取／SDK；其開發 pass 只補產品修正證據。原 TEST01 FAIL 不變，新 TEST02 使用獨立新 raw。

既有有效證據依各批 report 採認，不把本次傳播變成全歷史回歸。00301／R1 圖文與漂移、00302 開口、00303 prepared、00304 來源、00305 板／cuts、00306 enabled cuts 的有限證據均保留；其抽取／native 替身界線亦保留。

新獨測可讀公開固定 L3 測試、通用正反例及本令明確授權的 `public/fixed-scheme`；對 C05 獨立比較 local／force-full、真正 scope 與完整歸帳。須核 classification／recognition 的 ID 到完整輪廓、全部 QA／source dispositions／counts、完整當前 transfer、目前 recipe／proof／自身 binding，不能只比 groups 或 unordered 幾何集合。L4 沿用 C04 raw pair 與已固定的 Q1 方案，在自己的來源 path 真抽取／fresh review 後重播，不稱新陌生判讀；原 sealed tests、owner 開發、private spec／生成／讀回／預期成果仍禁讀。已授權固定輸入不擴成歷史答案庫；Stage7 原兩案完整陌生判讀、問答、真人核定、新 SKP release/reopen QA／影像／計時不變。
