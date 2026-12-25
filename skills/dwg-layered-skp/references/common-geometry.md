# 共用平面幾何契約

## 同類構件總成

多根格柵、屏風或其他同類獨立構件，可在本案 exact candidate/object override 提出
`component_assembly: {"schema":"dwg-component-assembly-v1","id":"screen-group","name":"外側屏風"}`。
這是組織意圖，需隨完整預覽核定；不聯集材料、不補條材間的空氣，也不改來源 ID、Tag、
平面輪廓及各自高度。總成位於模型根下既有的容器層，各材件仍為獨立可編輯葉群組。
同一總成 ID 必須有相同名稱與構件分類；板材仍用既有作用板容器，不能以總成取代整片 RC。

存檔重讀逐件核對實際父容器的總成證明。同步沿用實讀的同一總成父群組，不把成員移回
一般分類層；總成證明、成員意圖、父群組名稱或鎖定不一致即阻擋。不同總成的來源家族不能
自動合併，新增或改變總成歸屬須重新審查；日常同步不建立任意新總成或改用案例後處理。

用於來源線與組裝材料因精度網格產生細微側界差異，且普通宿主辨識無法證明完整淨空的情況。
先判讀來源用途、宿主與完整門窗組合；不能用容差消除實際材料、填掉內腔或移動板孔。

公開入口位於配對 runtime 的 `dwg_semantic.explicit_opening_binding`：

```python
recognition = bind_native_endcap_throat_recipes(document, rules, recognition, recipes)
```

`recognition` 是本輪來源綁定的辨識決策。入口只產生可重算提案，不核定、不寫模型。
每筆 recipe 按模式提供原生來源 ID、有限正值 `tolerance_mm` 及 `reason`，不傳入多邊形、
雜湊或核定標記。ID 存於外部工作決策，不寫進通用規則。

- `mode: native_t_jamb`：提供 `anchor_cap_source_entity_id`、
  `anchor_side_source_entity_ids`（兩側）及 `opposed_face_source_entity_id`。
  驗證完整有限端面、兩側與原生有孔材料面，並保留對向宿主。
- 兩端面模式省略 `mode`：提供兩個 `cap_source_entity_ids` 及兩組
  `host_side_source_entity_ids`。需要完整原生端面支持。
- `mode: extended_t_jamb`：同 `native_t_jamb` 的來源欄位，再給本案明示的
  `maximum_extension_mm`。只處理有完整有限原線支持的四邊材料短端至原生端線的有據微縫。
  材料延伸與新洞口一起建構、共同量化；其他洞口與內腔仍受保護。
  保存原材料、增加區、端線／側線參數及實測位移，原線不動。

端面與側線 selector 可用完整原生 `LINE` ID，或由同一公開模組的
`native_polyline_segment_selector(document, parent_id, segment_index)` 取得直線多段線子段：

```python
from dwg_semantic.explicit_opening_binding import (
    native_polyline_segment_selector, bind_native_endcap_throat_recipes,
)

parent_id = "exact-current-placed-polyline-id"
recipe = {
    "mode": "native_t_jamb",
    "anchor_cap_source_entity_id": native_polyline_segment_selector(document, parent_id, 1),
    "anchor_side_source_entity_ids": [
        native_polyline_segment_selector(document, parent_id, i) for i in (0, 2)
    ],
    "opposed_face_source_entity_id": "exact-current-opposed-LINE-id",
    "tolerance_mm": 0.01,
    "reason": "本案已判讀的原生有限端面及兩側支持",
}
recognition = bind_native_endcap_throat_recipes(document, rules, recognition, [recipe])
```

上例只示範一條具有三段的原生 U 形來源；索引從 0 起，須依實際父件的頂點順序選用，不能照抄。
selector 保存真父來源 ID、段索引、完整頂點數／閉合狀態及父件 file／instance／layer／transform
身分摘要，正式證據另存當前 WCS 端點；不新增 LINE、不把段索引當來源 entity ID。
同一父件的不同子段可以分別作端面及側線；重複同一子段、曲線／bulge、非水平、錯索引、
衝突的同 ID 父件均拒絕。座標變動後從原父件重算，舊 binding 失效；頂點拓撲、實例／轉換
身分變動須重新明示選段。`extended_t_jamb` 仍只接受完整 LINE，不套用子段延伸。
子段入口不會把參考層提升為牆／柱，也不補出缺失宿主；仍須證明當前宿主來源、用途、完整
門扇範圍、有限承接及有孔材料。曲線或不完整巢狀葉件讀取列具體缺項，原一般辨識流程保持。

