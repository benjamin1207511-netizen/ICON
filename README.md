# BAMC ICON 华南预报

以 **DWD ICON 全球模式**为基础的轻量预报图站点：16 类产品，每天 **00Z / 12Z** 两个起报场，
从 +24h 到 +180h 每 6 小时一帧，共 27 帧。后端纯 Python 标准库，图像为预生成 PNG，
更新时热切换，站点无需重启。

![站点预览](docs/preview.png)

## 快速开始

```bash
pip install -r requirements.txt      # numpy / matplotlib / cartopy / eccodes / scipy / requests

python icon_chart.py --run 2026-12-04T12:00    # 下载 + 出图（约 12 分钟，2 GB）
python server.py --port 8788                   # 打开 http://127.0.0.1:8788
```

不指定 `--run` 时自动挑选最新一个已补齐到 +180h 的 00Z / 12Z 场次。
只更新部分产品：`--products t2m,h500,cape`。

## 产品

| 产品 id | 内容 |
|---|---|
| `icon-southchina` | 华南 · 6h 降雨 + 500hPa 高度 + 850hPa 风 |
| `icon-southchina-ea` | 东亚 · 同上 |
| `icon-t2m` | 2m 气温 |
| `icon-h500` / `icon-h500-ea` | 500hPa 高度与风（华南 / 东亚） |
| `icon-rain24` | 24h 降水 |
| `icon-mslp` | 海平面气压 |
| `icon-wind10` / `icon-wind925` | 10m 风 / 925hPa 风 |
| `icon-gust24` | 24h 最大阵风（ICON `VMAX_10M` 24h 窗口极大） |
| `icon-cape` | 对流有效位能（ICON `CAPE_ML`） |
| `icon-kindex` | K 指数（由 850/700/500hPa 温度与相对湿度计算） |
| `icon-pwat` | 整层可降水量（ICON `TQV`） |
| `icon-rh2m` / `icon-rh500` | 2m / 500hPa 相对湿度 |
| `icon-cloud` | 总云量 |

每个产品另有一张 **14 帧总览**（+24h…+180h 每 12 小时，5×4 拼图），页面上一键切换。

## 数据来源与处理

数据来自 **DWD Open Data v1**，GRIB2 直连，不经过 Open-Meteo 或任何第三方 API：

```
2D 场：   https://opendata.dwd.de/weather/nwp/v1/m/icon/p/{PARAM}/r/{run}/s/PT###H00M.grib2
气压层场： https://opendata.dwd.de/weather/nwp/v1/m/icon/p/{PARAM}/lvt1/100/lv1/{Pa}/r/{run}/s/PT###H00M.grib2
```

ICON 全球场在**二十面体非结构网格**（2 949 120 点）上，不是规则经纬网格。流程：

1. 下载 `CLAT` / `CLON` 两个字段，得到每个网格点的经纬度；
2. 把这些点转成单位球坐标建 `cKDTree`；
3. 目标 0.25° 规则网格（东经 79.5–140.5、北纬 -0.5–50.5）上每个点查最近邻，
   索引缓存到 `_cache/grid_index.npz`，之后每个字段只做一次数组取值；
4. 缺测点用最近有效值填补。

与 AIFS 版的差异（仅数据层，绘图代码与版式完全一致）：

| 项目 | AIFS 版 | ICON 版 |
|---|---|---|
| 数据源 | ECMWF Open Data | DWD Open Data v1 |
| 网格 | 原生 0.25° | 非结构网格 → 0.25° 最近邻 |
| 时效 | +24…+240h，37 帧 | +24…+180h，27 帧 |
| CAPE | 由 T/q 廓线自算 SB-CAPE | 直接用 `CAPE_ML` |
| 阵风 | 10m 风 ×1.5 估算 | `VMAX_10M` 24h 极大 |
| K 指数 | 850/700/500 的 T、q | 气压层无比湿，用 `RELHUM` 反算露点 |

> 数据版权：© Deutscher Wetterdienst (DWD)，Open Data 按 **CC BY 4.0** 提供。
> 转载图片时请保留来源标注。

## 更新与部署

```bash
python auto_update.py          # 常驻：每 30 分钟检查一次 00Z / 12Z，补齐 +180h 才构建
```

更新器先把新一场图构建到 `icon_build/`，校验产品数与帧数后再逐产品原子替换
`icon/manifest.json`，最后清理旧图——页面不会出现半套数据。

- Windows：`start.bat` 起站点，`start_auto_update.bat` 起更新器；
  `install_auto_update_task.bat` 注册计划任务。
- Linux：`deploy/` 下有 systemd service 与 timer 模板（路径需按实际部署改）。
- 公网：把 `icon/` 与 `public/` 交给 nginx 静态托管亦可，`server.py` 只是自带的轻量服务。

## 目录结构

```
icon-prediction/
├─ icon_data.py        # DWD 下载、GRIB 解包、非结构网格重映射
├─ icon_chart.py       # 产品配置 + 数据层替换，调用绘图引擎
├─ icon_engine.py      # 绘图 / 产品 / 总览引擎（由 AIFS 版改造）
├─ server.py           # 站点后端（标准库 http.server）
├─ auto_update.py      # 自动更新：构建 → 校验 → 原子发布
├─ anti_bot.py         # 会话 Cookie、限速、UA 过滤、防盗链
├─ public/             # 前端（原生 HTML/CSS/JS）
├─ icon/               # 生成的 PNG 与 manifest（不入库）
└─ _cache/             # 每步 npz 与网格索引（不入库）
```

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `PORT` | 8788 | 站点端口 |
| `SITE_HOST` | 127.0.0.1 | 监听地址，公网填 `0.0.0.0` |
| `ICON_DWD_BASE` | DWD 官方地址 | 换成镜像时用 |
| `AIFS_FETCH_WORKERS` | 4 | 下载并发 |
| `AIFS_RENDER_MODE` | auto | `process` / `thread` / `serial` |
| `ANTIBOT_LOG` | 1 | 设为 0 关闭拦截日志 |

## 声明

本项目为宝安中学气象社（BAMC）内部与教学用途的预报展示工具，**不是官方预报**；
预报结论以中央气象台、广东省气象局发布为准。代码与页面素材为本项目原创，
模式数据版权归 DWD 所有。
