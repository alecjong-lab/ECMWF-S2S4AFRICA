"""
Builds, and keeps extending, two daily ERA5 wind archives:

  * the RMM archive: the 850 and 200 hPa zonal wind averaged over 15S-15N, the
    observed winds the RMM index (Wheeler and Hendon 2004, see mjo_rmm_index.py)
    needs next to the OLR of olr_obs_archive.py, for its EOFs / climatology /
    reforecast bias and as the lead-in in front of each forecast;
  * with --wind, the 30S-30N wind archive: u850, u200 and v850 at every latitude
    of the 1.5 degree grid, for the tropical-wave-filter skill (chc-skills),
    which filters winds as it does OLR and precipitation.

Both come from the same downloads. Two public, credential-free sources, picked
per day:

  * up to 2023-01-10: WeatherBench2's daily ERA5 on the 1.5 degree grid,
    u_component_of_wind / v_component_of_wind. 2006-2022 takes ~15 minutes for
    u alone, about twice that with v.
  * after that: ARCO-ERA5's raw files, one per day, variable and level of hourly
    0.25 degree analyses (gs://gcp-public-data-arco-era5/raw/date-variable-pressure_level/),
    which run up to ~5 days behind real time (ERA5T). ~45 MB per field and day:
    ~90 MB a day for the RMM archive (u850, u200), ~135 MB with --wind (+ v850),
    so only lead-in periods and the daily top-up should come from here. (The
    ARCO zarr store olr_obs_archive.py reads keeps all 37 levels of an hour in
    one 100 MB chunk, four times the download for a quarter of the hours.)

    python rmm_wind_archive.py --start 2006-01-01 --end 2023-01-10   # EOF / climatology period (WeatherBench2)
    python rmm_wind_archive.py --start 2026-05-01                    # lead-in period (ARCO)
    python rmm_wind_archive.py                                       # daily: extend to the latest ERA5T day
    python rmm_wind_archive.py --wind --start 2006-01-01 --end 2023-01-10   # 30S-30N archive, climatology
    python rmm_wind_archive.py --wind --start 2024-09-01                    # 30S-30N archive, lead-in
    python rmm_wind_archive.py --wind                                       # daily: extend both

A day is fetched when either archive asked for lacks it, and written to the ones
that lack it; days already in both are skipped. Without --start the run starts
the day after the earlier of the two archives' last days. An empty 30S-30N
archive is skipped with a note until it is built with --start. The years between
the climatology and the lead-in are not needed and can stay empty.
mjo_rmm_index.py needs the LEADIN_DAYS (see download_rmm_winds.py) before each
forecast; tropical-wave-filter needs about two years.

The RMM archive: one file per year, <OLR_OBS_DIR>/era5_u_15S15N_<YYYY>.nc
(default olr_obs/), holding `u850` and `u200` (time, longitude) in m s-1 on the
S2S longitudes (-180..178.5), plus a `source` (time) coordinate. The latitude
mean is the plain mean of the 21 rows 15N..15S of the 1.5 degree grid, as in
WH04. Kept in gs://africa-forecasting-data/era5/ with the OLR archive (see
olr_obs_archive.py).

The 30S-30N archive: one file per year, <WIND_OBS_DIR>/era5_wind_30S30N_<YYYY>.nc
(default wind_obs/), holding `u850`, `u200` and `v850` (time, latitude,
longitude) in m s-1 on the 1.5 degree S2S grid (latitude 30..-30, longitude
-180..178.5), plus `source`. Kept in gs://africa-forecasting-data/era5_wind/,
apart from era5/ so the workflows that only need the RMM archive don't download
it. Its rows 15N..15S average to the RMM archive's values.
"""

import argparse
import faulthandler
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import numpy as np
import xarray as xr

from olr_obs_archive import (LONS, OUT_DIR, WB2, WB2_LAST_DAY, _OFFSETS, _WEIGHTS, _gcs_exists, _gcs_url,
                             download, runs)

LEVELS = (850, 200)                                     # the RMM archive's u levels
LAT_MAX = 15                                            # the RMM archive's latitude mean
RMM_FIELDS = (("u", 850), ("u", 200))
WIND_FIELDS = (("u", 850), ("u", 200), ("v", 850))      # the 30S-30N archive
WIND_LAT = 30
WIND_LATS = np.linspace(WIND_LAT, -WIND_LAT, int(2 * WIND_LAT / 1.5) + 1)   # 30..-30, 1.5 degrees
WIND_DIR = os.environ.get("WIND_OBS_DIR", "wind_obs")
VARIABLES = {"u": "u_component_of_wind", "v": "v_component_of_wind"}
ARCO_RAW = "gcp-public-data-arco-era5/raw/date-variable-pressure_level"