### 未解析宿主與牆洞／內框分界

候選尚為 `host_review_required` 時，同一入口可從**當前真材料**驗證構造歸屬：每個原生
selector 須在唯一材料宿主的實際邊界有正的有限貢獻，anchor 端面與兩側屬同一宿主，對向
屬另一宿主；來源 file／instance 相容，且不得與當前 reference／exclude 或另一已採構造
衝突。`nearby_host_ids` 只供定位，不作歸屬證明。之後仍完整驗有限原生支持、有孔材料、
門組來源及共同材料／空域；成功前不把未解析標記改成已解析。

若本案已明確裁定「真牆端包絡為白模牆洞，內框另保留2D參考」，在 `native_t_jamb`
recipe 增加以下來源綁定意圖；不能用放大 `tolerance_mm` 代替這項圖意裁定：

```json
{
  "wall_opening_extent": {
    "schema": "dwg-material-cap-opening-extent-v1",
    "candidate_id": "exact-current-door-candidate-id",
    "material_source_entity_ids": ["exact-cap", "exact-side-a", "exact-side-b", "exact-opposed-face"],
    "inner_frame_source_entity_ids": ["exact-original-U-frame-a", "exact-original-U-frame-b"],
    "inner_frame_span_mm": 1160,
    "interpretation": "material_caps_define_wall_opening_inner_frames_are_reference",
    "intent_reference": "this-job/source-interpretation.json#actual-answer",
    "reason": "本案明確的牆洞與內框分界原話或來源依據"
  }
}
```

這是 recipe 的附加欄位示例，尺寸及 ID 不套入新案；四個 material IDs 必須與實際端面／
側線構造父來源完全相同。兩個內框必須是同來源／實例、水平、開放的原生直線 U 多段線；
由原頂點取中段內框線及兩側，不生成假來源。內框線須橫交完整原生開口軸，實測間距與
本案內框意圖一致，完整框線位於真材料包絡內；牆端至內框的實測退縮仍受既有支持範圍
檢查。框只證明定位及範圍，不能作牆材。保存內框實測、原來源開口軸、真端面位置及裁定
引用，三者不混稱同一淨寬；來源或框改變時舊 binding 失效，須重新構造／審查。

純 recognition 輸入仍返回 recognition；傳完整工作 decisions 時，入口保留其他決策，
返回含新 `recognition` 的完整工作決策。此構造意圖不是整模核定，仍走正常 review／approve。
材料承接使用共同格點上的完整 cap；洞界幾何身分採精確正規化環序比較，保留全部座標及孔，
不把同一多邊形的環起點／方向差異判成不同材料，也不增加幾何容差。
recipe 的容差只判斷候選歸屬，不授權延長有限側界或放寬最終淨空。
明示的 `extended_t_jamb` 延伸另存為有界來源構造，不能冒稱原生閉合面。超過本案上限、
沒有完整有限側邊或無唯一有孔材料面支持時拒絕。側線不等長時取共同有符號支持區間，
不能各自取中點而跨入內腔。
四邊源材域已由兩條完整有限原側線支持時，局部材料證明可在共同有限參數處截斷；
該內部截斷線只是證明界，不新增物理模型邊，也不要求無關的遠端原線先閉合。
採用前另掃描整個有據材域內的原生閉合內圈，未有確切填實依據者仍阻擋，不能藉局部證明吞掉遠孔。

