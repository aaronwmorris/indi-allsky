# Charts

Select **Charts > Manage charts** to open the settings below the chart grid.
Settings start closed when entering or returning to the Charts page, including
after saving; select **Manage charts** again to reopen them.
Add, remove, or reorder custom charts, then select **Save Configuration** at the
top of the settings. **Reload on Save** defaults to unchecked and chart edits
leave your choice unchanged. Select it to restart capture and apply saved-image
chart changes; otherwise capture-side changes wait until the next service reload.
After disabling saved-image
charts, the existing latest image retains its baked charts until a new frame is
captured; existing files are not rewritten.
**History** selects charts on the Charts page. **Browser** independently selects
live charts over the latest-image view; **Saved image** writes charts into new
capture images. Select either destination or both, including different charts for
each. Existing nine-slot configurations load automatically, and both image
destinations default to off. Up to 64 custom charts are
supported as a safety bound.

Chart settings are saved only from Manage charts; the general Settings form does
not submit chart settings. Legacy nine-slot settings are converted to custom
definitions when loaded and stored in that format on the next configuration
save. Their IDs, sources, minima and destination preferences are retained. A
legacy slot with an unknown source or non-numeric minimum falls back to that
slot's default instead of stopping the configuration from loading. Each such
value is logged once per process until the next save stores the replacement.
Removing every custom chart leaves an empty list rather than restoring the old slots.

## Axes

The existing time-history choices, time labels, line/point behavior, and detection
bars are retained. Standard and custom charts automatically scale to their
actual readings with range padding, rather than forcing zero or inherited
legacy minima into the range. Detection retains its binary baseline and
histogram scaling is unchanged. Missing readings appear as gaps rather than
fabricated zeroes. History labels show capture times as HH:MM, not sample
numbers; point tooltips retain HH:MM:SS precision.

Each standard or custom chart has a sliders icon in the chart settings.
Its **Y-axis limits** control accepts an optional minimum and maximum. Blank
values use automatic data-based scaling. Explicit values set a fixed
bound; if both are entered, the minimum must be below the maximum. Clearing both
restores the default behavior. A single bound still applies when there are no
readings, so an empty chart shows the same range in the browser and saved image.
Limits apply to history, browser and saved-image
charts, and remain attached to the chart when it is renamed or reordered.
Histogram scaling is unchanged.

## Image Overlays

Browser history and Saved image history are separate dropdowns in the image-chart
settings, from one minute to 24 hours. Saved history inherits the previous shared
history duration until configured separately. Save with Reload on Save selected
to apply a saved-history change to subsequent captures. Both image destinations
show the full selected time window ending at the latest capture reading, with
points positioned by their capture times. Periods without captured history stay
blank rather than stretching recent samples across the whole window. Charts use stored
per-frame sensor readings for that camera, followed by the current frame once;
they do not repeat the latest sensor value over older timestamps. Older frames
without a selected sensor value appear as gaps. An explicit zero minimum can make small
temperature or humidity changes appear flat; set tighter Y-axis limits to inspect
those variations. Top offset, width, and opacity remain shared by both image destinations.
The opacity slider displays its current percentage while adjusting, also available
on hover and to assistive technology.
Browser charts avoid the status message, scroll within the image area and are
included in fullscreen. They appear on the right when saved-image charts are
also configured. Browser-only charts do not modify image files.

Each image destination allows up to four selected charts, independently of the
History page. Selecting a fifth displays the inline validation error. Image
charts use two columns, with charts three and four directly below the first row
and no gap between panels. Browser grids scroll on narrow displays rather than
shrinking individual charts. Saved images too narrow for two columns retain one
column; charts that cannot fit are still skipped rather than resized.

Browser charts start below the recorded image-label bounds and status message.
Drag any chart header with a mouse or touch to move the browser chart group;
its position is remembered per camera in this browser. All browser charts form
one block: three charts use two in the first row and one in the second; four use
two per row. One X at the block's upper-right corner dismisses the entire block
for the current page, without changing saved-image charts or configuration.
The block stays hidden through data refreshes; reloading the page restores it.
Double-click a header to
restore automatic placement. Focus a header and use arrow keys to move it,
or Shift plus arrow keys for fine adjustment. Placement follows image scaling,
window resizing, and fullscreen. Older images without label-bound metadata use
the configured top offset until a new capture supplies the bounds.

Browser and saved-image charts use 2.25 times the configured width and a height
of 336 px (585 x 336 px at the default width). All four cells have those same
dimensions; the full default 2x2 box is 1170 x 672 px, with no gaps. Charts may
extend beyond the image-label text block; width is limited only by the image's
available space for saved images; Browser grids scroll rather than shrink.
Browser rendering mirrors saved images with square, unblurred panels, bold
two-line titles, four-significant-digit readings, matching cyan line and marker
weights, and five evenly spaced Y-axis values including both endpoints. Both show clearance below
the title and use the same data-range padding and configured Y-axis limits.
Browser cells, text, and strokes follow the displayed photo's source-pixel scale,
so they match baked charts when the image is resized or shown in fullscreen.
The close control retains its normal size and the block remains draggable.
Both use evenly spaced horizontal time labels showing hours and minutes
without seconds. Both axes use the saved-image Y-axis's 11-point font size;
Browser axes use the equivalent raster size before image scaling (15.28 CSS pixels), with fewer ticks
on narrow charts to keep labels readable. The main History page uses its existing
axis fonts with capture-time labels and the same data-based Y-axis scaling.

