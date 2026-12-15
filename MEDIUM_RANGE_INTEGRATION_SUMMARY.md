# Medium-Range Forecast Integration - Summary

## Overview
The ECMWF IFS medium-range precipitation forecast (0.1°, 14 days, 51 members) is downloaded daily and shown in
the Jupyter notebook. See `MEDIUM_RANGE_README.md` for details.

## Changes Made

### `download_medium_range.py` (new)
- Downloads `tp` from ECMWF open data at 0.1° for the 00 UTC run, steps 0-336 h every 6 h
- Crops it to Africa (N 22.5, W -21, S -34.5, E 55.5) and converts it to mm per 6-hour interval
- Writes `data/<date>/medium_range_precip_01.zarr` (deterministic forecast, member 0)
- Writes `data/<date>/medium_range_ensemble_precip_01.zarr` (member 0 + 50 perturbed members)

### `.github/workflows/medium_range_download.yml` (new, also on `main`)
- Daily at 01:15 UTC, separate from `daily_download2.0.yml` because the download is too slow for it
- Checks out `medium_range_dwnld`, runs `download_medium_range.py` and uploads the finished stores to the bucket
- Job `retention`: e-mail notice (repository variable `MEDIUM_RANGE_NOTIFY_EMAIL`) 25 days after upload, deletion after 30 days

### `.github/workflows/daily_download2.0.yml`
- Unchanged from `main`: it does not download the 0.1 degree data

### `.gitignore`
- Ignores the global GRIB2 test file in `data/medium_range_test_2026-11-23/`

### `Notebook/get_ECWMF_notebook.ipynb`
New subsection "The finer-grid medium-range forecast" at the end of section 3:

```python
medium_range = open_bucket_zarr('medium_range_ensemble_precip_01', date)
mr = (medium_range[['tp']]
      .sel(longitude=slice(gef.lon1, gef.lon2), latitude=slice(gef.lat2, gef.lat1))
      .compute()
      .sortby('latitude', ascending=False))
mr_total = mr.cumsum('step', keep_attrs=True)
mr_daily = gef.acum_to_instant(mr_total.sel(step=<every 24 h>))
mr_weekly = gef.acum_to_instant(mr_total.sel(step=<every 168 h>))
```

Plots:
- Weekly ensemble mean, weeks 1-2
- The same weeks from the 46-day S2S forecast, on the same colour scale
- Daily ensemble mean, days 1-14
- Deterministic forecast (member 0), weekly
- Chance of more than a threshold per week

New subsection "EFI and SOT for the finer-grid medium-range forecast" at the end of section 6:

- Weeks 1-2 of the 1.5° m-climate (`m_climate`, section 4) are interpolated linearly to the 0.1° grid (`m_climate_01`)
- `efi_sot.EFI_SOT(mr_weekly, m_climate_01)` with the 51 members; points without a climatology (west of 3°W) are left empty
- Maps: EFI from 0.5 with SOT contours, full EFI next to the 1.5° EFI of the same two weeks

If the store is missing for the chosen date, the cells are skipped (`medium_range_available = False`).

## Data Pipeline

```
ECMWF open data (global GRIB2, 6-hourly accumulated tp in m)
  -> download_medium_range.py: crop to Africa, mm per 6-hour interval
  -> gs://africa-forecasting-data/data/<date>/medium_range_ensemble_precip_01.zarr
  -> notebook: cumsum -> gef.acum_to_instant() -> per day / per week
  -> gef.panel_plot_variable()
```

## Key Features

| Feature | Details |
|---------|---------|
| **Resolution** | 0.1° (15x finer than the 1.5° S2S grid) |
| **Members** | 51 (member 0 = deterministic forecast) |
| **Lead Time** | 14 days (vs 46 for S2S) |
| **Stored values** | Rain per 6-hour interval, mm |
| **Error Handling** | Download failure does not stop the workflow; notebook skips missing data |

## Helper Functions Used

- `gef.acum_to_instant()` - running total to per-day / per-week amounts
- `gef.ensemble_mean()` - colour-scale maximum
- `gef.panel_plot_variable()` - maps
- `gef.get_exceedance_percentage()` - chance above threshold

## Not Included

- No 0.1° model climatology. The EFI/SOT uses the 1.5° m-climate interpolated to 0.1°, which describes box-mean rain:
  single 0.1° points vary more, so the fine-grid EFI/SOT leans towards the extremes where rain is patchy.
  No anomalies or terciles for the medium-range forecast
- The daily plot `weekly_medium_range_precip.png` (from `plot_s2s.py`) still uses the 0.25° `medium_range_precip.zarr`