對向若是完整有限端線，使用其實際原生端點作構造；若是較長牆面才用有限線交點。
完整端線的長度與兩側載線對應須在已宣告網格影像範圍內唯一成立，保存選用的原端點參數及
實測偏差。不把落在有限端線外的交點加大epsilon當作有支持；最終仍要求共同網格上完整承接。
共同材料收據保留全部來源層。單一來源層可直接確定主要層；多層仍待本案主要層決策，
不能任取第一層。成模屬性保存採用的主要層，後續同步保持此綁定。
線網新增的共線節點不當成多個局部門肢；宿主量測先移除零位移的冗餘共線點，實際材件不變。
所有已綁完整開口都必須在共同構造後被消耗；若開口來源組件消失或分裂則阻擋，不靜默丟失綁定。
補接後的宿主ID、承接來源與厚度從最終共同材界的完整cap鏈量測；先前軸向估計另外保留，
不以舊宿主ID或被分段的半厚度冒充實際承接。

來源線、當前來源組裝材料界及已證明的構造共同分割交點，再共同套用精度網格。
同一實體來源支持的材料邊，只有在唯一的有限原生邊完整支持、且端點位移在已宣告網格範圍內時，
才建立可重算的邊對應；保留原材料界、有限原線、位移及標籤。這不是用原生多邊形取代組裝材料。
重合的標籤共用一次原子線段處理，每個共同節點只取一個網格像，避免原線與其材料邊因個別
snap 或走向不同而夾出假三角。實際共同輪廓的面積另算，不沿用正規化前的舊面積。
保存來源到節點鏈及完整區域的歸屬；內圈消失、原線鏈塌陷、材料或空腔不能由同一線網的
完整區域構成時阻擋。最終補接材料也必須重驗此歸屬。不能改用原生多邊形替換已組裝材料，
不能加大 epsilon 冒充共用線網。

仍用正式 review、approve、build 及實檔重讀 QA。舊實驗性提案需由當前來源重生，不能只補屬性。

## 垂直區間與有界配件

材料優先分割只在相同實際 Z 區間內減去重疊。同 XY 但 Z 接觸或分離的材料各自保留，
不同 Z 區間若 XY 亦不重疊也可共存；稽核逐區間列出面積與體積。
不同高度若真有正體積重疊，仍須明確審查 Z 分區，不能只投影到 XY 後互相扣掉。

牆、柱、全高帷幕仍收到當地板底。已有來源明示或本案指定上下尺寸的局部配件，
只限 `curtain_accessory`，在該案 exact candidate/object override 內提供：

```json
{
  "base_z_mm": -30,
  "height_mm": 30,
  "bounded_vertical_extent": {
    "schema": "dwg-bounded-source-accessory-extent-v1",
    "basis": "explicit_job_dimensions",
    "source_entity_ids": ["exact-current-native-source-id"],
    "base_z_mm": -30,
    "top_z_mm": 0,
    "reason": "本案明示的配件尺寸及用途依據"
  }
}
```

這是待審意圖，不是核定標記。來源 ID 必須與該配件的全部物理來源完全相同，
實際高度必須吻合；`bottom_filler` 等名稱本身不授權略過板底規範。
prepared／存檔重讀稽核核對同一份有界區間；同步只可保留實讀既有目標的相同來源與高度意圖。
新增、變更、移除這項高度意圖或來源平面 Z 改變時須重審，不能把配件拉到板底或把牆改稱配件。
幾何來源仍須由目前支援的原生建構重算；只有一條原線加外部自訂 offset 輪廓者，
若缺少下述明示線帶配方，同步仍阻擋，不能沿用舊 offset 多邊形冒充新來源。

### 明示原線帶構造

一條完整、共面、非零長的原生 `LINE` 可在本案 layer／exact object override 保存：

```json
{
  "category": "architectural_wall",
  "footprint_confirmed": true,
  "base_z_mm": -20,
  "height_mm": 340,
  "source_construction": {
    "method": "directed_line_strip_v1",
    "side": "left",
    "thickness_mm": 60,
    "precision_mm": 0.01
  }
}
```

