#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DWD ICON 全球模式 · 华南/东亚预报图（16 类产品）。

与 aifs-prediction 使用同一套绘图引擎（aifs_chart.py），只把数据层换成
DWD Open Data v1 的 ICON 全球场：
  - 起报场只取 00Z / 12Z；
  - 预报时效 24–180 h，每 6 h 一帧；
  - 二十面体非结构网格 -> 0.25° 规则网格（最近邻），见 icon_data.py。

用法：
  python icon_chart.py                       # 自动选最新完整场次
  python icon_chart.py --run 2026-12-04T12:00
  python icon_chart.py --products t2m,h500
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import icon_engine as A        # 绘图 / 产品 / 总览引擎（AIFS 引擎的 ICON 化副本）
import icon_data as D           # ICON 数据层

# ---------------------------------------------------------------- 配置覆盖
A.OUT_DIR = HERE / "icon"
A.CACHE_DIR = HERE / "_cache" / "steps"
A.LEADS = list(range(24, 181, 6))            # +24 … +180 h
A.OVERVIEW_LEADS = list(range(24, 181, 12))
A.COMPLETE_STEP = 180
A.EXTRA_STEPS = [0, 6, 12, 18]
A.BOX = {"west": D.LON_MIN, "east": D.LON_MAX, "south": D.LAT_MIN, "north": D.LAT_MAX}
A.RUN_HOURS = (0, 12)

A.SFC_PARAMS = list(D.PARAM_2D)              # 10 个单层场
A.PL_PARAMS = {
    925: ["u", "v"],
    850: ["t", "rh", "u", "v"],
    700: ["t", "rh"],
    500: ["t", "rh", "u", "v", "gh"],
}

_SRC = "DWD ICON Global (Open Data v1)"


def _icon_products():
    out = {}
    for key, spec in A.PRODUCTS.items():
        s = dict(spec)
        s["prefix"] = spec["prefix"].replace("aifs_", "icon_")
        s["title"] = spec["title"].replace("AIFS", "ICON")
        if key == "combined":
            s["title"] = "500hPa Height & 850hPa Wind & 6h Rainfall"
        out[key] = s
    out["cape"]["note"] = "CAPE_ML from ICON"
    out["gust24"]["note"] = "24h max of ICON VMAX_10M"
    return out


A.PRODUCTS = _icon_products()
A.ALL_PRODUCTS = list(A.PRODUCTS)

os.environ.setdefault("AIFS_RENDER_MODE", "thread")

_G0 = 9.80665
_INDEX = None
_INDEX_LOCK = __import__("threading").Lock()


# ---------------------------------------------------------------- 下载与派生
def _idx(run_dt):
    global _INDEX
    if _INDEX is None:
        with _INDEX_LOCK:
            if _INDEX is None:
                idx, lat_t, lon_t = D.build_index(run_dt)
                A.LAST_GRID = {"lat": lat_t, "lon": lon_t}
                _INDEX = idx
    return _INDEX


def fetch_fields(run_dt, step, sfc, pl):
    idx = _idx(run_dt)
    fields = {}
    for name in sfc:
        fields[(name, 0)] = D.field_2d(name, run_dt, step, idx)
    for level, names in pl.items():
        for name in names:
            fields[(name, level)] = D.field_pl(name, level, run_dt, step, idx)
    return fields


