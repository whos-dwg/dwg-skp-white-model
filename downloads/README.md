# 成對技能下載

- [下載 dwg-skp-skills-v0.3.0.zip](https://github.com/whos-dwg/dwg-skp-white-model/raw/refs/tags/v0.3.0/downloads/dwg-skp-skills-v0.3.0.zip)
- [SHA256SUMS.txt](SHA256SUMS.txt)

v0.3.0 包含建置期同步產出的完整共用 runtime、圖學優先平面辨識、`propose-slab` 全板孔位自動提案、2D/3D 預覽與交付重開疊圖、以及認證多視窗即時同步。請使用同版本的兩個技能，解壓後讀取 `INSTALL.md`，先安裝 `dwg-layered-skp`，再安裝 `dwg-skp-sync`。

包內含兩個技能、共用 runtime、Ruby 橋接器、安裝工具及 MIT 授權。Python、Shapely、Matplotlib 與原生依賴須依 [README](../README.md#requirements) 另行安裝；Release 提供本目錄下載連結。

```powershell
Get-FileHash ./dwg-skp-skills-v0.3.0.zip -Algorithm SHA256
```

歷史 `v0.2.0` 與 `v0.2.1` 的封存與標籤保留；升級時請使用 `v0.3.0` 成對更新。