數值僅示範格式，不能套入新案。`left`／`right` 依原生起點到終點的方向，`center`
置中；兩端為原生端點的平端，不延伸、不自動接合。厚度及精度須為有限正數；來源已正規化
為 mm，保留原始單位及比例。精度是構造身分的一部分，不授權取整原端點或放寬既有 QA。
上下 Z 由同一份有效決策的 base／height 計算保存，仍受原有板底及有界配件規範檢查。
不得同時傳入 `footprint`／端點補接／其他平面構造契約取代這份原線配方。

對已有多線自動材料候選，可在**該 exact candidate override** 的配方增加
`source_entity_id`，明示由原候選來源清單中的哪條完整 LINE 產生材料。須同時保留該候選
既有分類、尺寸、主要來源層及非空 `reason`；不能由 layer-wide 覆寫代替這個仲裁。例如：

```json
{
  "object_overrides": {
    "exact-existing-material-candidate-id": {
      "category": "architectural_wall",
      "height_mm": 3200,
      "footprint_confirmed": true,
      "reason": "本案實測原線距及完整牆角材料；保留原候選作開口宿主",
      "source_construction": {
        "method": "directed_line_strip_v1",
        "source_entity_id": "exact-existing-candidate-anchor-LINE-id",
        "boundary_source_entity_ids": ["exact-current-corner-boundary-LINE-id"],
        "side": "left",
        "thickness_mm": 120,
        "precision_mm": 0.01
      }
    }
  }
}
```

`boundary_source_entity_ids` 可省略；指定時每條須為同 file／instance／layer／平面的真 LINE，
且在本輪產生的線帶邊界具有可量測的有限長度貢獻。它只補完整來源依賴，不擴展材料。
原候選 ID 與全部原來源依賴保留，另加入已證明的邊界來源；不用退出候選、改 raw reference
或重綁開口宿主來掩蓋消耗問題。此 exact 意圖可替換該候選的自動 `source_planar_contract`，
不能覆蓋另已採用的手填 footprint、端點、拓撲或 native-face 構造。
多個開口依次切同一宿主時，子件保留真正切割所得的 `host_lineage_ids`；後續只在當前材料
的實際距離與 Z 相交成立時匹配此原宿主，缺失或遠離的宿主仍阻擋。

新增的多來源 anchor 路徑支援 fresh 初建／完整 recipe 重算；當前單線 legacy live planner
會明確拒絕它，不能把多來源依賴壓成一條線來同步。下述既有單線 live 能力範圍不因此擴張。

`prepare-base` 的一般來源與 source-composite 消費路徑都呼叫
`source_construction.reconstruct_line_strip`；後者有明示配方時從當前原線重算，不把 composite
的既存輪廓當來源。構件屬性保存完整原生來源線、source ID、file／instance／handle、來源
manifest、生成方式、側別、厚度、精度及上下 Z。初建 recipe replay 與同步 family planner
使用同一產生器；同步另核對 immutable／上次套用的原線，從新鮮原線重建，保留實際高度切片。
同 ID／同宣告 hash 的不同線內容仍重算；來源身分、實例、單位、側別、厚度、精度或 Z 意圖
不符時阻擋並要求重審，不猜尺寸、不改歷史 approval。

能力界線：目前僅此單一直線方法，不推斷曲線、多線接合、來源換 ID 的接續、新增來源角色
或舊 offset 輪廓的側別。local partial plan 在 `--live-cad-geometry` 下，從本案已核定的
layer／exact source／source-composite candidate 構造及當前完整 Pickfirst 原生 LINE 重算材料
讀取範圍，合併原生選取的 WCS 範圍及來源身分送往既有局部橋接器。旋轉線、左／右／置中
及 native 單位轉 mm 使用同一產生器；不從 bbox 建材、不更改實際選取、不切成 whole。
query 的 XY 範圍不提供垂直尺寸或核定；實際高度、當前目標、鄰件碰撞及完整相依仍由原
context／planner／partial coverage guard 驗證。缺已核定意圖、完整選取或來源實例證據時拒絕。
原有 nested local selection 缺完整 placed-leaf 讀取的限制保持，不把 INSERT 範圍當子件幾何。
已發布 partial launcher 只有通用合成 L2／L3 入口驗證；實際 CAD／SKP 讀取／交易、native
apply、Undo／Redo 及實檔交付仍待後續當輪授權及驗證。

