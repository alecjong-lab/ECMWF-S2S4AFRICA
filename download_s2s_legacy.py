import cdsapi
from datetime import datetime, timedelta
import os
from ecmwf.opendata import Client
import xarray as xr
import get_ECMWF_functions as gef

if "DATE_STR" in os.environ:
    date_str=os.environ["DATE_STR"]
else:
    today = datetime.today()
    two_days_earlier = today - timedelta(days=2)
    date_str = two_days_earlier.strftime("%Y-%m-%d")

print(f"Downloading data for: {date_str}")

path=f'data/{date_str}/'
os.makedirs(path, exist_ok=True)

key=os.environ["CDSAPI_KEY"]
bounding_box=list(map(float, os.environ["BOUNDING_BOX"].split(',')))
#bounding_box=list(map(float,"22.5,-21,-34.5,55.5".split(',')))

BUCKET = os.environ.get("BUCKET", "africa-forecasting-data")

client = cdsapi.Client(url="https://ecds.ecmwf.int/api",
key=key)
dataset = "s2s-forecasts"

# ============================================================
# DOWNLOADS
# ============================================================

def base_request(ftype):
    return {
        "origin": "ecmwf",
        "year": date_str[:4],
        "month": date_str[5:7],
        "day": date_str[8:],
        "forecast_type": ftype,
        "time": "00:00",
        "data_format": "grib",
        "area": bounding_box
    }

def make_retrieve_fns(edit_request):
    """
    Build a {forecast_type: callable(tmp_path)} dict that issues the CDS
    retrieve() call for both forecast types, for use with gef.ensure_group_zarr.
    """
    fns = {}
    for ftype in ['perturbed_forecast', 'control_forecast']:
        request = base_request(ftype) | edit_request
        def _retrieve(tmp_path, request=request):
            client.retrieve(dataset, request).download(tmp_path)
        fns[ftype] = _retrieve
    return fns

# ========================================================
# PRECIPITATION
# ========================================================

precip_file = (
    "ECMWF_s2s_{ftype}_forecast_precip_46days_23N-20W-37S-59E.grib"
)

edit_request_precip = {
    "level_type": "single_level",
    "variable": ["total_precipitation"],
    "leadtime_hour": ["0/to/1104/by/24"],
}

# ========================================================
# DAILY VARIABLES
# ========================================================

daily_file = (
    "ECMWF_s2s_{ftype}_CAPE_tcw_t2m_d2m_RH_42days_7N-32E-6S-43E.grib"
)

daily_leadtime_hours = [
    "0_24","24_48","48_72","72_96","96_120",
    "120_144","144_168","168_192","192_216",
    "216-240","240_264","264_288","288_312",
    "312_336","336_360","360_384","384_408",
    "408_432","432_456","456_480","480_504",
    "504_528","528_552","552_576","576_600",
    "600_624","624_648","648_672","672_696",
    "696_720","720_744","744_768","768_792",
    "792_816","816_840","840_864","864_888",
    "888_912","912_936","936-960","960_984",
    "984_1008"
]

edit_request_daily_vars = {
    "level_type": "single_level",
    "variable": [
        "2_m_dewpoint_temperature",
        "2_m_temperature",
        "convective_available_potential_energy",
        "total_column_water"
    ],
    "leadtime_hour": daily_leadtime_hours,
}

# ========================================================
# 10m WIND
# ========================================================

wind10_file = (
    "ECMWF_s2s_{ftype}_10wind_42days_7N-32E-6S-43E.grib"
)

edit_request_10wind_vars = {
    "level_type": "single_level",
    "variable": [
        "10_m_u_component_of_wind",
        "10_m_v_component_of_wind"
    ],
    "leadtime_hour": ["0/to/1008/by/24"],
}

# ========================================================
# Tmin / Tmax
# ========================================================

Tminmax_file = (
    "ECMWF_s2s_{ftype}_Tminmax_42days_7N-32E-6S-43E.grib"
)

edit_request_Tminmax_vars = {
    "level_type": "single_level",
    "variable": [
        "maximum_2_m_temperature_in_the_last_6_hours",
        "minimum_2_m_temperature_in_the_last_6_hours"
    ],
    "leadtime_hour": ["6/to/1014/by/12"],
}

# ========================================================
# 700 hPa WIND
# ========================================================

wind700_file = (
    "ECMWF_s2s_{ftype}_700wind_42days_7N-32E-6S-43E.grib"
)

edit_request_700wind_vars = {
    "level_type": "pressure",
    "level_value": ["700_hpa"],
    "variable": [
        "u_component_of_wind",
        "v_component_of_wind"
    ],
    "leadtime_hour": ["0/to/984/by/24"],
}

