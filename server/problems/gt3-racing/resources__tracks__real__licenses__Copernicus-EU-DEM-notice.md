# Copernicus EU-DEM 署名与数据政策说明

本文件说明 `tracks/real` 中高程数据的来源、署名与修改，不包含法规全文；法规全文以文末 EUR-Lex 链接为准。

## 数据

- 数据集：EU-DEM v1.1
- 分辨率：25 m
- 垂直基准：EVRS2000 正高
- 获取服务：OpenTopoData 公共 API，<https://api.opentopodata.org/v1/eudem25m>
- 数据集说明：<https://www.opentopodata.org/datasets/eudem/>
- 数据所有权：European Union

## 政策依据与全文链接

- Copernicus Land Monitoring Service 数据政策：<https://land.copernicus.eu/en/data-policy>
- Copernicus Land Monitoring Service 数据使用条款：<https://land.copernicus.eu/en/faq/data-use-terms-and-conditions>
- Commission Delegated Regulation (EU) No 1159/2013，源数据文档记录的依据：<https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:32013R1159>
- Regulation (EU) 2021/696，EU Space Programme 框架：<https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:32021R0696>

## 使用条件

OpenTopoData 的 EU-DEM 数据集页记录 Copernicus 的以下条件：

> Access to data is based on a principle of full, open and free access as established by the Copernicus data and information policy Regulation (EU) No 1159/2013 of 12 July 2013. This regulation establishes registration and licensing conditions for GMES/Copernicus users. Free, full and open access to this data set is made on the conditions that:
>
> When distributing or communicating Copernicus dedicated data and Copernicus service information to the public, users shall inform the public of the source of that data and information.
>
> Users shall make sure not to convey the impression to the public that the user's activities are officially endorsed by the Union.
>
> Where that data or information has been adapted or modified, the user shall clearly state this.
>
> The data remain the sole property of the European Union. Any information and data produced in the framework of the action shall be the sole property of the European Union. Any communication and publication by the beneficiary shall acknowledge that the data were produced "with funding by the European Union".

## 署名文本

由 Copernicus Land Monitoring Service 信息生成或修改的产品，推荐使用：

- `Generated using European Union's Copernicus Land Monitoring Service information`
- 发布物：`This publication has been prepared using European Union's Copernicus Land Monitoring Service information`

本目录的赛道 JSON 属于修改后的衍生数据，再分发时应使用上句并同时说明下列修改。

## 本目录的修改

1. 沿每条赛道中心线按约 25 m 间隔采样 EU-DEM v1.1 高程。
2. 按弧长线性插值到每个中心线采样点，写入源 CSV 的 `z_m`。
3. 生成 `TrackDefinition` JSON 时先把中心线按水平弧长重采样到约 5 m 并线性插值 `z_m`，再对重采样后的 z 做 5 点闭环移动平均，环绕首尾。

## 非背书声明

欧盟、欧洲环境署与 Copernicus 未参与本项目，也未对本项目、生成数据或竞赛活动作出背书。本文件是署名与政策说明，不构成法律意见。
