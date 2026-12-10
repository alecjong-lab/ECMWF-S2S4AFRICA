#!/usr/bin/env python3
"""Test the medium-range integration code for syntax errors."""

import sys
import ast

# Cell 60: Data Loading
code_cell_60 = """
try:
    mr_data = xr.open_zarr(f'https://storage.googleapis.com/{BUCKET}/data/{date}/ECMWF_medium_range_precip_01.zarr')
    mr_data_daily = gef.acum_to_instant(mr_data, dim='step')
    mr_data_weekly = gef.week_sum(mr_data_daily)
    print(f'✅ Medium-range forecast loaded: {len(mr_data.step)} time steps')
    medium_range_available = True
except Exception as e:
    print(f'⚠️ Medium-range forecast unavailable: {str(e)[:100]}')
    medium_range_available = False
"""

# Cell 61: Daily plots
code_cell_61 = """
if medium_range_available:
    days_to_show = min(14, len(mr_data_daily.step))
    mr_subset = mr_data_daily.isel(step=slice(0, days_to_show))
    
    fig = gef.panel_plot_variable(mr_subset, variable='tp',
                                 forecast_timestep=mr_subset.step.values,
                                 cmap='YlGnBu', fontsize=fontsize)
else:
    print('Medium-range data not available')
"""

# Cell 62: Weekly plots
code_cell_62 = """
if medium_range_available:
    fig = gef.panel_plot_variable(mr_data_weekly, variable='tp',
                                 forecast_timestep=mr_data_weekly.step.values,
                                 cmap='YlGnBu', fontsize=fontsize)
    fig.suptitle('Medium-range Weekly Precipitation (0.1° resolution)', y=0.98)
"""

test_codes = {
    "Cell 60 (Load Data)": code_cell_60,
    "Cell 61 (Daily Plots)": code_cell_61,
    "Cell 62 (Weekly Plots)": code_cell_62,
}

print("=" * 60)
print("TESTING MEDIUM-RANGE INTEGRATION CODE")
print("=" * 60)

all_valid = True
for name, code in test_codes.items():
    try:
        ast.parse(code)
        print(f"\n✅ {name}")
        print(f"   Syntax: VALID")
    except SyntaxError as e:
        print(f"\n❌ {name}")
        print(f"   Syntax error: {e}")
        all_valid = False

print("\n" + "=" * 60)
if all_valid:
    print("✅ ALL CELLS PASSED SYNTAX VALIDATION")
    print("=" * 60)
    sys.exit(0)
else:
    print("❌ SOME CELLS HAVE SYNTAX ERRORS")
    print("=" * 60)
    sys.exit(1)
