# Cloudiness Index

The Cloudiness Index is an empirical local estimate, not a measurement of the
percentage of the sky covered by clouds. It can use the MLX infrared sensor,
camera star detections, or both.

## Measurement sources

### MLX infrared

The MLX provider compares the live ambient-to-sky infrared temperature
difference with locally recorded clear-sky and cloudy-sky reference readings.
It can operate during the day and night.

When an MLX sensor is detected, **Enable cloudiness index by MLX sensor** (on by
default) controls whether it is used. Turn it off to use star count alone; the
saved MLX calibration is kept.

#### Recording the four reference readings

The calibration consists of four temperatures, recorded as two pairs:

1. **Clear sky:** record the MLX sky temperature and the ambient/ground
   temperature at the same time under a genuinely clear sky.
2. **Overcast sky:** record both temperatures again under a uniformly cloudy
   sky, preferably with similar ambient conditions.
3. Enter the clear sky and clear ambient values in the clear-reference fields.
   Enter the overcast sky and overcast ambient values in the cloudy-reference
   fields. Select the unit used for those readings.
4. Check that the clear ambient-minus-sky difference is more than 2 °C greater
   than the overcast difference. If it is not, the readings do not provide a
   usable calibration span.

For an MLX90614/90615, the paired ambient channel is used by default. Where a
separate hardware ambient-temperature sensor is available, enable **Use
External Ambient Sensor** and select that sensor before recording both pairs.
This avoids using the MLX package's own ambient reading as the ground reference.
The MLX device can warm its surroundings and its ambient channel can be
influenced by self-heating, enclosure design and airflow. Keep the sensor
installation unchanged while recording the references, and allow temperatures
to settle before taking each pair. Do not mix ambient readings from different
sources within one calibration.

### Camera star count

The camera provider estimates night-time cloudiness from the number of stars
detected in the configured star-detection region. It is available only when
night-time star detection has run successfully.

Enable **Enable cloudiness index by star count** independently of the overall
Cloudiness Index switch. This provider requires Star Detection and is only used
when the Sun is at least 12° below the horizon and the Moon is below the
horizon. It is suppressed during astronomical twilight and whenever the Moon
is above the horizon, because both conditions can reduce detected stars even
under clear skies. Set **Minimum Star Count Floor** (default 10) to the lower calibration
anchor. A successful detection returning zero stars, or a count from 1 up to
this floor, maps to 100 cloudiness; counts above it are scaled toward the
clear-night reference. A failed detector run remains unavailable. Zero stars
does not prove an overcast sky: fog, a covered lens or another obstruction can
also suppress detections, so keep the optical path clear when interpreting
this reading.

Set **Clear-Night Reference Star Count(s)** to the number of stars detected
during a representative clear night. This is the upper reference and maps to
0 cloudiness. For one camera, enter a single integer. For multiple cameras,
enter a JSON object keyed by camera database ID, for example
`{"1": 240, "2": 175}`. Each camera's reference must be greater than the
minimum star-count floor. Counts above the clear-night reference remain at 0.

This is a camera-specific calibration: changes to the camera, lens, field of
view, gain, exposure, star-detection threshold or detection region can change
the count. Revisit the reference after materially changing those settings.
For multiple cameras, provide a separate entry for each camera ID rather than
assuming their counts are interchangeable.

Star count is an indirect indicator. Moonlight, light pollution, haze,
transparency, focus, exposure and gain can all affect the number of detected
stars. A low count is therefore not proof of cloud cover. The Moon-above-horizon
rule is deliberately conservative: during those periods the star provider is
unavailable, while a valid MLX reading can still be used. Star-count
cloudiness is unavailable during daylight and when star detection did not
produce a usable result.

## Source selection

- **Daytime:** MLX is the sole source. Camera star count is not used.
- **Night-time, both enabled and valid:** the indices are blended using the configured star-count contribution (default 0.5). Set it to 0 for MLX only or 1 for star count only.

The night-time blend is:

```text
cloudiness = MLX * (1 - star_weight) + stars * star_weight
```

The weight is configurable from 0 to 1. The default of 0.5 is a starting
point, not a claim that both measurements have equal reliability. Compare the
two individual readings with local observations before choosing a different
weight.
- **Night-time, one valid:** the available source is used regardless of the configured weight.
- **Neither valid:** the cloudiness index is unavailable.

Camera-only installations can use the star-count provider at night without
installing an MLX sensor. They do not receive daytime cloudiness estimates.
When MLX is configured, its existing temperature calibration and calculation
remain unchanged.

## Interpretation

The index is installation-specific and should be treated as a trend indicator.
It is not a calibrated meteorological cloud-cover measurement. Compare it with
local observations before relying on thresholds or automation based on it.
