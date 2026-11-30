#!/usr/bin/env python3
"""下載環境部「環境保護許可管理系統(暨解除列管)對象基本資料」(EMS_S_01)，
篩出目前空污列管（IsAir 為是、且未空解列）的公私場所，輸出 data/moenv_sources.csv.gz。

用法：MOENV_API_KEY=... python scripts/build_moenv_sources.py data/moenv_sources.csv.gz
"""
import csv
import gzip
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

API = "https://data.moenv.gov.tw/api/v2/ems_s_01"
PAGE = 1000
YES = {"Y", "y", "是", "1", "TRUE", "True", "true", "V", "v"}


def pick(rec, *names):
    low = {k.lower(): v for k, v in rec.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, ""):
            return str(v).strip()
    return ""


class FetchError(Exception):
    pass


def _get(key, offset, flt=None, tries=6):
    """單頁下載：伺服器不穩（逾時/拒絕連線/重設）時以遞增間隔重試（30、60、90…秒）。"""
    params = dict(api_key=key, format="JSON", limit=PAGE, offset=offset)
    if flt:
        params["filters"] = flt
    for i in range(tries):
        try:
            r = requests.get(API, params=params, timeout=180)
            r.raise_for_status()
            js = r.json()
            recs = js.get("records", js) if isinstance(js, dict) else js
            if not isinstance(recs, list):
                raise FetchError(f"非預期回傳：{str(js)[:200]}")
            return recs, js
        except Exception as e:
            print(f"offset={offset} 第 {i + 1}/{tries} 次失敗：{str(e)[:160]}", file=sys.stderr)
            time.sleep(30 * (i + 1))
    raise FetchError(f"offset={offset} 連續 {tries} 次失敗")


def fetch_all(key):
    """先嘗試伺服器端只取空污列管（約 2 萬筆、二十多頁）；不支援時才逐頁抓全部（約 45 萬筆）。"""
    for flt in ("isair,EQ,Y", None):
        rows, offset = [], 0
        try:
            recs, js = _get(key, 0, flt, tries=2 if flt else 6)
        except FetchError:
            if flt:
                print(f"伺服器端篩選 {flt} 查詢失敗，改抓全部", file=sys.stderr)
                continue
            raise
        if flt and (not recs or any(str(r.get("isair", r.get("IsAir", ""))).upper() != "Y" for r in recs[:50])):
            print(f"伺服器端篩選 {flt} 無效，改抓全部", file=sys.stderr)
            continue
        print(f"篩選={flt}；欄位：{list(recs[0].keys()) if recs else '（無資料）'}；"
              f"total={js.get('total') if isinstance(js, dict) else '?'}")
        while True:
            rows += recs
            if len(recs) < PAGE:
                return rows
            offset += PAGE
            time.sleep(2)  # 放慢，避免被伺服器擋
            recs, js = _get(key, offset, flt)
    return []


def main(dst):
    key = os.getenv("MOENV_API_KEY", "").strip()
    if not key:
        raise SystemExit("未設定 MOENV_API_KEY")
    try:
        recs = fetch_all(key)
    except FetchError as e:
        # 環境部伺服器暫時不穩：保留 repo 內既有清單，不讓 workflow 失敗
        print(f"::warning::EMS_S_01 下載失敗（{e}），沿用既有 {dst}，下週會再自動更新")
        return
    isair_vals = {}
    out = []
    for r in recs:
        ia = pick(r, "IsAir")
        isair_vals[ia] = isair_vals.get(ia, 0) + 1
        if ia not in YES or pick(r, "AirReleaseDate"):
            continue
        try:
            lat, lon = float(pick(r, "WGS84Lat")), float(pick(r, "WGS84Lon"))
        except ValueError:
            continue
        if not (21.5 < lat < 26.5 and 118 < lon < 122.5):
            continue
        note = "；".join(x for x in [
            f"管編:{pick(r, 'EmsNo')}",
            f"行業:{pick(r, 'IndustryName')}" if pick(r, "IndustryName") else "",
            f"工業區:{pick(r, 'IndustryAreaName')}" if pick(r, "IndustryAreaName") else "",
            pick(r, "FacilityAddress")] if x)
        out.append([pick(r, "FacilityName") or "(未命名)", "空污列管公私場所", f"{lat:.6f}", f"{lon:.6f}", note])
    print(f"IsAir 值分布：{isair_vals}")
    print(f"全部 {len(recs)} 筆 → 空污列管且有座標 {len(out)} 筆")
    if not out:
        raise SystemExit("篩選後 0 筆，請檢查 IsAir 值分布（上方）")
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(dst, "wt", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["name", "category", "lat", "lon", "note"])
        w.writerows(out)
    meta = dict(built=datetime.now(timezone.utc).isoformat(timespec="minutes"), source="環境部 EMS_S_01",
                total_records=len(recs), air_listed=len(out))
    dst.with_name("moenv_sources.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                                        encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/moenv_sources.csv.gz")
