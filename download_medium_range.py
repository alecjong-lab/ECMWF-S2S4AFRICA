#!/usr/bin/env python3
"""
Download ECMWF open-data IFS total precipitation (tp) at 0.1 x 0.1 degrees,
crop it to a box around Africa and write it as a local Zarr store:

    <OUTPUT_DIR>/<date>/medium_range_precip_01.zarr
    <OUTPUT_DIR>/<date>/medium_range_ensemble_precip_01.zarr

Nothing is read from or written to Google Cloud here. The nightly workflow
uploads everything under data/ (the "Upload zarr and other data files" step).

Requirements:
    pip install ecmwf-opendata xarray cfgrib zarr
    (cfgrib needs the ecCodes library: conda install -c conda-forge eccodes
     or apt install libeccodes-dev)

Notes:
  * Deterministic IFS forecast (stream oper, type fc) at 0.1 degrees.
  * The ensemble store uses the deterministic forecast as member 0 and the
    50 perturbed IFS forecasts (stream enfo, type pf) as members 1-50.
  * Only the 00 and 12 UTC runs are downloaded. They have steps out to 360 h
    (15 days); the 06 and 18 UTC runs stop at 144 h, so they are not used.
  * The open-data server delivers global GRIB2 files; there is no server-side
    area subsetting, so the cropping to Africa is done locally afterwards.
    The 50-member file is about 7 GB, so it is read field by field with ecCodes
    and each field is cropped straight away (opening it with cfgrib builds the
    global field of every step per member and runs out of memory).
  * "tp" is accumulated from the start of the forecast, in metres of water.
    By default the store holds the amount in each interval, in mm. Use
    --accumulated to keep the running total since the start of the forecast.
  * If the request fails, check the current open data documentation:
    https://www.ecmwf.int/en/forecasts/datasets/open-data
"""

import argparse
import os
import shutil
import sys
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

import dask.array
import eccodes
import numpy as np
import xarray as xr
import zarr

from ecmwf.opendata import Client

import get_ECMWF_functions as gef

# ============================================================
# CONFIG
# ============================================================

if "DATE_STR" in os.environ:
    date_str = os.environ["DATE_STR"]
else:
    date_str = (datetime.today() - timedelta(days=2)).strftime("%Y-%m-%d")

OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "data"))

# N, W, S, E
BOUNDING_BOX = list(map(float, os.environ.get("BOUNDING_BOX", "22.5,-21,-34.5,55.5").split(",")))

# ---- Data set selection -----------------------------------------------------
MODEL = "ifs"          # IFS HRES/ENS atmospheric model
STREAM = "oper"        # high-resolution deterministic forecast
TYPE = "fc"
RESOLUTION = "0p1"     # 0.1 x 0.1 degrees
PARAM = "tp"           # total precipitation
ZARR_NAME = "medium_range_precip_01"
ENSEMBLE_STREAM = "enfo"
ENSEMBLE_RESOLUTION = "0p1"
ENSEMBLE_ZARR_NAME = "medium_range_ensemble_precip_01"
# zarr chunks of the ensemble store; the members are written 8 steps (one chunk) at a time
ENSEMBLE_CHUNKS = {"number": 1, "step": 8, "latitude": 143, "longitude": 192}

PRECIP_ATTRS = {
    "GRIB_paramId": 228228, "GRIB_typeOfLevel": "surface", "GRIB_stepType": "accum",
    "GRIB_cfVarName": "tp", "GRIB_name": "Total Precipitation", "GRIB_shortName": "tp",
    "GRIB_units": "kg m**-2", "long_name": "Total Precipitation", "units": "mm",
    "standard_name": "unknown",
}


# ============================================================
# HELPERS
# ============================================================

def parse_date(text):
    """Accept YYYY-MM-DD or YYYYMMDD."""
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    raise ValueError(f"date must be YYYY-MM-DD or YYYYMMDD, got {text!r}")


