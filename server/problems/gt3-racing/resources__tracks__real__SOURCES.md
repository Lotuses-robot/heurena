# 现实赛道数据来源与再分发

本目录提供四条现实赛道的核心 `TrackDefinition` JSON，以及生成这些 JSON 所需的源数据副本、校验报告、许可证文本与署名说明。数据获取日期为 2026-11-29（UTC）。

## 文件

| 路径 | 内容 |
| --- | --- |
| `spa.json`、`monza.json`、`nurburgring_gp.json`、`nordschleife.json` | `core/track.hpp` 中 `load_track_definition` 直接加载的赛道定义 |
| `index.json` | 赛道清单、显示名、点数、长度、起终点与 checkpoint 约定 |
| `source/` | 四份源 CSV、各 `meta.json`、`sources.md`、`verify.md`、TUM 的 LICENSE 与 README、ODbL-1.0 全文、Copernicus EU-DEM 署名与政策说明 |
| `tools/build_real_tracks.py` | 由 `source/` 重建上述 JSON 与 `index.json` 的脚本 |

重建命令：

```sh
python tools/build_real_tracks.py
```

默认从本目录的 `source/` 读取四份 CSV 与各自 `meta.json`，输出到 `tracks/real`。`--source` 可指向另一份 trackdata 根目录，`--output` 可改输出目录。源目录中的 TUM 许可证与 README 可位于 `tumftm/` 或 `raw/tumftm/`；当 `source` 等于 `<output>/source` 时，脚本跳过源副本复制。

## JSON 约定

- 中心线沿闭合水平弧长重采样到约 5 m 间距：点数取 `round(源闭合水平长度 / 5)`，步长为源长度除以点数；相邻输出点的水平距离约 4.91–5.00 m。重采样包含末点到首点的闭合段，不重复首点。
- `position_m` 的 x、y 取重采样点的水平坐标，按 6 位小数输出；z 先按水平弧长线性插值到重采样点，再做 5 点闭环移动平均（约 25 m 窗口），按 4 位小数输出。
- `left_width_m`、`right_width_m` 由源 CSV 的 `w_left_m`、`w_right_m` 线性插值到重采样点，按 3 位小数输出；`bank_rad` 为 0，左右 `shoulder_m` 为 1.5。
- `road_mu` 为 1.0，`shoulder_mu_scale` 为 0.72（核心默认值），`surfaces` 为空。
- `start_finish_s_m` 为 0，位于重采样后的第 0 点。圈向与 CSV 行序一致。源数据未定义正式起终点线。
- 重采样后末点到首点的闭合段约等于一个步长，由核心隐式补上。Nordschleife 源 CSV 的闭合段为 202.027 m，已在重采样中展开为约 5 m 间隔。
- `checkpoints_s_m` 为 `length_3d_m`（重采样后闭合三维折线长度）的 25%、50%、75%，从起点沿行进方向严格递增。

`index.json` 的 `length_m` 是源 CSV 的闭合水平中心线长度，与 `source/verify.md` 和 `meta.json` 口径一致；`centerline_length_m` 是重采样后输出的闭合水平折线长度，因重采样未保留源折线的每个顶点而略小于 `length_m`；`length_3d_m` 是重采样后输出的闭合三维折线长度，checkpoint 以其为基准。核心 Track 的内部弧长为三维 Hermite 采样结果，与 `length_3d_m` 略有差异。

## 数据来源

| 赛道 | 中心线与宽度 | 高程 | 地理参考 |
| --- | --- | --- | --- |
| Spa-Francorchamps | TUMFTM/racetrack-database | EU-DEM v1.1 | OSM raceway 环形状对齐 |
| Monza | TUMFTM/racetrack-database | EU-DEM v1.1 | OSM raceway 环形状对齐 |
| Nürburgring Grand-Prix-Strecke | TUMFTM/racetrack-database | EU-DEM v1.1 | OSM raceway 环形状对齐 |
| Nürburgring Nordschleife | OpenStreetMap relation 38566 | EU-DEM v1.1 | OSM 原生经纬度 |

### TUMFTM/racetrack-database

