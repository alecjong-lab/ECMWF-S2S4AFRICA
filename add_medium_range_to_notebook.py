#!/usr/bin/env python3
"""Add medium-range forecast cells to the notebook."""
import json
import sys

notebook_path = '/mnt/c/Users/Liyan/Documents/GitHub/ECMWF-S2S4AFRICA/Notebook/get_ECWMF_notebook.ipynb'

with open(notebook_path, 'r') as f:
    nb = json.load(f)

# Find insertion point (after wind10 cell)
insert_index = None
for i, cell in enumerate(nb['cells']):
    if cell.get('cell_type') == 'code':
        source_text = ''.join(cell.get('source', []))
        if 'quiver_plot_variable(weekly_wind10' in source_text:
            insert_index = i + 1
            break

if insert_index is None:
    print("ERROR: Could not find insertion point")
    sys.exit(1)

print(f"Inserting at index {insert_index}")

# Markdown section header
md_cell = {
    "cell_type": "markdown",
    "id": "medium_range_heading",
    "metadata": {},
    "source": ["# 2b. Medium-range forecast: Higher-resolution 2-week detailed forecast\n",
              "\n", "The medium-range forecast provides a **deterministic forecast** at 0.1° resolution\n",
              "for up to 2 weeks. The higher resolution and shorter lead time make it more reliable\n",
              "than the subseasonal forecast for weeks 1-2.\n"]
}

# Code cell 1: Load data
code_cell_1 = {
    "cell_type": "code",
    "execution_count": None,
    "id": "load_medium_range",
    "metadata": {},
    "outputs": [],
    "source": ["try:\n",
              "    mr_data = xr.open_zarr(f'https://storage.googleapis.com/{BUCKET}/data/{date}/ECMWF_medium_range_precip_01.zarr')\n",
              "    mr_daily = gef.acum_to_instant(mr_data, dim='step')\n",
              "    mr_weekly = gef.week_sum(mr_daily)\n",
              "    print('✅ Medium-range data loaded successfully')\n",
              "except Exception as e:\n",
              "    mr_daily = None\n",
              "    mr_weekly = None\n",
              "    print(f'⚠️ Medium-range data unavailable: {e}')\n"]
}

# Insert cells
nb['cells'].insert(insert_index, md_cell)
nb['cells'].insert(insert_index + 1, code_cell_1)

with open(notebook_path, 'w') as f:
    json.dump(nb, f, indent=1)

print("✅ Medium-range cells added successfully")