# ARCO rows (0.25 degree, 90N first) under the 1.5 degree cells centred on
# 30N..30S: each cell is a 7-point box, edge points half weight (shared with the
# neighbouring cell), as olr_obs_archive.to_s2s_grid
_ROW0 = int((90 - WIND_LAT) / 0.25) - 3
_ROWS = slice(_ROW0, int((90 + WIND_LAT) / 0.25) + 4)
_LAT_W = np.zeros((len(WIND_LATS), _ROWS.stop - _ROWS.start))
for _i, _lat in enumerate(WIND_LATS):
    _LAT_W[_i, int(round((90 - _lat) / 0.25)) - _ROW0 + _OFFSETS] = _WEIGHTS / _WEIGHTS.sum()
_RMM_ROWS = np.abs(WIND_LATS) <= LAT_MAX + 1e-6         # the 21 rows 15N..15S

# The downloads run in parallel, but the netCDF/HDF5 C libraries are not
# thread-safe: concurrent reads crashed the daily top-up (double free / bus error)
_READ_LOCK = threading.Lock()


def field_name(field):
    return f"{field[0]}{field[1]}"


def rmm_from(x, fields):
    """(..., len(fields), lat, lon) 30S-30N fields -> (..., len(LEVELS), lon) RMM u means."""
    idx = [fields.index(("u", level)) for level in LEVELS]
    return x[..., idx, :, :][..., _RMM_ROWS, :].mean(axis=-2)


# ============================================================
# WeatherBench2 (daily, 1.5 degree, up to 2023-01-10)
# ============================================================

def fetch_wb2(days, fields):
    """Daily-mean 30S-30N winds, shape (len(days), len(fields), 41, 240), for consecutive days."""
    ds = xr.open_zarr(f"gs://{WB2}", storage_options={"token": "anon"}, chunks=None)
    loaded = {}
    for comp in dict.fromkeys(c for c, _ in fields):     # each chunk holds every level: read it once
        levels = [lev for c, lev in fields if c == comp]
        da = ds[VARIABLES[comp]].sel(time=slice(str(days[0]), str(days[-1])), level=levels)
        if da.sizes["time"] != len(days):
            raise RuntimeError(f"WeatherBench2 has {da.sizes['time']} of the {len(days)} days {days[0]} .. {days[-1]}")
        da = da.sel(latitude=slice(-WIND_LAT - 0.1, WIND_LAT + 0.1)).load()
        da = da.assign_coords(longitude=((da.longitude + 180) % 360) - 180).sortby("longitude")
        da = da.sortby("latitude", ascending=False).transpose("time", "level", "latitude", "longitude")
        np.testing.assert_allclose(da.latitude, WIND_LATS)
        np.testing.assert_allclose(da.longitude, LONS)
        for lev in levels:
            loaded[(comp, lev)] = da.sel(level=lev).values.astype(np.float32)
    return np.stack([loaded[f] for f in fields], axis=1)


# ============================================================
# ARCO-ERA5 raw files (hourly, 0.25 degree, up to ~5 days ago)
# ============================================================

def raw_url(day, field):
    comp, level = field
    return _gcs_url(f"{ARCO_RAW}/{day:%Y/%m/%d}/{VARIABLES[comp]}/{level}.nc")


def fetch_arco(day, fields):
    """Daily-mean 30S-30N winds on the 1.5 degree S2S grid, shape (len(fields), 41, 240),
    from the day's 24 hourly analyses (00..23 UTC, as WeatherBench2)."""
    lon_idx = (np.round((LONS % 360) / 0.25).astype(int)[:, None] + _OFFSETS) % 1440
    out = []
    for field in fields:
        for attempt in range(1, 4):
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "wind.nc")
                download(raw_url(day, field), path)
                try:
                    with _READ_LOCK, xr.open_dataset(path) as ds:
                        da = ds[field[0]].squeeze(drop=True)    # newer files carry a one-level dimension
                        assert da.shape == (24, 721, 1440) and da.latitude[0] == 90 and da.longitude[0] == 0
                        x = da.isel(latitude=_ROWS).values       # (hour, row, 1440)
                    break
                except OSError as e:                # a truncated download fails to open (HDF error)
                    if attempt == 3:
                        raise
                    print(f"  re-downloading {field_name(field)} {day}: unreadable ({e})", flush=True)
        if np.isnan(x).any():
            raise RuntimeError(f"ARCO's {field_name(field)} for {day} is incomplete")
        x = _LAT_W @ x.mean(axis=0)                     # (41, 1440)
        out.append(x[:, lon_idx] @ (_WEIGHTS / _WEIGHTS.sum()))
    return np.array(out, dtype=np.float32)


