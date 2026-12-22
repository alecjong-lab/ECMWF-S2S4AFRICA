"""
Keeps extending a daily IMERG Late precipitation archive on the 1.5 degree S2S
grid, 30S-30N: the observed record the tropical-wave-filter skill (chc-skills) reads
for its climatology and as the ~2 years of lead-in padded in front of a forecast.

Source: NASA IMERG Late V07 from dynamical.org (nasa-imerg-analysis-late, public,
no credentials), half-hourly at 0.1 degree, about half a day behind real time.
It is stored in 30-day chunks, so a daily top-up of one day downloads the same
tropical chunks (up to ~2 GB late in a chunk) as a top-up of the whole chunk.

    python imerg_archive.py                                       # daily: extend to the last complete day
    python imerg_archive.py --start 2016-01-01 --end 2016-12-31   # (re)build a period, ~2 GB per 30 days

Writes one file per year, <IMERG_OBS_DIR>/imerg_late_<YYYY>.nc (default imerg_obs/),
holding `precip` (time, latitude, longitude) in mm day-1: the mean of the 48
half-hours starting 00 UTC, area-averaged with exact cell overlaps (latitude
-30..30, longitude -180..178.5). Keep the file names, the variable, its units and
the grid: the skill checks them. The skill reads the latitudes it needs (its
--lat-max), so it also still reads the older 15S-15N files for --lat-max 15 or less.
The grid was widened from 15S-15N on 2026-12-21; a year file on another grid is
never merged into: rebuild the whole year with --start/--end into an empty folder.

Days already in the archive are never read again, so a day is only stored once it
is complete: 48 half-hours with data and no missing cell. The archive stops at the
first day that is not, and the next run retries it. A day still incomplete after
GRACE_DAYS is a real gap: it is stored from what there is (cells with fewer than 40
valid half-hours are NaN, which the skill interpolates in time).

IMERG Late has occasional retrieval spikes: daily means of 900-3400 mm on the 1.5
degree grid, impossible over a cell that size (the worst, 2024-10-17..31, over the
Indian Ocean, the Caribbean and Arabia). A cell whose daily mean is above MAX_RATE
(500 mm day-1) is stored as NaN, like a cell with too few half-hours, and each run
names the days it masked. The mask is applied when a file is written, after the
completeness check, so a spike never holds a day back. --remask rewrites every year
file already in the folder with the mask applied, downloading nothing; run it once
after changing MAX_RATE, then push the files. The skill applies the same 500 mm day-1
mask to what it reads (older unmasked copies, days it reads from dynamical.org).

The archive is kept in the public gs://africa-forecasting-data/imerg/: the
imerg-archive job of daily_download2.0.yml pulls it into imerg_obs/, runs this
script and pushes the changed files back.
"""

import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import xarray as xr

DATASET = "nasa-imerg-analysis-late"
VARIABLE = "precipitation_surface"
STEPS_PER_DAY = 48
MIN_VALID = 40      # half-hours a cell needs in a day
GRACE_DAYS = 7
MAX_RATE = 500.0    # mm day-1; a 1.5 degree daily mean above this is a retrieval spike, stored as NaN

OUT_DIR = os.environ.get("IMERG_OBS_DIR", "imerg_obs")

RES = 1.5
LATS = np.linspace(-30, 30, 41)
LONS = np.arange(-180, 180, RES)


# ============================================================
# IMERG (dynamical.org)
# ============================================================
def open_imerg():
    import dynamical_catalog

    da = dynamical_catalog.open(DATASET, chunks=None)[VARIABLE]
    if da.attrs.get("units") not in ("kg m-2 s-1", "mm s-1"):
        sys.exit(f"{DATASET} {VARIABLE} has units {da.attrs.get('units')!r}, expected kg m-2 s-1")
    return da


def last_full_day(da):
    """Last day whose 48 half-hours are on the time axis."""
    end = pd.Timestamp(da.time.values[-1]) + pd.Timedelta(minutes=30)
    return end.normalize() - pd.Timedelta(days=1)


def overlap(target, source, wrap):
    """(target, source) overlap in degrees of 1.5 degree cells with 0.1 degree cells."""
    d = source[None, :] - target[:, None]
    if wrap:
        d = (d + 180) % 360 - 180
    lo = np.maximum(d - 0.05, -RES / 2)
    hi = np.minimum(d + 0.05, RES / 2)
    return np.clip(hi - lo, 0, None)