### 共享開口派生材料

同輪已接受的門窗空域可相交；已明示的位置、門高、窗台及窗高保持。producer 只對帶
`opening_part_role: sill/lintel` 的派生材料減去其他有效開口的實際 3D 空域，並按 Z 分片。
重疊 lintel 只有在 category、Tag、material、來源文件／主要層、總成意圖及來源家族相同時
取實際材料聯集；保存各正貢獻者的來源、開口 ID 與構造，沒有新增材料優先序。
不同 Tag／材料／總成或真正來源實材的衝突仍由原 guard 阻擋，不任意移洞或修改原牆。

布林結果若只有小於既有 writer 格點的細頸相連，僅可在實際結果頂點作**精確分件**，
分件聯集須等於完整原材料，各件再接受原有材料格點／拓撲檢查；記錄完整分件前後輪廓，
不刪正面積碎材、不吞孔、不改 precision 或比較容差。reconciliation audit 保存空域裁切及
同材聯集前後體積。這些是可重算派生規則，仍須正式 review／核定及後續實檔 QA。

初建材料與開口保存 `source_planar_contract`／原生構造證據；同步從本案核定意圖及新鮮來源
重新使用同一產生器，保留既有實際高度切片。完整局部選取才可更新相關來源域；缺相依、
巢狀葉件證據不足或選到未授權的材料／板界時阻擋，不擴為整模。整模仍須實際完整空選取、
當前 CAD 與 SKP 讀取；漂移阻擋、單次 Undo、不自動存檔的既有契約保持適用。

整模可保留已核初建中未變的逐葉歸屬，不把共享來源的牆、柱或參考線強併成單一分類。
必須核對綁定根 payload 的原 plan、同一核定決策與來源文件、完整原家族及每片實讀材料的
幾何／分類／材質／Tag／父群組，並證明所有來源相依與當地實際板底均未變。原參考清單
也須完整對齊，才可保留未變來源的 2D 角色。變動、缺件或衝突仍走原重建／拒絕流程；
原生面、閉合材料及已套用來源修訂的資格檢查不由這條初建保留路徑取代。

### 已核閉合材料與門窗來源

正式辨識與 `prepare-base` 對完整原生閉合直線多段線材料／門窗，可產生同一
`source_planar_contract`，`method: native_closed_profiles_v1`。資格來自原始 placed
source、完整閉合幾何及既有辨識器證明的唯一宿主關係；不以 bbox、成品輪廓或外部
`verified` 宣告補資格。契約保存材料與必要開口的真 source/instance/handle、原生
幾何、來源 manifest、規則／辨識決策／生成器身分、精度，以及核定開口上下 Z。
門側、窗台與過梁分件各自攜帶這份完整家族契約，Tag 與總成意圖仍由原核定決策提供。
明示成品 footprint 覆寫不取得這項可重算來源資格。

local 與 whole 使用既有辨識器和相同來源重建核心。局部必須真選完整材料與所綁定的
閉合門窗；相依另外從核定來源重算，缺項回報 source IDs，不改選取或擴為整模。
改長材料／改閉合門窗輪廓後仍須唯一命中相同宿主來源及角色，依目前來源重新取得
洞界，按實際材料高度切片保留淨高、窗台和過梁；不把 2D 圖形 Z 當洞高。
實際淨空必須與保存的垂直核定相符，不能只相信屬性宣稱。來源／單位／instance／
精度／規則或生成器不符、宿主歧義、洞口刪除或拆成不同家族時停止。

