#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DWD ICON 数据层：下载 GRIB2、解包、非结构网格 -> 0.25° 规则网格重映射。

数据源（DWD Open Data v1，公开、无需注册）：
  https://opendata.dwd.de/weather/nwp/v1/m/icon/p/{PARAM}/r/{run}/s/PT###H00M.grib2
  气压层：
  https://opendata.dwd.de/weather/nwp/v1/m/icon/p/{PARAM}/lvt1/100/lv1/{Pa}/r/{run}/s/PT###H00M.grib2

ICON 全球模式输出在二十面体非结构网格上（2 949 120 个点）。本模块用
CLAT/CLON 两个字段取得每个点的经纬度，建立 KDTree，把任意字段最近邻
映射到 0.25° 规则网格，供绘图代码直接使用。
"""

from __future__ import annotations

import os
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent
CACHE = BASE / "_cache"
GRIB_CACHE = CACHE / "grib"
GRID_INDEX = CACHE / "grid_index.npz"

DWD_BASE = os.environ.get("ICON_DWD_BASE", "https://opendata.dwd.de/weather/nwp/v1/m/icon/p")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36"

# 目标规则网格（覆盖华南与东亚两个图幅，留 0.5° 余量）
RES = 0.25
LON_MIN, LON_MAX = 79.5, 140.5
LAT_MIN, LAT_MAX = -0.5, 50.5

# 单层场：内部名 -> DWD 参数名
PARAM_2D = {
    "2t": "T_2M",
    "2d": "TD_2M",
    "msl": "PMSL",
    "tcc": "CLCT",
    "tcw": "TQV",
    "10u": "U_10M",
    "10v": "V_10M",
    "tp": "TOT_PREC",
    "cape": "CAPE_ML",
    "gust": "VMAX_10M",
}

# 气压层场：内部名 -> DWD 参数名（ICON 在气压层只给相对湿度，不给比湿）
PARAM_PL = {
    "t": "T",
    "rh": "RELHUM",
    "u": "U",
    "v": "V",
    "gh": "FI",
}

_SSL_CTX = None
_SSL_LOCK = threading.Lock()
_DECODE_LOCK = threading.Lock()


def ssl_context() -> ssl.SSLContext:
    global _SSL_CTX
    with _SSL_LOCK:
        if _SSL_CTX is None:
            ctx = ssl.create_default_context()
            try:
                import certifi
                ctx = ssl.create_default_context(cafile=certifi.where())
            except Exception:
                pass
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            _SSL_CTX = ctx
    return _SSL_CTX


def step_token(step: int) -> str:
    return "PT%03dH%02dM.grib2" % (step, 0)


def _run_token(run_dt) -> str:
    return run_dt.strftime("%Y-%m-%dT%H%%3A00")


def url_2d(param: str, run_dt, step: int) -> str:
    return "%s/%s/r/%s/s/%s" % (DWD_BASE, param, _run_token(run_dt), step_token(step))


def url_pl(param: str, level_hpa: int, run_dt, step: int) -> str:
    return "%s/%s/lvt1/100/lv1/%d/r/%s/s/%s" % (
        DWD_BASE, param, int(level_hpa) * 100, _run_token(run_dt), step_token(step))


def http_head(url: str, timeout: int = 40) -> bool:
    req = urllib.request.Request(url, headers={"User-Agent": UA}, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


_TLS = threading.local()


def _session():
    """每个线程复用一个 requests.Session（keep-alive），避免每个文件重开 TLS。"""
    s = getattr(_TLS, "s", None)
    if s is None:
        import requests
        from urllib3 import disable_warnings
        from urllib3.exceptions import InsecureRequestWarning
        disable_warnings(InsecureRequestWarning)
        s = requests.Session()
        s.headers.update({"User-Agent": UA})
        s.verify = False
        _TLS.s = s
    return s


def download(url: str, dest: Path, retries: int = 3, timeout=(20, 90)) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 1000:
        return dest
    last = None
    for attempt in range(retries):
        try:
            tmp = dest.with_name(dest.name + ".%d.part" % threading.get_ident())
            with _session().get(url, stream=True, timeout=timeout) as resp:
                resp.raise_for_status()
                expect = int(resp.headers.get("Content-Length") or 0)
                got = 0
                with open(tmp, "wb") as fh:
                    for chunk in resp.iter_content(1 << 20):
                        if chunk:
                            fh.write(chunk)
                            got += len(chunk)
            if expect and got != expect:
                raise IOError("长度不符：%d/%d" % (got, expect))
            os.replace(tmp, dest)
            return dest
        except Exception as exc:  # noqa: BLE001
            last = exc
            code = getattr(getattr(exc, "response", None), "status_code", None)
            if code in (403, 404):
                raise
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("下载失败：%s（%s）" % (url, last))


def read_values(path: Path) -> np.ndarray:
    """解包 GRIB2 第一个消息，返回一维 float32（非结构网格顺序）。"""
    import eccodes
    with _DECODE_LOCK:
        with open(path, "rb") as fh:
            gid = eccodes.codes_grib_new_from_file(fh)
            if gid is None:
                raise RuntimeError("空 GRIB：%s" % path)
            try:
                vals = eccodes.codes_get_values(gid).astype(np.float32)
                try:
                    missing = float(eccodes.codes_get(gid, "missingValue"))
                except Exception:
                    missing = 9999.0
            finally:
                eccodes.codes_release(gid)
    vals[vals >= missing - 0.01] = np.nan
    return vals


# ---------------------------------------------------------------- 网格重映射
def _xyz(lat, lon):
    la = np.deg2rad(np.asarray(lat, dtype=np.float64))
    lo = np.deg2rad(np.asarray(lon, dtype=np.float64))
    return np.column_stack([np.cos(la) * np.cos(lo),
                            np.cos(la) * np.sin(lo),
                            np.sin(la)])


def target_grid():
    lat = np.arange(LAT_MIN, LAT_MAX + 1e-9, RES, dtype=np.float32)
    lon = np.arange(LON_MIN, LON_MAX + 1e-9, RES, dtype=np.float32)
    return lat, lon


def build_index(run_dt, force: bool = False):
    """构建/载入 目标网格点 -> ICON 网格点 的最近邻索引。"""
    lat_t, lon_t = target_grid()
    if GRID_INDEX.is_file() and not force:
        data = np.load(GRID_INDEX)
        if data["idx"].size == lat_t.size * lon_t.size:
            return data["idx"].reshape(lat_t.size, lon_t.size), lat_t, lon_t
    from scipy.spatial import cKDTree

    clat = download(url_2d("CLAT", run_dt, 0), GRIB_CACHE / ("CLAT_%s.grib2" % run_dt.strftime("%Y%m%d%H")))
    clon = download(url_2d("CLON", run_dt, 0), GRIB_CACHE / ("CLON_%s.grib2" % run_dt.strftime("%Y%m%d%H")))
    lat_s = read_values(clat)
    lon_s = read_values(clon)
    tree = cKDTree(_xyz(lat_s, lon_s))
    lon2, lat2 = np.meshgrid(lon_t, lat_t)
    _, idx = tree.query(_xyz(lat2.ravel(), lon2.ravel()), k=1, workers=-1)
    idx = idx.reshape(lat_t.size, lon_t.size).astype(np.int32)
    CACHE.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(GRID_INDEX, idx=idx, lat=lat_t, lon=lon_t)
    return idx, lat_t, lon_t


_INDEX = None


def remap(values: np.ndarray, idx: np.ndarray) -> np.ndarray:
    out = values[idx]
    if np.isnan(out).any():
        from scipy import ndimage
        mask = np.isnan(out)
        ind = ndimage.distance_transform_edt(mask, return_distances=False, return_indices=True)
        out = out[tuple(ind)]
    return out.astype(np.float32)


def _load(url: str, path: Path, idx) -> np.ndarray:
    last = None
    for attempt in range(3):
        if attempt:
            try:
                path.unlink()
            except OSError:
                # 旧文件被占用：换一个新文件名，强制重下
                path = path.with_name(path.name + ".retry%d" % attempt)
        download(url, path)
        try:
            return remap(read_values(path), idx)
        except Exception as exc:  # noqa: BLE001  文件损坏 -> 删掉重下
            last = exc
            time.sleep(0.5)
    raise RuntimeError("解码失败：%s（%s）" % (path.name, last))


def field_2d(name: str, run_dt, step: int, idx) -> np.ndarray:
    path = GRIB_CACHE / ("%s_%s_%03d.grib2" % (PARAM_2D[name], run_dt.strftime("%Y%m%d%H"), step))
    try:
        return _load(url_2d(PARAM_2D[name], run_dt, step), path, idx)
    except Exception:
        if name == "tp":      # 起报时次降水累积为空
            return np.zeros(idx.shape, dtype=np.float32)
        raise


def field_pl(name: str, level_hpa: int, run_dt, step: int, idx) -> np.ndarray:
    path = GRIB_CACHE / ("%s_%d_%s_%03d.grib2" % (PARAM_PL[name], level_hpa,
                                                 run_dt.strftime("%Y%m%d%H"), step))
    return _load(url_pl(PARAM_PL[name], level_hpa, run_dt, step), path, idx)


def cleanup_grib(keep: int = 0) -> None:
    if keep <= 0:
        for p in GRIB_CACHE.glob("*.grib2"):
            try:
                p.unlink()
            except OSError:
                pass
