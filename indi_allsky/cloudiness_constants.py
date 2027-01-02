"""Dependency-free defaults and fixed parameters for the cloudiness index."""

# Reject sensor readings that have stopped updating; this is a freshness limit,
# not a required sensor polling interval.
CLOUDINESS_SENSOR_MAX_AGE_SECONDS = 60.0
# Clear and cloudy ground-to-sky temperature differences must differ by more
# than 2 C; a smaller span makes the calibrated index overly sensitive to noise.
CLOUDINESS_CALIBRATION_MIN_SPAN_C = 2.0
CLOUDINESS_STAR_MINIMUM_COUNT = 10
# -12 degrees is the end of nautical twilight; consider -18 degrees
# (astronomical night) if star counts need stricter darkness requirements.
CLOUDINESS_STARS_MIN_SUN_ALTITUDE = -12.0
CLOUDINESS_STARS_MIN_MOON_ALTITUDE = 0.0
# Smooth short-term fluctuations while keeping the current measurement dominant.
# The current reading contributes 80%; the mean of up to three prior raw readings 20%.
CLOUDINESS_SMOOTHING_HISTORY_LENGTH = 3
CLOUDINESS_SMOOTHING_CURRENT_WEIGHT = 0.8
CLOUDINESS_SMOOTHING_HISTORY_WEIGHT = 0.2

CLOUDINESS_DEFAULT_TEMP_UNIT = 'c'
CLOUDINESS_DEFAULT_COEFFICIENT = 1.0
CLOUDINESS_DEFAULT_OFFSET_C = 0.0
CLOUDINESS_DEFAULT_STARS_WEIGHT = 0.5
CLOUDINESS_DEFAULT_STARS_CLEAR_COUNT = 0
CLOUDINESS_MIN_COEFFICIENT = 0.05
CLOUDINESS_MAX_COEFFICIENT = 10.0
CLOUDINESS_MAX_OFFSET_C = 100.0
CLOUDINESS_MAX_STAR_MINIMUM_COUNT = 1000

CLOUDINESS_DEFAULT_CALIBRATION_READING = 0.0
CLOUDINESS_INDEX_MIN = 0.0
CLOUDINESS_INDEX_MAX = 100.0
CLOUDINESS_STARS_WEIGHT_MIN = 0.0
CLOUDINESS_STARS_WEIGHT_MAX = 1.0