這條來源契約路徑不要求將閉合多段線假扮成 LINE／Block，也不改舊 manual wall-system
scope 型別。只有歷史成品輪廓／來源 ID 而缺原始構造的 SKP 保留其歷史核定與能力限制，
不補屬性、不回推側別／宿主／高度；須經完整新初建產生證據後才能使用這條路徑。
未完成門框候選逐一檢查來源決策；精確 source ID 的 object override 明示
`category: reference` 且具非空文字 reason 時，該來源不再因整層 opening 產生待決阻擋。
混合候選仍列出其他未決／opening 來源；完整門洞、宿主、淨空及共用材料檢查保持適用。
精確 assembly candidate ID 的 `object_overrides` 也可明示 `category: reference` 與非空字串 `reason`，只解除該候選的待決阻擋，不生成該候選開口；不改 raw-source override／disposition，也不解除同來源的其他候選。缺理由、非文字理由或 `exclude` 不適用此候選捷徑。
raw `reference` 表示不直接獨立擠出，仍可作明確板域／留洞的建構輸入；例如既有 decisions 欄位片段
`{"object_overrides":{"outline-R":{"category":"reference","reason":"只作2D板界"}},"slabs":{"systems":[{"id":"roof","source_entity_ids":["outline-R"]}]}}`。
例中省略的板域、Z、厚度與其他必填欄位仍按原樓板契約提供；實際幾何貢獻與依賴須驗證，reference 本身不證明材料已覆蓋，也不代表沒有貢獻。
派生門上段合併多個父項來源時，僅繼承所有使用該來源的父項都標為 reference 的身分；任一父項有實材角色，就保留實材角色。不能用 raw 分類或另一父項的 reference 遮蔽真實材料來源。
目前證據為合成來源與 native-read/RPC 替身的 L2/L3 開發測試，未代表原生 live apply、
Undo、儲存交付或獨立驗收通過。

## 正面積實材與原生能力

### 已明示的有界配件與樓板交集

`slabs.source_material_intersections` 可明示一組精確原生來源與作用板，保留有界配件、只扣樓板的
實際交集。每筆包含 `id`、`method: bounded_accessory_through_intersections_v1`、
`source_entity_ids`、`base_z_mm`、`top_z_mm`、`applies_to_system_ids`、非空 `reason` 與
`intent_reference`；`slabs.source_sha256` 必須匹配目前正規化毫米來源。
不提供 footprint 或 verified。只支援目前同來源的平面、直線閉合原生 polyline，採用既有材料
writer 格點重算；完整 RC 組裝再核對實際唯一配件葉的輪廓、精確來源及既有
`bounded_vertical_extent`。配件本身的 Tag、來源、總成及 Z 不變，板保留原主要 Tag，新增來源
只作交集修改依賴。沒有正體積相交就不扣；若無法用完整板厚貫穿孔表示實際 Z 交集，明確
拒絕部分深度或混合 Z，不擴成整厚孔。原孔與外界仍由既有 whole-slab 重建及驗證保護。
此決策是指定來源／板的材料承接，不能當作全域材料優先序或完整模型核定。

已按門窗空域分段的派生材若由同材、同 Tag／總成／來源家族的實際相鄰上段完整承接，
保留兩段的垂直接面；上段仍須到實際或已證明的投影板底。只有角色或 provenance 標籤、
缺少實際上段／開口、Z 有空隙或不同材／Tag，不取得收高豁免。

一般面積比較容差不是最小構件尺寸。分割所得有效、有限、正面積實材必須保留，
不能因小於一般容差而捨棄、改列參考，或以絕對容差容許整塊遺失。
微材使用相對於自身面積／體積的獨立檢查，涵蓋準備、RC 扣材、板底承接、同步與實檔重讀。
原生建構可以局部放大並以葉群組逆縮放還原；世界座標、來源屬性、實際封閉性與體積均須吻合。
同步橋接須宣告 `native_mesh_conditioning_version: 1.0` 才可套用需要此能力的新微材。
一般網格沿用六位小數；微材保留原生世界浮點座標，避免取整個座標而偏移整塊材料。
最小特徵仍須符合目前 1e-6 mm 同步解析能力；超出此能力、原生放大上限或無法通過實測者，在寫入前明確阻擋，
不以放寬容差或隱藏失敗取得通過。一般尺寸構件的既有比較界限不因這項能力放寬。
既有初建的 `native_lattice_preparation` 必須驗證來源、演算法、格距及前後輪廓；
同步在推導要保留的空腔之前，對前後來源材料重用同一已審規則，保存新原始界與格點差異。
不得把初建的取整差當成新空腔；樓板和開口原界仍不經這項材料整理。