Saved-image charts are rendered with Matplotlib's headless Agg backend after
image labels and before compression. They sit below upper-left labels in up to
two rows and two columns, without resizing the image. Charts that cannot
fit are skipped with a capture-log warning. They include camera-specific history
and the current frame, and are disabled in focus mode. New latest images, saved
images, thumbnails, uploads and timelapses built from those images contain the
charts. Existing files, raw/FITS images, keograms, panoramas and circular-display
outputs are not changed, and measurements occur before chart compositing.
The chart subsystem owns the capture adapter and its camera-history query.

### Optional Matplotlib dependency

Saved-image charts are optional and do not add Matplotlib to the standard runtime
requirements. During `setup.sh`, choose **Saved-image Chart Rendering** to install
Matplotlib and its compiled dependencies. This avoids imposing a large scientific
package and potentially lengthy native build on installations that do not use
the feature, especially older 32-bit Raspberry Pi systems. Existing installations
can install it in the capture virtual environment with
`pip install -r requirements/requirements_charts.txt`. If it is not installed,
capture continues normally and logs the missing optional renderer when a saved-image
chart is selected. Browser charts and the Charts history page do not require
Matplotlib.

On Raspberry Pi, Matplotlib and its compiled dependencies (`kiwisolver`, `contourpy`,
`fonttools`) may be available from prebuilt [piwheels](https://www.piwheels.org/project/matplotlib/)
wheels, depending on the OS and Python version. Where no compatible wheel exists,
pip may need to build from source; on a Pi Zero or Pi 1 that can take a long time.
The armv6l + Python 3.13 (Debian 13) combination already fails on the existing
numpy pin, independently of Matplotlib. Rendering draws one small figure per
selected chart (at most four) per capture, so leave saved-image charts off on
very slow boards if capture time matters.

A missing renderer is logged without stopping capture. Render failures log one
traceback per consecutive failure sequence while capture keeps retrying; a
successful render allows the next failure to be logged again.

## Code Flow

The shared model in [charts.py](../../indi_allsky/charts.py) defines and validates
chart configuration and builds the page, overlay and editor context
(`chart_page_context`, `chart_overlay_context`, `chart_editor_context`).
[ChartView](../../indi_allsky/flask/views.py) and the latest-image views only pass
those through; keep chart-specific logic in the shared model rather than the views.
`JsonChartView` retrieves history and prepares the response using the shared model.
[allsky-charts.js](../../indi_allsky/flask/static/js/allsky-charts.js) requests
that data, prepares overlay time-series points, and updates Chart.js panels.
[chart-editor.js](../../indi_allsky/flask/static/js/chart-editor.js) handles
editing and submits settings to `AjaxChartConfigView`; it does not fetch chart
history or render the charts. Saved-image charts use the capture adapter and
renderer in the shared model.

`CUSTOM` stores ordered definitions with a stable `id`, a sensor `source`, an
optional `label`, and a legacy `min`. Blank labels resolve from camera metadata
for display without changing the saved definition. The legacy minimum is retained
for compatibility, not applied as a custom axis bound. Optional explicit bounds
live separately in `AXIS_LIMITS`, keyed by ID; the three destination ID lists
select which charts appear. The server migrates legacy slots and normalizes and
validates settings before the editor receives them, and validates them again
when saving. Browser and saved-image renderers use the same normalized model.
For remote cameras, selections are mapped to remote IDs by ID or source; the
editor still changes the local configuration.

## Future Sources

[The shared model](../../indi_allsky/charts.py) defines stable chart IDs, numeric
sources, labels, and validation. Future windspeed or MLX cloudiness features can
publish readings in existing `sensor_user_N` or `sensor_temp_N` image metadata
slots without changing either renderer. Dedicated named sources need an entry in
`METADATA_SOURCES` and the configuration form's `CUSTOM_CHART_choices`.
This implementation does not depend on those pending sensor PRs.

Capture publishes dynamic definitions for synced cameras. Local cameras use
current settings; remote selections match IDs, falling back to source keys.
Older cameras' nine-slot metadata remains readable. For older receiving servers,
capture also derives nine compatibility slots from the first nine custom
definitions in their configured order. Unused slots are marked Unset; automatic
minima use the older format's zero default. Older servers cannot display more
than nine custom charts or custom names and may show empty slots as zeroes.
`AXIS_LIMITS` stores optional bounds by chart ID. `OVERLAY_IDS` retains its existing
browser-only meaning; `SAVED_IMAGE_IDS` stores the independent capture selections.

## Validation

Run `python -m pytest tests/test_charts.py`. Tests cover the shared model and
isolated production handler, validator, persistence, reload queue, metadata and
template paths, plus real SQLite history and decoded raster output.
The preview at `http://127.0.0.1:5068/charts` uses production scripts/templates and
the raster compositor with sample data and memory-only settings. It is not a full
Linux Flask/camera integration test.