def fetch(da, days, workers):
    """Daily means (day, lat, lon) in mm day-1, and how many of each day's half-hours hold data."""
    times = da.get_index("time")
    t0 = times.get_loc(days[0])
    n = len(days)
    expected = pd.date_range(days[0], periods=n * STEPS_PER_DAY, freq="30min")
    if not times[t0:t0 + len(expected)].equals(expected):
        raise RuntimeError(f"{DATASET}: time axis has gaps between {days[0]:%Y-%m-%d} and {days[-1]:%Y-%m-%d}")

    src_lat, src_lon = da.latitude.values, da.longitude.values
    w_lat = overlap(LATS, src_lat, False) * np.cos(np.deg2rad(src_lat))
    w_lon = overlap(LONS, src_lon, True)
    rows = np.flatnonzero(w_lat.sum(axis=0) > 0)
    # pieces along the store's 100 x 100 chunks, 9 chunks wide
    edges = sorted({rows[0], rows[-1] + 1, *range((rows[0] // 100 + 1) * 100, rows[-1] + 1, 100)})
    pieces = [(r0, r1, c0, min(c0 + 900, len(src_lon)))
              for r0, r1 in zip(edges[:-1], edges[1:]) for c0 in range(0, len(src_lon), 900)]

    def piece(p):
        r0, r1, c0, c1 = p
        for attempt in range(4):
            try:
                x = da.isel(time=slice(t0, t0 + n * STEPS_PER_DAY),
                            latitude=slice(r0, r1), longitude=slice(c0, c1)).values
                break
            except Exception as e:
                if attempt == 3:
                    raise
                print(f"  retrying a read ({e})", flush=True)
                time.sleep(15 * (attempt + 1))
        x = x.reshape(n, STEPS_PER_DAY, r1 - r0, c1 - c0)
        finite = np.isfinite(x)
        count = finite.sum(axis=1)
        daily = np.nansum(x, axis=1, dtype=np.float64) / np.maximum(count, 1)
        ok = (count >= MIN_VALID).astype(np.float64)
        wl, wo = w_lat[:, r0:r1], w_lon[:, c0:c1]
        num = np.einsum("tij,ai,bj->tab", daily * ok, wl, wo, optimize=True)
        den = np.einsum("tij,ai,bj->tab", ok, wl, wo, optimize=True)
        return num, den, finite.any(axis=(2, 3))

    num = np.zeros((n, len(LATS), len(LONS)))
    den = np.zeros_like(num)
    has_data = np.zeros((n, STEPS_PER_DAY), bool)
    with ThreadPoolExecutor(workers) as ex:
        for a, b, c in ex.map(piece, pieces):
            num += a
            den += b
            has_data |= c
    full = np.einsum("ai,bj->ab", w_lat, w_lon)
    with np.errstate(invalid="ignore", divide="ignore"):
        out = np.where(den >= 0.5 * full, num / den, np.nan)
    return (out * 86400).astype(np.float32), has_data.sum(axis=1)


# ============================================================
# Archive files
# ============================================================
def year_path(year):
    return os.path.join(OUT_DIR, f"imerg_late_{year}.nc")


def archived_days():
    days = []
    if os.path.isdir(OUT_DIR):
        for fname in sorted(os.listdir(OUT_DIR)):
            if fname.startswith("imerg_late_") and fname.endswith(".nc"):
                with xr.open_dataset(os.path.join(OUT_DIR, fname)) as ds:
                    days.extend(pd.DatetimeIndex(ds.time.values))
    return pd.DatetimeIndex(sorted(days))


def read_year(path):
    """One year file, loaded; a file on another grid stops the run."""
    with xr.open_dataset(path) as ds:
        ds = ds.load()
    if not (np.array_equal(ds.latitude, LATS) and np.array_equal(ds.longitude, LONS)):
        sys.exit(f"{path} is on another grid ({ds.latitude.size} latitudes, "
                 f"{float(ds.latitude.min()):g}..{float(ds.latitude.max()):g}); not touching it. "
                 "Rebuild the year into an empty IMERG_OBS_DIR with --start/--end")
    return ds


def mask_spikes(ds, path):
    """ds with precip above MAX_RATE set to NaN, naming the days that had any."""
    spikes = ds.precip > MAX_RATE
    hit = spikes.any(("latitude", "longitude")).values
    if hit.any():
        days = ds.get_index("time")[hit]
        print(f"::warning::{path}: {int(spikes.sum())} cells above {MAX_RATE:g} mm day-1 (IMERG Late "
              f"retrieval spikes) stored as NaN, on {', '.join(f'{d:%Y-%m-%d}' for d in days)}", flush=True)
        ds["precip"] = ds.precip.where(~spikes)
    return ds


def save(ds, path):
    """Write one year file atomically, spikes masked, with the archive's attributes."""
    new = mask_spikes(ds, path)
    new.precip.attrs = {
        "units": "mm day-1",
        "long_name": "Precipitation rate, daily mean of the 48 half-hours starting 00 UTC",
        "comment": f"NASA IMERG Late V07 (precipitation_surface), daily mean with at least {MIN_VALID} valid "
                   "half-hours, area-averaged from 0.1 degree onto the 1.5 degree grid with exact overlap "
                   "weights; NaN where a cell has too few valid half-hours or its daily mean is above "
                   f"{MAX_RATE:g} mm day-1 (an IMERG Late retrieval spike)",
    }
    new.latitude.attrs = {"units": "degrees_north", "standard_name": "latitude"}
    new.longitude.attrs = {"units": "degrees_east", "standard_name": "longitude"}
    new.attrs = {"source": f"{DATASET} via dynamical.org",
                 "written_by": "imerg_archive.py",
                 "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = path + ".tmp"
    # time units spelled out: merged files otherwise keep the old file's encoding
    new.to_netcdf(tmp, encoding={
        "precip": {"zlib": True, "complevel": 4, "dtype": "float32"},
        "time": {"units": "days since 1970-01-01", "calendar": "standard", "dtype": "int64"},
    })
    os.replace(tmp, path)


def write_days(days, precip):
    """Merge days (all in one year) into that year's file."""
    new = xr.Dataset({"precip": (("time", "latitude", "longitude"), precip)},
                     coords={"time": days, "latitude": LATS, "longitude": LONS})
    path = year_path(days[0].year)
    if os.path.exists(path):
        new = xr.concat([read_year(path), new], dim="time").sortby("time")
        new = new.isel(time=~new.get_index("time").duplicated(keep="last"))
    save(new, path)
    print(f"  wrote {days[0]:%Y-%m-%d} .. {days[-1]:%Y-%m-%d} ({len(days)} days) to {path}", flush=True)


def remask():
    """Rewrite every year file in OUT_DIR with the MAX_RATE mask applied."""
    names = sorted(os.listdir(OUT_DIR)) if os.path.isdir(OUT_DIR) else []
    names = [f for f in names if f.startswith("imerg_late_") and f.endswith(".nc")]
    if not names:
        sys.exit(f"{OUT_DIR}/ holds no imerg_late_<YYYY>.nc files to remask")
    for name in names:
        path = os.path.join(OUT_DIR, name)
        save(read_year(path), path)
        print(f"  remasked {path}", flush=True)


def usable(day, half_hours, field, newest):
    """Whether a day may be stored (see the module docstring)."""
    if half_hours == STEPS_PER_DAY and np.isfinite(field).all():
        return True
    what = f"{half_hours}/{STEPS_PER_DAY} half-hours with data, {int(np.isnan(field).sum())} missing cells"
    if (newest - day).days >= GRACE_DAYS:
        print(f"::warning::IMERG {day:%Y-%m-%d} stored incomplete after {GRACE_DAYS} days ({what})", flush=True)
        return True
    print(f"IMERG {day:%Y-%m-%d} is not complete yet ({what}); the archive stops the day before and "
          "the rest is retried next run", flush=True)
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", help="first day YYYY-MM-DD (default: day after the archive's last day)")
    parser.add_argument("--end", help="last day YYYY-MM-DD (default: last day complete on the time axis)")
    parser.add_argument("--workers", type=int, default=4, help="parallel reads (~1 GB of memory each)")
    parser.add_argument("--remask", action="store_true",
                        help=f"rewrite the year files in the folder with values above {MAX_RATE:g} mm day-1 "
                             "masked, downloading nothing")
    args = parser.parse_args()
    if args.remask:
        if args.start or args.end:
            parser.error("--remask rewrites the files already there; it takes no --start/--end")
        remask()
        return

    have = archived_days()
    if args.start:
        start = pd.Timestamp(args.start)
    elif len(have):
        start = have[-1] + pd.Timedelta(days=1)
    else:
        sys.exit(f"{OUT_DIR}/ is empty: pull the archive first, or give --start for a first build (see --help)")

    da = open_imerg()
    newest = last_full_day(da)
    end = min(pd.Timestamp(args.end), newest) if args.end else newest
    todo = pd.date_range(start, end, freq="D")
    todo = todo[~todo.isin(have)]
    print(f"IMERG archive {OUT_DIR}/: {len(have)} days present, newest source day {newest:%Y-%m-%d}; "
          f"{len(todo)} days to fetch", flush=True)
    if not len(todo):
        return

    # one read per run of consecutive days within a 30-day chunk and a year
    chunk = (todo - pd.Timestamp(da.time.values[0]).normalize()).days // 30
    new_run = np.r_[True, (np.diff(todo.values) != np.timedelta64(1, "D"))
                    | (np.diff(chunk) != 0) | (np.diff(todo.year) != 0)]
    for days in np.split(np.arange(len(todo)), np.flatnonzero(new_run)[1:]):
        days = todo[days]
        t = time.time()
        precip, half_hours = fetch(da, days, args.workers)
        good = 0
        while good < len(days) and usable(days[good], half_hours[good], precip[good], newest):
            good += 1
        print(f"  {days[0]:%Y-%m-%d} .. {days[-1]:%Y-%m-%d} read in {time.time() - t:.0f} s", flush=True)
        if good:
            write_days(days[:good], precip[:good])
        if good < len(days):
            return


if __name__ == "__main__":
    main()