def retry(fn, what, attempts=3, delay=20):
    """The open-data server times out intermittently."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as e:
            if attempt == attempts:
                raise
            print(f"  {what} failed ({type(e).__name__}: {e}), "
                  f"retry {attempt}/{attempts - 1} in {delay}s")
            time.sleep(delay)


def download(init, steps, target, source, stream=STREAM, forecast_type=TYPE,
             resolution=RESOLUTION, numbers=None, open_file=True):
    """Retrieve the global GRIB file for one init time and, unless open_file is False, open it."""
    client = Client(source=source, model=MODEL, resol=resolution)
    request = dict(
        date=int(init.strftime("%Y%m%d")),
        time=init.hour,
        type=forecast_type,
        stream=stream,
        step=steps,
        param=PARAM,
        target=str(target),
    )
    if numbers is not None:
        request["number"] = numbers
    client.retrieve(**request)
    print(f"Downloaded global GRIB: {target}")
    if not open_file:
        return None
    return xr.open_dataset(target, engine="cfgrib", backend_kwargs={"indexpath": ""}, decode_timedelta=True)


def subset_bbox(da, bbox):
    """N/W/S/E subset. Source longitudes run 180..179.9, so wrap them to -180..180 first."""
    north, west, south, east = bbox
    da = da.assign_coords(
        latitude=da["latitude"].round(6),
        longitude=(((da["longitude"] + 180.0) % 360.0) - 180.0).round(6),
    )
    da = da.sortby("longitude").sortby("latitude")
    out = da.sel(latitude=slice(south, north), longitude=slice(west, east))
    if out.sizes["latitude"] == 0 or out.sizes["longitude"] == 0:
        raise RuntimeError(f"bbox {bbox} selects no grid cells")
    return out


def precip_mm(tp_m, accumulated):
    """Metres of accumulated precipitation -> mm. Per-interval amounts unless accumulated."""
    total_mm = (tp_m * 1000.0).astype("float32")
    if accumulated:
        return total_mm
    interval = total_mm.diff("step", label="upper").clip(min=0)
    first = xr.zeros_like(total_mm.isel(step=[0]))
    return xr.concat([first, interval], dim="step").astype("float32")


def build_precip(init, args, grib):
    """Build the cropped precipitation Dataset for one init time."""
    steps = list(range(0, args.max_step + 1, args.step_interval))
    raw = download(init, steps, grib, args.source)
    try:
        got = np.asarray(raw["time"].values).astype("datetime64[ns]")
        if got != np.datetime64(init, "ns"):
            raise RuntimeError(f"ECMWF returned init {got}, requested {init}")
        da = subset_bbox(raw[PARAM], BOUNDING_BOX).load()
    finally:
        raw.close()

    tp = precip_mm(da, args.accumulated).reset_coords(drop=True)
    tp = tp.expand_dims(number=[0]).transpose("number", "step", "latitude", "longitude")
    tp.attrs = dict(PRECIP_ATTRS)

    ds = xr.Dataset({"tp": tp})
    ds = ds.assign_coords(time=np.datetime64(init, "ns"))
    ds = ds.assign_coords(valid_time=("step", np.datetime64(init, "ns") + ds["step"].values))
    ds.attrs = {
        "history": f"{datetime.now():%Y-%m-%dT%H:%M} built by download_medium_range.py "
                   f"from ECMWF open data ({MODEL} {STREAM} {TYPE}, {RESOLUTION} degrees)",
    }
    return ds


def ensure_store(init, args, out_dir):
    """Skip if the store is already complete, else build it and mark it complete."""
    zarr_path = out_dir / f"{ZARR_NAME}.zarr"
    grib = out_dir / f"medium_range_tp_global_{RESOLUTION}.grib2"

    if zarr_path.is_dir() and gef.is_complete(str(zarr_path)):
        print(f"{zarr_path} already complete, skipping")
        return zarr_path
    if zarr_path.exists():
        shutil.rmtree(zarr_path)

    print(f"Building {zarr_path}")
    ds = retry(lambda: build_precip(init, args, grib), f"build {ZARR_NAME}")
    print(f"  dims {dict(ds.sizes)} vars {list(ds.data_vars)}")
    ds.to_zarr(str(zarr_path), mode="w", consolidated=True)
    gef.mark_complete(str(zarr_path))
    if grib.exists():
        grib.unlink()
    return zarr_path


def grib_crop_index(handle, bbox):
    """Rows, columns and their coordinates that crop a global regular lat/lon GRIB field.

    Gives the same grid as subset_bbox: longitudes wrapped to -180..180, both axes ascending.
    """
    if eccodes.codes_get(handle, "gridType") != "regular_ll":
        raise RuntimeError("expected a regular lat/lon grid")
    if eccodes.codes_get(handle, "iScansNegatively") or eccodes.codes_get(handle, "jPointsAreConsecutive"):
        raise RuntimeError("unexpected GRIB scanning mode")
    ni, nj = eccodes.codes_get(handle, "Ni"), eccodes.codes_get(handle, "Nj")
    lat0 = eccodes.codes_get(handle, "latitudeOfFirstGridPointInDegrees")
    lon0 = eccodes.codes_get(handle, "longitudeOfFirstGridPointInDegrees")
    dlat = eccodes.codes_get(handle, "jDirectionIncrementInDegrees")
    dlon = eccodes.codes_get(handle, "iDirectionIncrementInDegrees")
    if not eccodes.codes_get(handle, "jScansPositively"):
        dlat = -dlat
    lats = np.round(lat0 + dlat * np.arange(nj), 6)
    lons = np.round(((lon0 + dlon * np.arange(ni) + 180.0) % 360.0) - 180.0, 6)

    north, west, south, east = bbox
    rows = np.flatnonzero((lats >= south) & (lats <= north))
    cols = np.flatnonzero((lons >= west) & (lons <= east))
    rows, cols = rows[np.argsort(lats[rows])], cols[np.argsort(lons[cols])]
    if rows.size == 0 or cols.size == 0:
        raise RuntimeError(f"bbox {bbox} selects no grid cells")
    return (nj, ni), rows, cols, lats[rows], lons[cols]


def iter_grib_steps(grib, init, numbers):
    """Yield ("grid", crop index) once, then (step_hours, {number: cropped field in metres}) per step.

    The open-data files are ordered by step, with all members of a step together, so only one
    step is held in memory. Each field is cropped to BOUNDING_BOX as soon as it is decoded.
    """
    expected = set(int(n) for n in numbers)
    crop = None
    pending = {}
    with open(grib, "rb") as f:
        while True:
            h = eccodes.codes_grib_new_from_file(f)
            if h is None:
                break
            try:
                if crop is None:
                    crop = grib_crop_index(h, BOUNDING_BOX)
                    yield "grid", crop
                got = datetime.strptime(
                    f"{eccodes.codes_get(h, 'dataDate')}{eccodes.codes_get(h, 'dataTime'):04d}", "%Y%m%d%H%M")
                if got != init:
                    raise RuntimeError(f"ECMWF returned init {got}, requested {init}")
                step = int(eccodes.codes_get(h, "endStep"))
                number = int(eccodes.codes_get(h, "number"))
                shape, rows, cols = crop[0], crop[1], crop[2]
                field = eccodes.codes_get_values(h).reshape(shape)[np.ix_(rows, cols)]
            finally:
                eccodes.codes_release(h)

            if step not in pending and pending:
                # a new step starts: the previous one must be complete
                (done_step, fields), = pending.items()
                pending.clear()
                yield done_step, fields
            fields = pending.setdefault(step, {})
            if number in fields or number not in expected:
                raise RuntimeError(f"unexpected or duplicate member {number} at step {step}")
            fields[number] = field
    for done_step, fields in pending.items():
        yield done_step, fields


def write_ensemble_members(grib, init, args, zarr_path, steps, numbers):
    """Stream the perturbed members from the GRIB file into their region of the store.

    Values are converted the same way precip_mm converts member 0: metres to mm as
    float32, then per-interval amounts (clipped at 0, zero at the first step) unless
    args.accumulated. Steps are buffered per zarr chunk so every write fills whole chunks.
    """
    numbers = np.asarray(numbers, dtype=int)
    store = xr.open_zarr(str(zarr_path), consolidated=False)
    try:
        store_numbers = store["number"].values
        lat, lon = store["latitude"].values, store["longitude"].values
    finally:
        store.close()
    member_slice = slice(int(np.searchsorted(store_numbers, numbers[0])),
                         int(np.searchsorted(store_numbers, numbers[-1])) + 1)
    if not np.array_equal(store_numbers[member_slice], numbers):
        raise RuntimeError(f"store members {store_numbers} do not hold {numbers} together")

    step_chunk = ENSEMBLE_CHUNKS["step"]
    buffer = np.zeros((len(numbers), step_chunk, len(lat), len(lon)), dtype="float32")
    previous = None
    seen = []

    def flush(start, count):
        tp = xr.DataArray(buffer[:, :count], dims=("number", "step", "latitude", "longitude"))
        xr.Dataset({"tp": tp}).to_zarr(
            str(zarr_path), region={"number": member_slice, "step": slice(start, start + count),
                                    "latitude": slice(None), "longitude": slice(None)},
            consolidated=False)

    for step, fields in iter_grib_steps(grib, init, numbers):
        if step == "grid":
            _, _, _, grib_lat, grib_lon = fields
            if not (np.array_equal(grib_lat, lat) and np.array_equal(grib_lon, lon)):
                raise RuntimeError("ECMWF latitude/longitude do not match the deterministic member 0")
            continue
        i = len(seen)
        if i >= len(steps) or step != steps[i]:
            raise RuntimeError(f"ECMWF step {step}h out of order, expected steps {steps}")
        if set(fields) != set(numbers.tolist()):
            raise RuntimeError(f"step {step}h has members {sorted(fields)}, expected {numbers.tolist()}")
        seen.append(step)

        total = np.stack([fields[n] for n in numbers]) * 1000.0
        total = total.astype("float32")
        if args.accumulated:
            values = total
        elif previous is None:
            values = np.zeros_like(total)
        else:
            values = np.clip(total - previous, 0, None)
        previous = total
        buffer[:, i % step_chunk] = values
        if i % step_chunk == step_chunk - 1:
            flush(i - step_chunk + 1, step_chunk)
            print(f"  members {numbers[0]}-{numbers[-1]} written up to step {step}h", flush=True)

    if len(seen) != len(steps):
        raise RuntimeError(f"ECMWF returned steps {seen}, expected {steps}")
    left = len(seen) % step_chunk
    if left:
        flush(len(seen) - left, left)


def build_ensemble_precip(init, args, out_dir, zarr_path):
    """Build the 51-member store, using the deterministic forecast as member 0."""
    steps = list(range(0, args.max_step + 1, args.step_interval))
    control_path = out_dir / f"{ZARR_NAME}.zarr"
    if not control_path.is_dir() or not gef.is_complete(str(control_path)):
        raise FileNotFoundError(
            f"Completed deterministic member 0 store not found: {control_path}"
        )

    control = xr.open_zarr(str(control_path), consolidated=True)
    try:
        actual_numbers = np.asarray(control["number"].values).astype(int)
        if not np.array_equal(actual_numbers, np.array([0], dtype=int)):
            raise RuntimeError(
                f"Deterministic store has member numbers {actual_numbers}, expected [0]"
            )
        if not np.array_equal(
            control["step"].values, np.asarray(steps, dtype="timedelta64[h]")
        ):
            raise RuntimeError(
                f"Deterministic store steps do not match requested steps {steps}"
            )
        got = np.asarray(control["time"].values).astype("datetime64[ns]")
        if got != np.datetime64(init, "ns"):
            raise RuntimeError(f"Deterministic store init is {got}, requested {init}")

        # Lay out the whole 51-member store first, then fill it region by region:
        # member 0 from the deterministic store, members 1-50 streamed from GRIB.
        all_numbers = np.arange(0, 51, dtype=int)
        tp = control["tp"]
        template = xr.Dataset(
            {"tp": (tp.dims, dask.array.zeros(
                (len(all_numbers),) + tp.shape[1:], dtype="float32",
                chunks=tuple(ENSEMBLE_CHUNKS[d] for d in tp.dims)), dict(PRECIP_ATTRS))},
            coords={"number": all_numbers, "step": control["step"].values,
                    "latitude": control["latitude"].values, "longitude": control["longitude"].values,
                    "time": control["time"].values,
                    "valid_time": ("step", control["valid_time"].values)},
            attrs={"history": f"{datetime.now():%Y-%m-%dT%H:%M} built by download_medium_range.py "
                              f"from ECMWF open data (member 0 from {MODEL} {STREAM}/{TYPE}; "
                              f"members 1-50 from {MODEL} {ENSEMBLE_STREAM}/pf, "
                              f"{ENSEMBLE_RESOLUTION} degrees)"},
        )
        template.to_zarr(str(zarr_path), mode="w", compute=False, consolidated=False,
                         encoding={"tp": {"chunks": tuple(ENSEMBLE_CHUNKS[d] for d in tp.dims)}})
        xr.Dataset({"tp": tp.reset_coords(drop=True)}).to_zarr(
            str(zarr_path), region={"number": slice(0, 1), "step": slice(None),
                                    "latitude": slice(None), "longitude": slice(None)},
            consolidated=False)
    finally:
        control.close()

    grib = out_dir / (
        f"medium_range_tp_pf_global_{ENSEMBLE_RESOLUTION}.grib2"
    )
    download(
        init,
        steps,
        grib,
        args.source,
        stream=ENSEMBLE_STREAM,
        forecast_type="pf",
        resolution=ENSEMBLE_RESOLUTION,
        numbers=list(range(1, 51)),
        open_file=False,
    )
    write_ensemble_members(grib, init, args, zarr_path, steps, np.arange(1, 51, dtype=int))
    # The regions were written without consolidated metadata; add it now so the
    # store opens with consolidated=True like the other stores (open_bucket_zarr).
    zarr.consolidate_metadata(str(zarr_path))
    if grib.exists():
        grib.unlink()


def ensure_ensemble_store(init, args, out_dir):
    """Skip a completed ensemble store, otherwise rebuild and mark it complete."""
    zarr_path = out_dir / f"{ENSEMBLE_ZARR_NAME}.zarr"
    if zarr_path.is_dir() and gef.is_complete(str(zarr_path)):
        print(f"{zarr_path} already complete, skipping")
        return zarr_path
    if zarr_path.exists():
        shutil.rmtree(zarr_path)

    print(f"Building {zarr_path}")
    retry(
        lambda: build_ensemble_precip(init, args, out_dir, zarr_path),
        f"build {ENSEMBLE_ZARR_NAME}",
    )
    gef.mark_complete(str(zarr_path))
    return zarr_path


# ============================================================
# MAIN
# ============================================================

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--date", default=date_str, help="Model date, YYYY-MM-DD or YYYYMMDD. Default: DATE_STR or two days ago")
    p.add_argument("--time", type=int, default=0, choices=[0, 12], help="Run time UTC, 0 or 12. Default: 0")
    p.add_argument("--max-step", type=int, default=336, help="Last forecast step in hours (336 = 2 weeks). Default: 336")
    p.add_argument("--step-interval", type=int, default=6, help="Hours between steps. Default: 6")
    p.add_argument("--source", default="aws", choices=["ecmwf", "azure", "aws", "google"],
                   help="Mirror to download from. Default: aws")
    p.add_argument("--outdir", default=None, help="Output directory. Default: <OUTPUT_DIR>/<date>")
    p.add_argument("--accumulated", action="store_true",
                   help="Keep accumulated precipitation instead of per-interval amounts")
    args = p.parse_args()

    init = parse_date(args.date) + timedelta(hours=args.time)
    out_dir = Path(args.outdir) if args.outdir else OUTPUT_DIR / init.strftime("%Y-%m-%d")
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {ZARR_NAME} for init {init:%Y-%m-%d %H:%M} UTC into {out_dir}")

    failed = False
    try:
        ensure_store(init, args, out_dir)
        print(f"Wrote {out_dir / (ZARR_NAME + '.zarr')}")
        ensure_ensemble_store(init, args, out_dir)
        print(f"Wrote {out_dir / (ENSEMBLE_ZARR_NAME + '.zarr')}")
    except Exception as e:
        failed = True
        print(f"FAILED medium-range download: {type(e).__name__}: {e}")
        traceback.print_exc()

    # Exit without interpreter teardown: the native stack (cfgrib/eccodes) can abort
    # on shutdown, and a signal death reports no exit code. The store is already
    # written and marked complete synchronously above.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