- 仓库：<https://github.com/TUMFTM/racetrack-database>
- 提交：`e59595d1f3573b30d1ded6a08984935b957688e0`（2021-09-18T14:28:20Z）
- 许可证：GNU Lesser General Public License v3.0（LGPL-3.0）
- 使用文件：`tracks/Spa.csv`、`tracks/Monza.csv`、`tracks/Nuerburgring.csv`，对应本目录的 `spa`、`monza`、`nurburgring_gp`
- 原始文件校验和、下载路径与处理步骤：`source/sources.md`

`source/<slug>/<slug>.csv` 是经 `gt3-trackdata` 项目处理后的 CSV，含 OSM 对齐得到的 `lat,lon` 与 EU-DEM 采样得到的 `z_m`，其字节与 TUM 上游 `tracks/*.csv` 原始文件不同。原始文件校验和以 `source/sources.md` 为准。

上游说明：中心线源自 OpenStreetMap GPS 点并做过平滑，可能不再严格位于路面中央；宽度由卫星影像处理算法提取，精度随地点变化。

### OpenStreetMap

- 版权页：<https://www.openstreetmap.org/copyright>
- 许可证：Open Data Commons Open Database License 1.0（ODbL-1.0），<https://opendatacommons.org/licenses/odbl/1-0/>
- 署名：`© OpenStreetMap contributors`

Spa、Monza、Nürburgring GP 的 `lat,lon` 由 TUM 局部坐标对齐 OSM raceway 环后反投影得到，中心线几何仍来自 TUM。Nordschleife 的中心线、经纬度与宽度全部来自 OSM relation 38566（关系版本 59，最后编辑 2026-10-24T19:53:06Z）：53 个 `highway=raceway` way、1067 个节点，宽度取各 way 的 `width` 标签并均分为左右宽。该关系在 OSM 中首末节点相同。

### EU-DEM v1.1（Copernicus）

- 服务：OpenTopoData 公共 API，<https://api.opentopodata.org/v1/eudem25m>
- 数据集：EU-DEM v1.1，25 m 分辨率
- 垂直基准：EVRS2000 正高，与 WGS84 椭球高存在基准差
- 精度：数据集文档标称 ±7 m RMSE
- 许可：Copernicus 数据与信息政策 Regulation (EU) No 1159/2013

源 CSV 的 `z_m` 由 EU-DEM 沿赛道按 25 m 间隔采样、再按弧长线性插值得到；本目录的 JSON 先把中心线重采样到约 5 m（z 同步线性插值），再做 5 点闭环移动平均。

### SRTM 30 m

NASA/USGS SRTMGL1，公有领域，仅用于 `source/verify.md` 中的交叉校验，未进入生成物。

## 从源 CSV 到 JSON 的修改

1. 枚举 `source/<slug>/<slug>.csv` 的全部中心线行，保留 x、y、z、左右宽；校验列数、有限值与正宽度。
2. 计算含闭合段在内的源水平弧长，与 `meta.json` 的 `length_m` 校核。
3. 按约 5 m 间距重采样闭合环：`n = round(源长度 / 5)`，步长为源长度除以 `n`；在源折线上线性插值 x、y、z 与左右宽，末段包含末点到首点的闭合段。
4. 对重采样后的 z 做 5 点闭环移动平均（约 25 m），环绕首尾；x、y、宽度不做平滑。
5. 写入固定小数位与固定键序的 JSON：位置 x/y 6 位、z 4 位、宽度与肩宽 3 位。同一输入重复运行产生相同字节。
6. 由重采样后的闭合三维折线长度 `length_3d_m` 计算 25%、50%、75% 三个 checkpoint；同时按相邻输出点计算最大上坡、最大下坡与超过 40% 的段数，写入 `index.json`。
7. 重新读取生成物，校验顶层与采样点字段、相邻间距、水平/三维长度、坡度、高程范围、gate 顺序与范围。

## 再分发义务

生成物同时包含 TUM、OSM 与 Copernicus 三类来源的派生数据，再分发时需同时满足以下要求。

### LGPL-3.0（TUM）

- 附带许可证文本与版权声明：`source/tumftm/LICENSE`、`source/tumftm/README.md`。
- 说明修改：本文件的「从源 CSV 到 JSON 的修改」与 `source/sources.md` 记录的中间处理。
- 提供对应源代码：本目录的源 CSV、`tools/build_real_tracks.py` 与上游固定提交的仓库地址。
- TUM 中心线源自 OpenStreetMap 的部分同时受 ODbL 约束。