def latest_arco_day(fields):
    """Last day ARCO has released all the fields for."""
    day = date.today()
    while not all(_gcs_exists(raw_url(day, f).split("googleapis.com/")[1]) for f in fields):
        day -= timedelta(days=1)
    return day


# ============================================================
# Archive files
# ============================================================

ARCHIVES = {
    "rmm": {"dir": OUT_DIR, "prefix": "era5_u_15S15N_"},
    "wind": {"dir": WIND_DIR, "prefix": "era5_wind_30S30N_"},
}
COMMENT = ("source=wb2: WeatherBench2 era5_daily (conservative regrid); "
           "source=arco: ARCO-ERA5 raw hourly analyses, box-averaged from 0.25 degree")


def year_path(year, archive="rmm"):
    a = ARCHIVES[archive]
    return os.path.join(a["dir"], f"{a['prefix']}{year}.nc")


def archived_days(archive="rmm"):
    a = ARCHIVES[archive]
    days = set()
    if not os.path.isdir(a["dir"]):
        return days
    for fname in sorted(os.listdir(a["dir"])):
        if fname.startswith(a["prefix"]) and fname.endswith(".nc"):
            with xr.open_dataset(os.path.join(a["dir"], fname)) as ds:
                days.update(t.astype("datetime64[D]").astype(date) for t in ds.time.values)
    return days


def _merge_write(new, path):
    """Merge `new` into the yearly file at `path`, atomically."""
    if os.path.exists(path):
        with xr.open_dataset(path) as old:
            old = old.load()
        new = xr.concat([old, new], dim="time").sortby("time")
        new = new.isel(time=~new.get_index("time").duplicated(keep="last"))
    return new


