# Medium-Range Forecast (0.1°)

The ECMWF IFS medium-range precipitation forecast on a 0.1° grid is downloaded every day and shown in the
Jupyter notebook. It adds rainfall detail for the first two weeks to the 1.5° subseasonal (S2S) forecast.

## Data

`download_medium_range.py` writes two Zarr stores per forecast date:

| Store | Contents |
|-------|----------|
| `medium_range_precip_01.zarr` | Deterministic IFS forecast (stream `oper`, type `fc`), stored as member 0 |
| `medium_range_ensemble_precip_01.zarr` | 51 members: member 0 = the deterministic forecast, members 1-50 = the perturbed ensemble members (stream `enfo`, type `pf`) |

| Property | Value |
|----------|-------|
| Source | ECMWF open data (`ecmwf-opendata`, AWS mirror by default) |
| Run | 00 UTC on the ECMWF date (`--time 12` for the 12 UTC run) |
| Variable | `tp` (total precipitation), mm |
| Spatial resolution | 0.1° |
| Steps | 0 to 336 h (14 days), every 6 h |
| Values | Rain in each 6-hour interval (first step 0); `--accumulated` keeps the running total instead |
| Latitude | -34.5° to 22.5° (stored south to north) |
| Longitude | -21.0° to 55.5° |
| Dimensions | `number`, `step`, `latitude`, `longitude` |

The open-data server only delivers global GRIB2 files, so they are cropped to the box locally. The 50-member
file is about 7 GB and is read field by field with ecCodes, so memory use stays small.

## Pipeline

The download is too slow for the daily routine, so it is not part of `daily_download2.0.yml`. It runs in its
own workflow, `.github/workflows/medium_range_download.yml`, every day at 01:15 UTC (or by hand with
`workflow_dispatch`, optionally with a date and `force`). That workflow file must be on `main` for the schedule to
fire, but it checks out the `medium_range_dwnld` branch (`CODE_BRANCH`) and runs `download_medium_range.py` from
there, for the ECMWF date two days before the run date (the same `data/<date>/` folder as the daily S2S stores).
It uploads each finished store (one with a `.download_complete` marker) to
`gs://africa-forecasting-data/data/<date>/`, and skips the run if the ensemble store is already in the bucket.

The stores exist only for dates on which this workflow has run.

The stores are kept for 30 days after their upload. The same workflow's `retention` job runs every day and
e-mails a notice when a store is 25 days old, listing the stores and the date they will be deleted. It deletes
stores that are 30 days old. The notice goes to the repository variable `MEDIUM_RANGE_NOTIFY_EMAIL`
(comma-separated for several; Settings > Secrets and variables > Actions > Variables) through the
`RESEND_API_KEY` secret. Without the variable no notice is sent, but stores are still deleted. Each store gets
one notice (marked with a `.deletion_notice_sent` object in the store). A manual run with
`retention_dry_run` only lists what would be e-mailed about or deleted.

The daily plot `weekly_medium_range_precip.png` is unrelated to these stores. `plot_s2s.py` makes it from
`medium_range_precip.zarr`, which `download_s2s.py` builds from the 0.25° IFS ensemble.

## Notebook

In `Notebook/get_ECWMF_notebook.ipynb`, the subsection "The finer-grid medium-range forecast" at the end of
section 3 reads `medium_range_ensemble_precip_01` with `open_bucket_zarr`. It:

1. Cuts the store to the country's bounding box before loading it, then flips latitude to north-to-south like the other stores
2. Makes a running total with `cumsum('step')`, then rain per day and per week with `gef.acum_to_instant()`
3. Plots:
   - weekly ensemble mean for weeks 1 and 2
   - the same two weeks from the 46-day S2S forecast, on the same colour scale
   - daily ensemble mean for the 14 days
   - weekly totals of the deterministic forecast (member 0)
   - chance of more than a threshold (default 20 mm per week) with `gef.get_exceedance_percentage()`

All maps use `gef.panel_plot_variable()` with `gef.cmap`. If the store is missing for the chosen date, the cell
prints a message, sets `medium_range_available = False`, and the remaining medium-range cells are skipped.

At the end of section 6, "EFI and SOT for the finer-grid medium-range forecast" computes the EFI and SOT of weeks
1 and 2 with `efi_sot.EFI_SOT()`. There is no 0.1° climatology, so weeks 1 and 2 of the 1.5° m-climate from section 4
are interpolated linearly to the 0.1° grid (`m_climate_01`). Points without a climatology (west of 3°W) are left
empty. The section shows the EFI/SOT map and the full EFI next to the 1.5° EFI of the same two weeks.

The interpolated climatology still describes rain averaged over 1.5° boxes. Rain at a single 0.1° point varies
more, so the fine-grid EFI and SOT lean towards the extremes where rain is patchy. Treat them as an indication and
check them against the 1.5° EFI.

## Medium-range vs subseasonal

| Aspect | Medium-range | Subseasonal |
|--------|--------------|-------------|
| Resolution | 0.1° | 1.5° |
| Time step | 6-hourly | Daily |
| Ensemble members | 51 (including deterministic member 0) | 101 |
| Lead time | 14 days (as downloaded) | 46 days |
| Model climatology | 1.5° m-climate interpolated to 0.1° (EFI/SOT only) | 1.5° m-climate in `m-climate/` |

Use the medium-range forecast for weeks 1-2 and the subseasonal forecast for the longer outlook. There is no
0.1° model climatology: the medium-range EFI and SOT use the interpolated 1.5° one (see above), and anomalies
and terciles are only computed from the subseasonal forecast.

## Running it locally

```
pip install ecmwf-opendata xarray cfgrib zarr   # cfgrib needs the ecCodes library
python download_medium_range.py --date 2026-12-08
python download_medium_range.py --date 2026-12-08 --time 12 --outdir <folder>
```

Options: `--max-step` (default 336), `--step-interval` (default 6), `--source` (`ecmwf`, `azure`, `aws`,
`google`; default `aws`), `--accumulated`. `BOUNDING_BOX` (N,W,S,E) and `OUTPUT_DIR` can be set as environment
variables.

## Troubleshooting

If the notebook cannot find the store:
1. Check that the date is in the bucket. Only dates on which the workflow step above has run have the store.
2. Check the internet connection to Google Cloud Storage.

If the download fails, check the
[ECMWF open data documentation](https://www.ecmwf.int/en/forecasts/datasets/open-data). Open data is only kept
for a few days, so older dates cannot be downloaded again.

