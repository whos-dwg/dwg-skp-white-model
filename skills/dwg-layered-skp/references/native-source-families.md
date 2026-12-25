# 選定原線網材料域的來源構造

`native_line_faces_v1` 適用於已由本案確認、由完整直線原線網形成的材料域。它沿用既有 `node_linework` 的共端點吸附、交點分割與精度網格；材料分類、主要 Tag、Z、開口及材料優先序仍來自本案 decisions。它不替使用者判斷未知的新用途。

## 正式資料入口

在新的未核定工作版本，於 `source-composites.json` 的已選定域加入 `construction`，再正常執行：

```powershell
python scripts/dwg_to_skp.py prepare-base D:/Models/job-002
```

下列為通用範例；來源 SHA 與 placed source IDs 必須逐項取自該 job 的 `document.json`，不能只填裸 handle：

```json
{
  "schema": "dwg-source-composites-v1",
  "source_sha256": "<該 job 的來源 SHA256>",
  "components": [{
    "id": "selected-wall",
    "category": "architectural_wall",
    "source_layer": "CUSTOM",
    "source_entity_ids": ["<placed-L1>", "<placed-L2>", "<placed-L3>", "<placed-L4>"],
    "footprint": {
      "outer": [[0, 0], [3000, 0], [3000, 200], [0, 200]],
      "holes": []
    },
    "construction": {"method": "native_line_faces_v1", "precision_mm": 0.01},
    "reason": "本案已確認由這四條原線圍成的材料域"
  }]
}
```

例如 decisions 的 `layer_mapping.CUSTOM` 可為 `{"category":"architectural_wall","height_mm":3000,"footprint_confirmed":true}`。固定規範的全高材料仍按當地實際板底收高。`precision_mm` 必須等於本案凍結 rules／recognition decisions 的有效精度，不能藉此欄位放寬容差。

初次捕捉時，producer 驗明這個合法選域是當前原線網完整有界 cells 的唯一聯集，包含既有孔。保存的是來源、穩定來源邊標記所形成的 cell 選擇、原生 INSUNITS、平面、規則與產生器身分。其後同步只從 fresh 原線重建同一拓樸的 cell；保存的成品輪廓不作新來源選域或補洞的依據。

## 配對、保存與同步

`material_partition` 的預設來源合併與明列的 `preserve_owner_source_bindings` 都可用於這個構造。後者例如：

```json
{
  "enabled": true,
  "priority_categories": ["column", "architectural_wall"],
  "reason": "本案已確認重疊部分屬柱",
  "preserve_owner_source_bindings": [{
    "owner_component_id": "column-candidate",
    "candidate_id": "selected-wall",
    "reason": "柱保留主要來源，新材料另存實際交集覆蓋"
  }]
}
```

只有當前實際交集會產生 `partition_source_coverage`；可重放構造的配對在變成不相交時不再產生覆蓋，owner 主要來源保持。未列配對維持原來源合併政策。選擇仍須具有完整候選 ID、非空理由，不能用自稱 verified 的欄位替代。

producer 在分割前捕捉同來源／真交集及已宣告配對的必要原始材料；開口的真宿主關係納入家族。每個家族只在一個實際葉件保存 `source_material_family`，成員保存 `source_material_family_id`。共同屋頂／網格分片後會重新指定單一 anchor，避免每片複製整個家族資料。家族範圍可能因共同原線而很大，並不保證只含鄰近兩件。

局部同步須真實完整選取該家族所需來源，含 owner、被扣來源及開口相依；不足就停止，不擴成整模。整模須真空選取與完整資料庫。兩者先從保存原線重放舊材料，核對當前實際目標的幾何、分類、Tag、Z、主要來源與獨立覆蓋；再以 fresh 原線走共同 producer、partition、開口及實際板底流程。來源建構有改動時，必要來源屬性也隨對應替換更新。

未變來源無 index 時，也由上述實材核對得到 0 targets／0 creates。已有合格 index 可重用未受影響家族；原生 INSUNITS、規則／意圖、產生器與家族結構檢查仍先執行。index 過期或毀損會退回真實重算，不成為新構造或核定。

## 支援邊界與拒絕

- 支援同一水平平面上的完整 placed `LINE`、無 bulge 的 `LWPOLYLINE`／`POLYLINE`；必須形成可唯一標記的有效 bounded cells。同拓樸的尺寸變化可以重放，孔仍保留。
- 改變 cell 拓樸、缺少部分構造來源、來源型別／實例／圖層／原生單位或平面改變、來源／規則／精度／產生器不符、缺 anchor／成員或實材漂移均拒絕。不能靠最近舊 footprint、外接框或舊覆蓋補建。
- 完整資料庫證明某材料構造的全部來源消失，才可重放其餘家族並刪除該材料；保存無實材覆蓋的來源構造作刪除後基線。只缺其中一條線不能當整體刪除。局部選取不能證明已不存在的來源，這類刪除走整模。
- 已綁定開口沿既有完整原生來源／唯一宿主構造重算；未知開口用途或無法唯一重綁的側界仍須正常決策。部分開口來源刪除不自動填洞。
- 有明確既有分類／高度決策的新閉合來源沿既有新增流程；未知新用途不由舊家族推定。未變家族及無關配對保留。
- 共同流程若對開口、獨立覆蓋的垂直切片、板底／板孔或材料條件提出 blocker，仍停止；此構造不豁免該品質關卡，也不擴大原生型別或整體重建權限。

缺少 `construction` 的舊 composites 仍是歷史成品輪廓，不能因加上旗標、補 index 或重開模型而升格。須在 fresh 正式準備版本對已確認域重新捕捉、通過既有 review／approve 與交付關卡。既有 `directed_line_strip_v1`、`native_closed_profiles_v1` 路徑及其個別限制保持。