# ========================================================
# 500 hPa VERTICAL VELOCITY
# ========================================================

wind500_file = (
    "ECMWF_s2s_{ftype}_500wind_42days_7N-32E-6S-43E.grib"
)

edit_request_500wind_vars = {
    "level_type": "pressure",
    "level_value": ["500_hpa"],
    "variable": ["vertical_velocity"],
    "leadtime_hour": ["0/to/984/by/24"],
}

# ========================================================
# 10m WIND (separate bounding box)
# ========================================================

alt_bounding_box = [20, 45, -20, 120]

wind10_alt_file = (
    "ECMWF_s2s_{ftype}_10wind_42days_20N-45E-20S-120E.grib"
)

edit_request_10wind_alt_vars = {
    "level_type": "single_level",
    "variable": [
        "10_m_u_component_of_wind",
        "10_m_v_component_of_wind"
    ],
    "leadtime_hour": ["0/to/1008/by/24"],
    "area": alt_bounding_box,
}

# ========================================================
# SST (daily averaged, separate bounding box)
# ========================================================

sst_file = (
    "ECMWF_s2s_{ftype}_sst_42days_20N-45E-20S-120E.grib"
)

edit_request_sst_vars = {
    "level_type": "single_level",
    "variable": ["sea_surface_temperature"],
    "leadtime_hour": daily_leadtime_hours,
    "area": alt_bounding_box,
}

# ========================================================
# SST (Nino3.4 monitoring domain): a narrow 5N-5S band but nearly the
# full longitude circle, since the CDS "area" filter can't itself
# express a box that crosses the antimeridian like Nino3.4 (170E-120W) -
# fetch the whole band instead and select the wraparound box locally
# ========================================================

nino34_bounding_box = [5, -180, -5, 179.5]

sst_nino34_file = (
    "ECMWF_s2s_{ftype}_sst_nino34_42days_5N-180W-5S-180E.grib"
)

edit_request_sst_nino34_vars = {
    "level_type": "single_level",
    "variable": ["sea_surface_temperature"],
    "leadtime_hour": daily_leadtime_hours,
    "area": nino34_bounding_box,
}

# ========================================================
# PRECIPITATION (alt bounding box, Indian Ocean) - daily cadence (like the
# main precip_file group) so downstream code can build a daily timeseries;
# previously this was fetched weekly-only (by/168) to cut download volume,
# so anything reading the resulting zarr that assumed 7-day-spaced steps
# needs to subselect those same weekly marks from the daily series itself
# ========================================================

precip_alt_file = (
    "ECMWF_s2s_{ftype}_forecast_precip_46days_20N-45E-20S-120E.grib"
)

edit_request_precip_alt = {
    "level_type": "single_level",
    "variable": ["total_precipitation"],
    "leadtime_hour": ["0/to/1104/by/24"],
    "area": [20, 30, -20, 120],
}

# ========================================================
# TOTAL COLUMN WATER (Indian Ocean domain)
# ========================================================

indian_ocean_bounding_box = [20, -30, -20, 120]

tcw_file = (
    "ECMWF_s2s_{ftype}_tcw_46days_20N-30W-20S-120E.grib"
)

edit_request_tcw = {
    "level_type": "single_level",
    "variable": ["total_column_water"],
    "leadtime_hour": daily_leadtime_hours,
    "area": indian_ocean_bounding_box,
}

# ========================================================
# 300-1000 hPa SPECIFIC HUMIDITY & U WIND (Indian Ocean domain)
# ========================================================

q_u_leadtime_hours = [str(h) for h in range(0, 1105, 24)]

q_u_file = (
    "ECMWF_s2s_{ftype}_q_u_46days_20N-30W-20S-120E.grib"
)

edit_request_q_u = {
    "level_type": "pressure",
    "level_value": ["300_hpa", "500_hpa", "700_hpa", "850_hpa", "925_hpa", "1000_hpa"],
    "variable": ["specific_humidity", "u_component_of_wind"],
    "leadtime_hour": q_u_leadtime_hours,
    "area": indian_ocean_bounding_box,
}

# ============================================================
# DOWNLOAD + COMBINE EACH VARIABLE GROUP
# Each group is only downloaded/recombined if its zarr isn't already
# complete locally or restorable from GCS (see gef.ensure_group_zarr).
# ============================================================