### ODbL-1.0（OpenStreetMap）

- 以显著方式署名 `© OpenStreetMap contributors`。
- ODbL-1.0 全文：`source/odbl-1.0.txt`，取自 <https://opendatacommons.org/licenses/odbl/odbl-10.txt>（许可页面 <https://opendatacommons.org/licenses/odbl/1-0/>）。
- 公开分发的派生数据库按 ODbL-1.0 或兼容许可提供；本目录由 OSM 几何派生的中心线、经纬度与 Nordschleife 宽度属于该派生数据库。
- 保留许可证与版权声明。
- 不得对 OSM 数据附加额外法律限制。

### Copernicus（EU-DEM）

- 署名与数据政策说明：`source/copernicus-eudem-notice.md`；法规全文以该文件中的 EUR-Lex 链接为准，本目录不附带法规全文。
- 向公众说明高程来自 Copernicus EU-DEM v1.1，并说明经过 25 m 采样、弧长插值、中心线重采样到约 5 m 与 5 点平滑。
- 不得暗示欧盟或欧洲环境署对本项目背书。
- 高程数据所有权归欧盟。

## 已知限制

- 高程来自 25 m 网格，标称 ±7 m RMSE；重采样后 5 点平滑（约 25 m）降低相邻采样跳变，不提高绝对精度。平滑后范围见 `index.json` 的 `elevation_range_m`。
- 重采样不保留源折线的每个顶点，输出闭合水平长度比源长度短：Spa 1.131 m、Monza 1.068 m、Nürburgring GP 0.337 m、Nordschleife 4.488 m（约 0.02%）；`length_m` 仍记录源长度并与 `verify.md`/`meta.json` 一致。
- 重采样后相邻水平间距约 4.91–5.00 m；Nordschleife 源 CSV 的 0.76–542.7 m 不均匀采样已消除。
- 平滑后按输出相邻段计算的最大坡度：Spa +15.25%/-23.94%、Monza +7.08%/-8.55%、Nürburgring GP +14.00%/-11.46%、Nordschleife +21.21%/-21.81%；超过 40% 的段数均为 0。核心按 1 m 采样复核为 Spa +15.29%/-24.05%、Monza +7.10%/-8.58%、Nürburgring GP +14.16%/-11.53%、Nordschleife +21.47%/-21.85%，超过 40% 的段数均为 0。
- checkpoint 以 `length_3d_m` 为基准。Nordschleife 核心运行时弧长 20792.258 m，与 `length_3d_m` 差 1.586 m；第三个 checkpoint 15593.004 m 与核心 75% 位置 15594.194 m 相差 -1.190 m。
- TUM 三条赛道的中心线是形状对齐结果，对齐 RMS 分别为 Spa 1.04 m、Monza 0.72 m、Nürburgring GP 1.45 m；横向定位以 TUM 原始 x、y 为准。
- Nordschleife 闭合水平长度 20746.161 m，官方值 20832 m，短 85.8 m（-0.41%）。OSM 关系闭合且 53 个 way 方向一致；差异来自节点采样对急弯的弦化与官方长度基准。
- Nordschleife 的源 CSV 使用原始 OSM 节点，相邻采样间隔中位数约 10 m，最大 542.7 m；输出已重采样到约 5 m，该不均匀性不进入 JSON。
- Nordschleife 的 OSM 关系首末节点相同；导出 CSV 去掉重复首点，末点到首点的水平距离为 202.027 m、z 差 3.06 m，按闭合段处理。重采样后该段展开为约 5 m 间隔。`source/nordschleife/meta.json` 的 `closure_gap_m`、`elevation.z_at_closure_m`、`anomalies.z_closure_difference_m` 与 `source/verify.md` 的首末点/闭合处 z 差已按导出 CSV 修正；上游 trackdata 原始副本仍记录 0.0。
- 宽度由源宽度线性插值到重采样点；源顶点未被采样时极值会略变。
- Nordschleife 的宽度来自 OSM `width` 标签，7.0–12.0 m 总宽均分为左右宽，未反映左右不对称或局部变化。
- TUM 三条赛道的宽度来自卫星影像估计，上游未给出逐点精度。