def derive_frame(fields, step, history, grid):
    def arr(param, level=0):
        return fields[(param, level)].astype(np.float64)

    t2m = arr("2t") - 273.15
    td2m = arr("2d") - 273.15
    mslp = arr("msl") / 100.0
    tcc = np.clip(arr("tcc"), 0.0, 100.0)
    pwat = np.clip(arr("tcw"), 0.0, 500.0)
    gh500 = arr("gh", 500) / _G0

    u10, v10 = arr("10u"), arr("10v")
    u850, v850 = arr("u", 850), arr("v", 850)
    u925, v925 = arr("u", 925), arr("v", 925)
    u500, v500 = arr("u", 500), arr("v", 500)

    t850, rh850 = arr("t", 850), arr("rh", 850)
    t700, rh700 = arr("t", 700), arr("rh", 700)
    t500, rh500 = arr("t", 500), arr("rh", 500)

    def td_from_rh(t_k, rh):
        e = np.clip(rh / 100.0, 0.001, 1.0) * A.sat_vapor_pressure(t_k)
        return A.dewpoint_from_vapor(e) - 273.15

    rh2m = np.clip(
        100.0 * A.sat_vapor_pressure(td2m + 273.15)
        / np.maximum(A.sat_vapor_pressure(t2m + 273.15), 1.0),
        0.0, 100.0,
    )
    rh500 = np.clip(rh500, 0.0, 100.0)
    td850 = td_from_rh(t850, rh850)
    td700 = td_from_rh(t700, rh700)
    kindex = (t850 - 273.15) - (t500 - 273.15) + td850 - ((t700 - 273.15) - td700)

    tp = arr("tp")
    tp_prev6 = history["tp"].get(step - 6)
    tp_prev24 = history["tp"].get(step - 24)
    rain6 = np.clip(tp - tp_prev6, 0.0, None) if tp_prev6 is not None else np.zeros_like(tp)
    rain24 = np.clip(tp - tp_prev24, 0.0, None) if tp_prev24 is not None else np.zeros_like(tp)

    spd10 = np.hypot(u10, v10)
    history["wind"][step] = spd10

    gust = arr("gust")
    gust_hist = history.setdefault("gust", {})
    gust_hist[step] = gust
    window = [gust_hist[s] for s in (step - 18, step - 12, step - 6, step) if s in gust_hist]
    gust24 = np.maximum.reduce(window) if window else np.zeros_like(gust)

    cape = np.clip(arr("cape"), 0.0, 8000.0)

    return {
        "rain6": rain6,
        "rain24": rain24,
        "gh500": gh500,
        "u850": u850, "v850": v850,
        "u500": u500, "v500": v500,
        "u925": u925, "v925": v925,
        "u10": u10, "v10": v10,
        "t2m": t2m,
        "mslp": mslp,
        "gust24": gust24,
        "cape": cape,
        "kindex": kindex,
        "pwat": pwat,
        "rh2m": rh2m,
        "rh500": rh500,
        "tcc": tcc,
        "tp": tp,
        "spd10": spd10,
    }


# ---------------------------------------------------------------- 起报场选择
def run_state(run_dt):
    if not D.http_head(D.url_2d("T_2M", run_dt, A.COMPLETE_STEP)):
        return "missing"
    if not D.http_head(D.url_2d("T_2M", run_dt, 0)):
        return "partial"
    return "full"


def latest_run(now=None):
    now = (now or datetime.now(A.UTC)).replace(minute=0, second=0, microsecond=0)
    anchor = now.replace(hour=12) if now.hour >= 12 else now.replace(hour=0)
    fallback = ""
    for offset in range(0, 120, 12):
        cand = anchor - timedelta(hours=offset)
        if cand.hour not in (0, 12):
            continue
        label = cand.strftime("%Y-%m-%dT%H:%M")
        A.log("检查 ICON 起报场 %s" % label)
        state = run_state(cand)
        if state == "full":
            A.log("使用起报场 %s" % label)
            return label
        if state == "partial":
            A.log("起报场 %s 尚未更新到 +%dh，跳过" % (label, A.COMPLETE_STEP))
            if not fallback:
                fallback = label
    if fallback:
        A.log("没有完整场次，回退到 %s（尾部时次可能偏短）" % fallback)
        return fallback
    raise RuntimeError("没有找到可用的 ICON 起报场")


# ---------------------------------------------------------------- 清单
def write_manifests(run_dt, out_dir, products, generated):
    import json
    for product_id in products:
        spec = A.PRODUCTS[product_id]
        domain_name = spec.get("domain", A.DEFAULT_DOMAIN)
        subdir = Path(out_dir) / spec["subdir"]
        frames = []
        for lead in A.LEADS:
            valid = run_dt + timedelta(hours=lead)
            stamp = valid.strftime("%Y%m%d%H")
            frames.append({
                "s": stamp,
                "valid_utc": valid.strftime("%Y-%m-%d %H:%M UTC"),
                "lead": lead,
                "file": spec["prefix"] + stamp + ".png",
            })
        manifest = {
            "product": product_id,
            "run": run_dt.strftime("%Y-%m-%d %H:%M UTC"),
            "run_iso": run_dt.isoformat(),
            "generated": generated,
            "source": _SRC,
            "model": "ICON",
            "resolution": "~13 km icosahedral, remapped to 0.25°",
            "region": {
                "west": A.DOMAINS[domain_name]["west"],
                "south": A.DOMAINS[domain_name]["south"],
                "east": A.DOMAINS[domain_name]["east"],
                "north": A.DOMAINS[domain_name]["north"],
            },
            "frames": frames,
        }
        subdir.mkdir(parents=True, exist_ok=True)
        (subdir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        A.log("已更新 %s" % (subdir / "manifest.json"))


A.fetch_fields = fetch_fields
A.derive_frame = derive_frame
A.latest_run = latest_run
A.run_state = run_state
A.write_manifests = write_manifests


if __name__ == "__main__":
    A.main()
