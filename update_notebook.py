#!/usr/bin/env python3
"""Insert medium-range forecast integration into notebook."""
import json

nb_path = '/mnt/c/Users/Liyan/Documents/GitHub/ECMWF-S2S4AFRICA/Notebook/get_ECWMF_notebook.ipynb'

with open(nb_path, 'r') as f:
    nb = json.load(f)

# Find the wind quiver plot cell
insert_at = None
for i, cell in enumerate(nb['cells']):
    if cell['cell_type'] == 'code':
        src = ''.join(cell.get('source', []))
        if 'fig = gef.quiver_plot_variable(weekly_wind10' in src:
            insert_at = i + 1
            break

if insert_at is None:
    print("Could not find insertion point")
    exit(1)

# Create markdown cell for new section
md = {
    "cell_type": "markdown",
    "id": "2b_medium_range",
    "metadata": {},
    "source": ["# 2b. Medium-range forecast: Higher-resolution 2-week forecast\n",
              "\n",
              "In addition to the subseasonal forecast, we also load the **medium-range precipitation forecast**.\n",
              "This is a deterministic (single-member) forecast at 0.1° resolution covering 2 weeks.\n",
              "It's more detailed and reliable than the subseasonal forecast for weeks 1-2.\n"]
}

# Create code cell for loading medium-range
code1 = {
    "cell_type": "code",
    "execution_count": None,
    "id": "load_medium_range_data",
    "metadata": {},
    "outputs": [],
    "source": ["# Load medium-range precipitation forecast (0.1° resolution, 2 weeks)\n",
              "try:\n",
              "    mr_data = xr.open_zarr(f'https://storage.googleapis.com/{BUCKET}/data/{date}/ECMWF_medium_range_precip_01.zarr')\n",
              "    # Convert accumulated precipitation to daily increments\n",
              "    mr_data_daily = gef.acum_to_instant(mr_data, dim='step')\n",
              "    # Create weekly sums for comparison with S2S\n",
              "    mr_data_weekly = gef.week_sum(mr_data_daily)\n",
              "    print(f'✅ Medium-range forecast loaded: {len(mr_data.step)} time steps')\n",
              "    medium_range_available = True\n",
              "except Exception as e:\n",
              "    print(f'⚠️ Medium-range forecast unavailable: {str(e)[:100]}')\n",
              "    medium_range_available = False\n"]
}

# Create code cell for plotting daily
code2 = {
    "cell_type": "code",
    "execution_count": None,
    "id": "plot_mr_daily",
    "metadata": {},
    "outputs": [],
    "source": ["if medium_range_available:\n",
              "    # Plot first 14 days of daily precipitation\n",
              "    days_to_show = min(14, len(mr_data_daily.step))\n",
              "    mr_subset = mr_data_daily.isel(step=slice(0, days_to_show))\n",
              "    \n",
              "    fig = gef.panel_plot_variable(mr_subset, variable='tp',\n",
              "                                 forecast_timestep=mr_subset.step.values,\n",
              "                                 cmap='YlGnBu', fontsize=fontsize)\n",
              "else:\n",
              "    print('Medium-range data not available')\n"]
}

# Create code cell for weekly comparison
code3 = {
    "cell_type": "code",
    "execution_count": None,
    "id": "plot_mr_weekly",
    "metadata": {},
    "outputs": [],
    "source": ["if medium_range_available:\n",
              "    # Plot weekly totals from medium-range\n",
              "    fig = gef.panel_plot_variable(mr_data_weekly, variable='tp',\n",
              "                                 forecast_timestep=mr_data_weekly.step.values,\n",
              "                                 cmap='YlGnBu', fontsize=fontsize)\n",
              "    fig.suptitle('Medium-range Weekly Precipitation (0.1° resolution)', y=0.98)\n"]
}

# Insert all 3 cells
nb['cells'].insert(insert_at, md)
nb['cells'].insert(insert_at + 1, code1)
nb['cells'].insert(insert_at + 2, code2)
nb['cells'].insert(insert_at + 3, code3)

# Write back
with open(nb_path, 'w') as f:
    json.dump(nb, f, indent=1)

print(f"✅ Added 4 cells starting at index {insert_at}")
