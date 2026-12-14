# Mechanical Shutter / Cover Control

`indi-allsky` supports motorized shutters and lens covers to protect camera sensors from direct sunlight and precipitation.

Configure shutters in the Web UI under **Config** → **Devices** → **Mechanical Shutter / Cover Controller**.

---

## Supported Drivers

| Driver | Description | Key Settings |
|---|---|---|
| `blinka_shutter_dual_relay` | Two-relay / H-bridge 12V motor with timed travel and optional end-stop limit switches | `PIN_OPEN`, `PIN_CLOSE`, `OPEN_SECONDS`, `CLOSE_SECONDS`, `DEADTIME_SECONDS`, `INVERT_OUTPUT`, optional `PIN_LIMIT_OPEN` / `PIN_LIMIT_CLOSE` |
| `blinka_shutter_single_pin` | Single GPIO pin (latching when `OPEN_SECONDS = 0`, pulsed when `> 0`) | `PIN_OPEN`, `OPEN_SECONDS`, `INVERT_OUTPUT` |
| `blinka_shutter_servo` | PWM flip-cover servo | `PIN_OPEN`, `OPEN_DUTY`, `CLOSE_DUTY`, `OPEN_SECONDS` |
| `motorkit_shutter` | Adafruit DC & Stepper Motor HAT (PID 2348) bidirectional DC gear motor | `I2C_ADDRESS`, `MOTOR_CHANNEL` (`motor1`–`motor4`), `MOTOR_THROTTLE`, `OPEN_SECONDS`, `CLOSE_SECONDS`, `DEADTIME_SECONDS`, `INVERT_OUTPUT`, optional `PIN_LIMIT_OPEN` / `PIN_LIMIT_CLOSE` |
| `mqtt_shutter` | Smart relay / ESPHome / Tasmota cover via MQTT | `MQTT_TOPIC`, `MQTT_OPEN_PAYLOAD`, `MQTT_CLOSE_PAYLOAD` (uses `DEVICE.MQTT_*`) |
| `script_shutter` | Custom executable script or USB/IP relay wrapper | `SCRIPT_PATH` (receives `SHUTTER_ACTION=open\|close`) |

---

## Dual-Relay Wiring & Safety

* Always wire dual relays so both outputs off leaves the motor disconnected (for example, two SPDT relays forming an H-bridge).
* The `blinka_shutter_dual_relay` driver enforces an interlock: both `PIN_OPEN` and `PIN_CLOSE` are set off for `DEADTIME_SECONDS` before energizing either direction, and always turned off in a `finally` block after `OPEN_SECONDS` / `CLOSE_SECONDS` (or earlier if an active-low limit switch on `PIN_LIMIT_OPEN` / `PIN_LIMIT_CLOSE` trips).
* Set `INVERT_OUTPUT` enabled for active-low optocoupler relay boards.

---

## Trigger Policy

* **`SUN_ALT_THRESHOLD`**: Shutter opens when solar altitude is at or below this angle (default `-1.0°`) and closes above it.
* **`CLOSE_ON_RAIN` & `RAIN_DRY_HOLD_SECONDS`**: When a configured rain sensor reports rain (`> 0`), the shutter closes immediately and remains closed for `RAIN_DRY_HOLD_SECONDS` after rain stops.