groups = [
    (precip_file, f"ECMWF_s2s_precip_{date_str}", edit_request_precip),
    (daily_file, f"ECMWF_s2s_daily_vars_{date_str}", edit_request_daily_vars),
    (wind10_file, f"ECMWF_s2s_10wind_{date_str}", edit_request_10wind_vars),
    (Tminmax_file, f"ECMWF_s2s_Tminmax_{date_str}", edit_request_Tminmax_vars),
    (wind700_file, f"ECMWF_s2s_700wind_{date_str}", edit_request_700wind_vars),
    (wind500_file, f"ECMWF_s2s_500wind_{date_str}", edit_request_500wind_vars),
    (wind10_alt_file, f"ECMWF_s2s_10wind_alt_{date_str}", edit_request_10wind_alt_vars),
    (sst_file, f"ECMWF_s2s_sst_{date_str}", edit_request_sst_vars),
    (sst_nino34_file, f"ECMWF_s2s_sst_nino34_{date_str}", edit_request_sst_nino34_vars),
    (precip_alt_file, f"ECMWF_s2s_precip_alt_{date_str}", edit_request_precip_alt),
    (tcw_file, f"ECMWF_s2s_tcw_{date_str}", edit_request_tcw),
    (q_u_file, f"ECMWF_s2s_q_u_{date_str}", edit_request_q_u),
]

# Optional comma-separated store names to leave out, e.g. "sst,tcw,q_u" (the part
# between ECMWF_s2s_ and the date). Unset downloads everything.
skip_stores = {s.strip() for s in os.environ.get("SKIP_STORES", "").split(",") if s.strip()}
unknown_stores = skip_stores - {g[1][len("ECMWF_s2s_"):-len(f"_{date_str}")] for g in groups}
if unknown_stores:
    print(f"::warning::SKIP_STORES has unknown store name(s): {', '.join(sorted(unknown_stores))}")

for filename, zarr_name, edit_request in groups:
    if zarr_name[len("ECMWF_s2s_"):-len(f"_{date_str}")] in skip_stores:
        print(f"Skipping {zarr_name} (SKIP_STORES)")
        continue
    gef.ensure_group_zarr(
        date_str, path, BUCKET,
        filename, zarr_name,
        make_retrieve_fns(edit_request)
    )

try:
    #download medium range precip
    client = Client("ecmwf", beta=False)

    medium_zarr_path = f'{path}/medium_range_precip.zarr'
    medium_gcs_prefix = f'data/{date_str}/medium_range_precip.zarr'

    if os.path.isdir(medium_zarr_path) and gef.is_complete(medium_zarr_path):
        print(f"{medium_zarr_path} already complete locally, skipping medium range download")
    elif gef.restore_zarr_from_gcs(BUCKET, medium_gcs_prefix, medium_zarr_path) and gef.is_complete(medium_zarr_path):
        print(f"Restored {medium_zarr_path} from GCS")
    else:
        filename1 = f'{path}/medium-tp-{date_str}-mean-pf_big.grib'
        filename2 = f'{path}/medium-tp-{date_str}-mean-cf_big.grib'

        gef.ensure_grib_downloaded(
            filename1, None,
            lambda tmp_path: client.retrieve(
                date=date_str,
                time=0,
                step=[0,168,336],
                stream="enfo",
                type="pf",
                levtype="sfc",
                param=['tp'],
                target=tmp_path,
            ),
            BUCKET,
        )

        gef.ensure_grib_downloaded(
            filename2, None,
            lambda tmp_path: client.retrieve(
                date=date_str,
                time=0,
                step=[0,168,336],
                stream="oper",
                type="fc",
                levtype="sfc",
                param=['tp'],
                target=tmp_path,
            ),
            BUCKET,
        )

        data_medium_pf=xr.open_dataset(filename1,engine='cfgrib').sel(longitude=slice(bounding_box[1],bounding_box[3]),latitude=slice(bounding_box[0],bounding_box[2]))
        data_medium_cf=xr.open_dataset(filename2,engine='cfgrib').assign_coords({'number':0}).sel(longitude=slice(bounding_box[1],bounding_box[3]),latitude=slice(bounding_box[0],bounding_box[2]))
        data_medium=xr.concat([data_medium_pf,data_medium_cf],dim='number')
        data_weekly_medium=data_medium.diff('step')*1000
        data_weekly_medium.tp.attrs=data_medium_pf.tp.attrs
        data_weekly_medium.tp.attrs['units']='mm'

        data_weekly_medium.to_zarr(medium_zarr_path)
        gef.mark_complete(medium_zarr_path)

        os.remove(filename1)
        os.remove(filename1+'.5b7b6.idx')
        os.remove(filename2)
        os.remove(filename2+'.5b7b6.idx')
except:
    print('medium range is unavailable')