def write_days(days, u, sources):
    """Merge RMM days (all in one year), u (day, level, lon), into that year's file, atomically."""
    new = xr.Dataset(
        {f"u{level}": (("time", "longitude"), u[:, i]) for i, level in enumerate(LEVELS)},
        coords={"time": np.array(days, dtype="datetime64[ns]"), "longitude": LONS,
                "source": ("time", np.array(sources, dtype=object))},
    )
    path = year_path(days[0].year)
    new = _merge_write(new, path)
    for level in LEVELS:
        new[f"u{level}"].attrs = {
            "units": "m s-1",
            "long_name": f"{level} hPa zonal wind, 15S-15N mean, daily mean",
            "comment": COMMENT,
        }
    new.attrs = {"sources": f"gs://{WB2} ; gs://{ARCO_RAW}",
                 "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = path + ".tmp"
    new.to_netcdf(tmp)
    os.replace(tmp, path)
    print(f"  wrote {days[0]} .. {days[-1]} ({len(days)} days) to {path}", flush=True)


def write_wind_days(days, x, sources):
    """Merge 30S-30N days (all in one year), x (day, field, lat, lon), into that year's file."""
    names = {"u": "zonal", "v": "meridional"}
    new = xr.Dataset(
        {field_name(f): (("time", "latitude", "longitude"), x[:, i]) for i, f in enumerate(WIND_FIELDS)},
        coords={"time": np.array(days, dtype="datetime64[ns]"), "latitude": WIND_LATS, "longitude": LONS,
                "source": ("time", np.array(sources, dtype=object))},
    )
    path = year_path(days[0].year, "wind")
    new = _merge_write(new, path)
    for comp, level in WIND_FIELDS:
        new[f"{comp}{level}"].attrs = {
            "units": "m s-1",
            "long_name": f"{level} hPa {names[comp]} wind, daily mean",
            "comment": COMMENT,
        }
    new.latitude.attrs = {"units": "degrees_north", "standard_name": "latitude"}
    new.longitude.attrs = {"units": "degrees_east", "standard_name": "longitude"}
    new.attrs = {"sources": f"gs://{WB2} ; gs://{ARCO_RAW}",
                 "grid": "1.5 degree S2S grid, 30N..30S",
                 "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    os.makedirs(WIND_DIR, exist_ok=True)
    tmp = path + ".tmp"
    encoding = {field_name(f): {"zlib": True, "complevel": 4} for f in WIND_FIELDS}
    new.to_netcdf(tmp, encoding=encoding)
    os.replace(tmp, path)
    print(f"  wrote {days[0]} .. {days[-1]} ({len(days)} days) to {path}", flush=True)


def write_fetched(days, x, fields, need_rmm, need_wind, source):
    """Write fetched days, x (day, field, lat, lon), to the archives that lack them."""
    rmm_days = [i for i, d in enumerate(days) if d in need_rmm]
    if rmm_days:
        write_days([days[i] for i in rmm_days], rmm_from(x[rmm_days], fields), [source] * len(rmm_days))
    wind_days = [i for i, d in enumerate(days) if d in need_wind]
    if wind_days:
        assert fields == WIND_FIELDS
        write_wind_days([days[i] for i in wind_days], x[wind_days], [source] * len(wind_days))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", help="first day YYYY-MM-DD (default: day after the archives' last day)")
    parser.add_argument("--end", help="last day YYYY-MM-DD (default: latest complete ERA5T day)")
    parser.add_argument("--wind", action="store_true",
                        help="also build the 30S-30N u850/u200/v850 archive in WIND_OBS_DIR (default wind_obs/)")
    parser.add_argument("--workers", type=int, default=4, help="ARCO days downloaded at once")
    parser.add_argument("--batch-days", type=int, default=8, help="ARCO: write to disk this often")
    args = parser.parse_args()

    have = archived_days()
    have_wind = archived_days("wind") if args.wind else set()
    if args.start:
        start = date.fromisoformat(args.start)
    else:
        lasts = [max(have)] if have else []
        if args.wind and have_wind:
            lasts.append(max(have_wind))
        elif args.wind:
            print(f"{WIND_DIR}/ has no 30S-30N wind files: build them with --wind --start (see --help); "
                  "topping up the RMM archive only", flush=True)
        if not lasts:
            sys.exit(f"{OUT_DIR}/ has no wind files: give --start for the first build (see --help)")
        start = min(lasts) + timedelta(days=1)
    build_wind = args.wind and (bool(have_wind) or bool(args.start))
    end = date.fromisoformat(args.end) if args.end else latest_arco_day(WIND_FIELDS if build_wind else RMM_FIELDS)

    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    need_rmm = {d for d in days if d not in have}
    need_wind = {d for d in days if d not in have_wind} if build_wind else set()
    todo = sorted(need_rmm | need_wind)
    print(f"ERA5 wind archives ({start} .. {end}): RMM {OUT_DIR}/ has {len(have)} days, needs {len(need_rmm)}"
          + (f"; 30S-30N {WIND_DIR}/ has {len(have_wind)} days, needs {len(need_wind)}" if build_wind else ""),
          flush=True)

    def fields_for(group):
        return WIND_FIELDS if any(d in need_wind for d in group) else RMM_FIELDS

    # WeatherBench2: one request per year
    for run in runs([d for d in todo if d <= WB2_LAST_DAY]):
        fields = fields_for(run)
        print(f"  WeatherBench2 {run[0]} .. {run[-1]} ({', '.join(map(field_name, fields))})", flush=True)
        write_fetched(run, fetch_wb2(run, fields), fields, need_rmm, need_wind, "wb2")

    arco_days = [d for d in todo if d > WB2_LAST_DAY]
    if not arco_days:
        return
    t0, done = time.time(), 0
    with ThreadPoolExecutor(args.workers) as pool:
        for run in runs(arco_days):
            for i in range(0, len(run), args.batch_days):
                batch = run[i:i + args.batch_days]
                fields = fields_for(batch)
                x = np.array(list(pool.map(lambda d: fetch_arco(d, fields), batch)))
                write_fetched(batch, x, fields, need_rmm, need_wind, "arco")
                done += len(batch)
                rate = done / (time.time() - t0)
                print(f"  {done}/{len(arco_days)} ARCO days, {rate * 60:.1f} days/min "
                      f"(~{(len(arco_days) - done) / rate / 60:.0f} min left)", flush=True)


if __name__ == "__main__":
    faulthandler.enable()                       # a native crash still prints the Python traceback
    main()
