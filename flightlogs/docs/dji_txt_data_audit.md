# DJI TXT data audit — dji-log-parser 0.5.7

## Scope and sample

This audit compares the pinned `dji-log-parser` 0.5.7 types with Suite/FlightPlan's Rust wrapper, Python importer, and `FlightLog` model. It inspected a retained, successfully decrypted v14 Mavic 4 Pro-context source in place. The binary was not copied or modified. Parser 0.5.7 does not name Mavic 4 Pro; it reports `ProductType::Unknown(137)`, so the aircraft identity comes from the retained source/application context rather than the parser enum.

The sample contained 31,905 normalized frames over 2,127.2 seconds (2,120.4 airborne), 3 video sessions, 0 photo events, 29 maximum satellites, and 0 signal-loss events longer than one second. Header `captureNum` and `videoTime` were both zero despite raw camera records proving video activity.

Counts below are record counts unless marked as an event count. “Used” means used by the current Rust/Python import path. `0` means the variant/field exists in parser 0.5.7 but was absent from this sample.

## Raw record inventory

| Source record and field | Meaning | Present in sample | Records/events | Already used | Stored model field | Recommended use | Reliability / interpretation concerns | Storage recommendation |
|---|---|---:|---:|---|---|---|---|---|
| `OSD.longitude`, `latitude`, `altitude` | Aircraft position and altitude | Yes | 31,906 | Yes | `takeoff_latlong`, altitude summaries | Track/derived event positions | Coordinates require validity filtering; altitude datum differs by field | Generated on demand; selected summaries |
| `OSD.speedX`, `speedY`, `speedZ` | Body/earth-axis velocities | Yes | 31,906 | Yes | `max_speed_mph`, `maximum_vertical_speed_mps` | Separate ascent and descent maxima | Sign convention for Z must remain explicit; horizontal speed is vector magnitude | Summary fields |
| `OSD.pitch`, `roll`, `yaw` | Aircraft attitude | Yes | 31,906 | No | — | Flight reconstruction and anomaly review | High-volume telemetry; yaw wrapping | Generated on demand |
| `OSD.flightMode`, `flightAction`, `appCommand` | Controller mode, action, app command | Yes | 31,906 | Mode set only | `flight_modes` | Ordered mode/RTH/takeoff/landing event timeline | Enum meanings vary by firmware; transitions are stronger than repeated samples | Event records |
| `OSD.goHomeStatus`, `flightAction`, `appCommand` | RTH state and possible initiation reason | Yes | 31,906 | No | — | Record RTH initiation/completion and best available reason | Reason requires correlating three enums and warnings; do not infer from mode alone | Event records |
| `OSD.rcOutcontrol` | RC link considered out of control | Yes | 31,906 | Yes | `signal_losses` (>1 s only) | Loss/reconnection timeline and duration | Sampled state; brief gaps may be below record interval | Event records plus summary |
| `OSD.gpsNum`, `gpsLevel`, `isGpsValid`, `nonGpsCause` | Satellite count, DJI quality ordinal, validity/failure cause | Yes | 31,906 | Yes, except cause | satellite/GPS summary fields | GPS degradation events and quality charts | `gpsLevel` is an ordinal, not percent; initial zero samples are common | Summary plus events |
| `OSD.groundOrSky`, `isMotorUp`, `motorRevolution` | Motor and airborne state | Yes | 31,906 | Airborne duration only | `air_time` | Motor start, takeoff, landing, motor stop events | Transition-based; first/last record may truncate lifecycle | Event records |
| `OSD.motorStartFailedCause`, `isMotorBlocked`, `isNotEnoughForce` | Motor faults | Yes | 31,906 | No | — | Safety events | Default enum values serialize as present even when no fault; gate on state | Event records |
| `OSD.isVisionUsed`, `isSwaveWork`, `waveError` | Vision/ultrasonic state | Yes | 31,906 | No | — | Sensor availability/fault events | Not obstacle distance data | Event records or ignore |
| `OSD.isOutOfLimit`, `voltageWarning`, compass/IMU/barometer/vibration flags | Limits and aircraft warnings | Yes | 31,906 | Some messages only | warnings/battery summaries | Structured safety flags | Some enums have nonzero normal variants; decode semantically | Event records |
| `Home.longitude`, `latitude`, `altitude`, `isHomeRecord` | Recorded home point | Yes | 4,242 | Altitude fallback only | `above_sea_level_ft` | Initial home and material home-point changes | Repeated state; compare only valid coordinates with tolerance | Event records plus initial summary |
| `Home.goHomeMode`, `hasGoHome`, `goHomeHeight` | RTH configuration/state | Yes | 4,242 | No | — | Corroborate RTH and capture configured height | `hasGoHome` was false in this sample; semantics may be firmware-specific | Event/summary |
| `Home` limit, compass, IOC, beginner/dynamic-home fields | Flight configuration and limit states | Yes | 4,242 | No | — | Configuration snapshot and limit warnings | Mostly repeated configuration | Summary fields; events for changes |
| `Gimbal.pitch`, `roll`, `yaw`, `yawAngle`, `mode` | Gimbal orientation and operating mode | Yes | 42,535 | No | — | Media orientation and inspection evidence | Very high rate; coordinate/reference convention needs validation | Generated on demand; media-event snapshot |
| `Gimbal` limit/stuck/calibration/click fields | Gimbal status and control events | Yes | 42,535 | No | — | Gimbal fault/limit events | Repeated booleans require edge detection | Event records |
| `Camera.isShootingSinglePhoto` | Photo capture state | Yes | 2,117 / 0 true | Yes | `photos` | Count false→true capture events | Good event signal; burst/panorama semantics need fixture validation | Summary plus event records |
| `Camera.isRecording`, `recordTime` | Recording state and elapsed clip time | Yes | 2,117 / 159 active; 3 sessions | Yes | `videos` | Clip start/stop, duration, position, gimbal snapshot | Camera records lack their own timestamp; align to normalized record timeline; truncated logs possible | Summary plus event records |
| `Camera.workMode`, `cameraType` | Camera operating mode/type | Yes | 2,117 | No | — | Context for captures/clips | Mode is not a capture event; never count samples in Capture mode | Media-event snapshot |
| `Camera` SD-card/capacity/disable/storage fields | Camera/storage health and remaining capacity | Yes | 2,117 | No | — | Storage warnings and diagnostics | Capacity changes are not media counts | Events; otherwise generated on demand |
| `CenterBattery.*` | Legacy battery voltage/current/capacity, six cells, temperature, cycle count | No | 0 | Yes when available | battery summary fields | Continue version-dependent fallback | Absent on this v14 aircraft | Summary fields |
| `SmartBattery.*` | Go-home/landing energy estimates and battery thresholds | No | 0 | Limited | battery summaries | Energy-reserve and forced-landing warnings | Absent here; status bits require careful decoding | Summary/events |
| `SmartBatteryGroup::Static` capacity, `loopTimes`, life/type | Modern battery design and cycle metadata | Yes | 1 | Yes | `battery_cycle_count`, `battery_life_raw` | Battery health snapshot | Sample decoded `loopTimes=512`, implausible as cycles; validate byte/version semantics before product use | Summary only after validation |
| `SmartBatteryGroup::Dynamic` voltage/current/capacity/temp/state | Modern battery telemetry | Yes | 6,348 total group records | Yes | voltage/capacity/temp summaries | Energy use, sag, current and thermal summaries | Current sign and unit should be verified; repeated high-rate samples | Summary; generated chart |
| `SmartBatteryGroup::SingleVoltage` cell voltages | Per-cell voltages | Yes | within 6,348 group records | Yes | min/max cell voltage | Cell imbalance and sag | Wrapper may estimate cells when missing; retain provenance flag | Summary; generated chart |
| `ComponentSerial.componentType`, `serial` | Component identity | Yes | 1 | Yes | source/model serial fields | Equipment matching | Sensitive; multiple distinct values are treated as ambiguous | Redacted summary/identity link |
| `AppTip.message`, `AppWarn.message`, `AppSeriousWarn.message` | Human-readable DJI events | No | 0 | Yes | DJI message text fields | Preserve deduplicated warnings when present | Localized/free text; absence does not prove no structured warning flags | Event records; bounded summary |
| `OFDM.signalPercent`, `isUp` | Link quality/direction | Yes | 8,508 | No | — | Link degradation/recovery chart and events | Meaning of `isUp` needs empirical validation; zero may mean missing for some samples | Event records plus summary |
| `RC` sticks, wheel, buttons, mode switch | Physical controller inputs | No | 0 | No | — | Pilot-input reconstruction | Absent for this aircraft/log version | Generated on demand |
| `RCDisplayField` aileron/elevator/throttle/rudder/gimbal | Normalized controller-display inputs | Yes | 11,493 | Frame sticks only, not stored | — | Pilot-input reconstruction around incidents | Center/calibration scale must be normalized before interpretation | Generated on demand |
| `RCGPS.*` | Controller GPS/time/accuracy | No | 0 | No | — | Controller location when available | Sensitive and absent here | Generated on demand |
| `AppGPS.longitude`, `latitude` | Mobile-device/app GPS | No | 0 | No | — | Operator-location diagnostics | Highly sensitive; accuracy not included | Ignore by default / generated on demand |
| `VirtualStick` modes and roll/pitch/yaw/throttle | Automated/virtual-stick commands | No | 0 | No | — | Automation-control audit | Commands are not measured aircraft response | Event/generated on demand |
| `MCParams.failSafeProtection`, obstacle-enable flags | Failsafe and obstacle configuration | Yes | 213 | No | — | Configuration and change timeline | Indicates configuration, not sensed obstacle warnings/distances | Summary plus change events |
| `Custom.hSpeed`, `distance`, `updateTimestamp` | App-derived speed/distance and record time | Yes | 20,699 | Timestamp indirectly | distance/speed summaries use Details/OSD | Timeline alignment and cross-checks | App-derived; compare with OSD rather than treating as authority | Generated on demand |
| `Recover.*` | Repeated identity/app recovery metadata | Yes | 5 | Serial fallback | source metadata | Recovery/corruption diagnostics | Sensitive identity values; repeated and possibly truncated | Ignore except fallback |
| `Firmware.*` | Component firmware versions | Yes | 6 | No | — | Parser/debug compatibility evidence | Potential fingerprinting; not flight performance | Summary field on source, if needed |
| `Deform.*` | Transforming-airframe state | No | 0 | No | — | Relevant only to supported transforming aircraft | Aircraft-specific | Ignore unless present |
| `JPEG` | Embedded JPEG preview/thumbnail bytes | No | 0 images / 0 bytes | No | — | Extract previews only with explicit product need | May contain sensitive imagery; never include in diagnostics | Generated on demand, access-controlled |
| `KeyStorage`, `KeyStorageRecover` | Encryption keychain material | Yes | 9 / 0 | Required for decrypt | Never stored as domain data | Parser-only | Security-sensitive opaque bytes | Ignore |
| `Unknown`, `Invalid` | Unsupported or recovery records | Yes | 20,476 / 1 | No | — | Track counts for parser coverage | Unknown records may contain valuable Mavic 4 fields not modeled by 0.5.7; interpretation would be guesswork | Count only; ignore payload |

## Normalized frame inventory

| Source record and field | Meaning | Present in sample | Records/events | Already used | Stored model field | Recommended use | Reliability / interpretation concerns | Storage recommendation |
|---|---|---:|---:|---|---|---|---|---|
| `Frame.custom.dateTime` | Normalized frame timestamp | Yes | 31,905 | Indirectly | `takeoff_datetime`, `air_time` | Timestamp event records | Resolution follows frame generation, not every raw record | Event timestamp / generated |
| `Frame.osd.*` (all 49 normalized position, speed, attitude, GPS, motor, mode and fault fields) | Version-normalized aircraft state | Yes | 31,905 | Partially | flight/performance summaries | Primary cross-version telemetry surface | Defaults can masquerade as observations; raw record presence should qualify values | Generated plus summaries/events |
| `Frame.battery.*` (13 fields) | Normalized charge, voltage/current/capacity, cells and temperature | Yes | 31,905 | Partially | battery summary fields | Energy/health summaries | `isCellVoltageEstimated` was true for some frames; estimated and measured cells must not mix silently | Generated plus summaries |
| `Frame.gimbal.*` (8 fields) | Normalized orientation/mode/status | Yes | 31,905 | No | — | Snapshot at media and safety events | State carried forward between raw records | Generated/event snapshot |
| `Frame.camera.*` (4 fields) | Photo/video and SD state | Yes | 31,905 | Raw records used for counts | media counts | Timeline visualization | Photo is reset per frame; video is carried state | Generated/events |
| `Frame.rc.*` (6 fields) | Link quality and stick positions | Yes | 31,905 | Link only partly | signal summary | Input/link review | Some fields originate OFDM or RCDisplay rather than physical RC records | Generated/events |
| `Frame.home.*` (18 fields) | Home location/configuration/limits | Yes | 31,905 | Altitude fallback | altitude summary | Home/RTH event context | Values are carried forward | Events/summaries |
| `Frame.app.tip`, `warn` | Message attached to frame | Tip yes; warn no | 31,905; 6 nonempty tips | Raw messages used | DJI text fields | Timestamp messages | Text is reset/attached during frame creation; deduplicate carefully | Event records |
| `Frame.recover.*` (7 identity/app fields) | Carried recovery metadata | Yes | 31,905 | Fallback only | source metadata | Parser diagnostics | Sensitive and repeated | Ignore after source summary |

## Details / summary inventory

| Source record and field | Meaning | Present in sample | Records/events | Already used | Stored model field | Recommended use | Reliability / interpretation concerns | Storage recommendation |
|---|---|---:|---:|---|---|---|---|---|
| Address fields (`subStreet`, `street`, `city`, `area`) | App/header location labels | Partial | 1 | No; geocoding used instead | takeoff address fields | Provenance fallback only | User/sensitive and often blank/truncated | Ignore or source metadata |
| Upload/favorite/checksum/line-count flags | DJI app bookkeeping | Yes | 1 | No | — | Parser diagnostics only | Not operational flight data | Ignore |
| `startTime`, `latitude`, `longitude`, `takeOffAltitude` | Summary start/home data | Time/altitude yes; coordinates zero | 1 | Yes with raw fallback | takeoff/time/ASL | Continue validated fallback | Header coordinates can be zero | Summary fields |
| `totalDistance`, `totalTime`, max height/speeds | Header aggregates | Yes | 1 | Yes, cross-checked with frames | performance fields | Continue sanity-checked summary | Motor-time vs airborne-time differs; units/version quirks | Summary fields |
| `captureNum`, `videoTime` | Header media aggregate | Both zero | 1 | No longer authoritative | media counts | Diagnostic cross-check only | Demonstrably false for video in this sample | Ignore for counts |
| Moment-picture buffer lengths and coordinates (4 slots) | Embedded preview metadata/photo coordinates | Nonzero arrays | 1 | No | — | Investigate alongside actual JPEG records | Fixed four slots; may be stale/sentinel; sample has no JPEG records | Generated on demand after validation |
| Product/name/component serials | Aircraft and component metadata | Yes | 1 | Yes | source and FlightLog identity | Continue redacted/equipment matching | Mavic 4 is `Unknown(137)` in 0.5.7; fixed-width serials may truncate | Summary/source metadata |
| App platform/version | Creating DJI app metadata | Yes | 1 | No | — | Parser compatibility diagnostics | Fingerprinting value; not flight behavior | Source summary or ignore |

## Reliability conclusions for requested capabilities

- **Warnings/errors:** reliable when `AppTip/AppWarn/AppSeriousWarn` records exist; also inspect structured OSD flags. This sample had no raw message variants, but six normalized tips were carried into frames, suggesting unsupported/unknown records or frame conversion behavior deserves further investigation.
- **Flight-mode changes:** reliable as edge-detected `OSD.flightMode` transitions. Current FlightPlan stores only the unordered distinct mode set.
- **RTH initiation/reason:** initiation is supportable by correlating `appCommand`, `flightAction`, `goHomeStatus`, Home state and warnings. A single field is not a reliable reason.
- **Signal loss/reconnection:** `OSD.rcOutcontrol` supports sessions and durations; OFDM adds link-quality context. Current code stores only losses longer than one second.
- **GPS:** satellite count is strong; `gpsLevel` is a DJI ordinal; use validity and `nonGpsCause` together.
- **Home-point changes:** available from repeated Home records; require coordinate validity and tolerance-based change detection.
- **Battery:** voltage/current/temp/capacity/cells are richly present. Serial is reliable only when exactly one distinct component serial is decoded. The sample cycle value of 512 is implausible and should not be trusted without Mavic 4-specific validation.
- **Speeds:** horizontal magnitude is reliable. Separate ascent/descent extrema are possible from signed Z velocity; current code stores only absolute maximum vertical speed.
- **Wind:** no direct wind estimate record exists in 0.5.7. Text warnings may mention wind. Do not fabricate wind from groundspeed without airspeed/heading assumptions.
- **Photo coordinates:** possible by joining a photo edge to the nearest valid OSD/frame coordinate. Details has only four moment-picture coordinate slots and is not sufficient for arbitrary capture counts.
- **Video timing:** start/stop sessions are reliable from camera-state edges. Relative timestamps and duration can be aligned to normalized frame/custom timestamps and checked against `recordTime`; exact raw Camera records have no timestamp member.
- **Camera mode/gimbal:** available and useful, especially as snapshots at media events.
- **Obstacle sensors:** configuration and generic vision/wave flags exist, but parser 0.5.7 exposes no directional obstacle distances or explicit obstacle-warning record. Text messages may supply warnings.
- **Stick inputs:** `RCDisplayField` is present and useful after scale/center validation; physical `RC` and `VirtualStick` variants were absent.
- **Lifecycle events:** motor start/stop and takeoff/landing are derivable from OSD transitions, subject to truncated-log boundaries.
- **Images:** parser supports embedded JPEG records and Details preview metadata; this sample contained no JPEG record, so preview extraction is unavailable here.

## Five most valuable additions

1. An ordered, timestamped flight-event timeline for motor/takeoff/landing, flight-mode, RTH, GPS degradation, signal loss/reconnection, and structured warnings.
2. Media event records containing photo/video start/stop, duration, aircraft coordinate and gimbal orientation, while retaining current summary counts.
3. Battery energy/health summaries: peak current, minimum loaded voltage, measured cell imbalance, temperature curve, consumed capacity, with measured-vs-estimated provenance.
4. Link-quality summaries and events using OFDM plus `rcOutcontrol`: minimum quality, outage duration, degradation/reconnection timeline.
5. Separate maximum ascent and descent speeds plus a generated-on-demand telemetry trace for incident/operations review.

These are recommendations only. No product fields or event models were added by this audit.

## Complete parser field catalog checked

This catalog is included to make the grouped table auditable against every public field in 0.5.7.

- `OSD`: longitude, latitude, altitude, speed_x/y/z, pitch, roll, yaw, flight_mode, rc_outcontrol, app_command, can_ioc_work, ground_or_sky, is_motor_up, is_swave_work, go_home_status, is_vision_used, voltage_warning, is_imu_preheated, mode_channel, is_gps_valid, is_compass_error, wave_error, gps_level, battery_type, is_out_of_limit, is_go_home_height_modified, is_propeller_catapult, is_motor_blocked, is_not_enough_force, is_barometer_dead_in_air, is_vibrating, is_acceletor_over_range, gps_num, flight_action, motor_start_failed_cause, non_gps_cause, waypoint_limit_mode, battery, s_wave_height, fly_time, motor_revolution, version_c, drone_type, imu_init_fail_reason.
- `Home`: longitude, latitude, altitude, is_home_record, go_home_mode, aircraft_head_direction, is_dynamic_home_point_enabled, is_near_distance_limit, is_near_height_limit, is_multiple_mode_open, has_go_home, compass_state, is_compass_adjust, is_beginner_mode, is_ioc_open, ioc_mode, go_home_height, ioc_course_lock_angle, flight_record_sd_state, record_sd_capacity_percent, record_sd_left_time, current_flight_record_index, max_allowed_height.
- `Gimbal`: pitch, roll, yaw, mode, reset, roll_adjust, yaw_angle, pitch/roll/yaw limit flags, auto-calibration state/result, install_direction, stuck, version, single/double/triple click.
- `RC`: aileron, elevator, throttle, rudder, gimbal, wheel state/offset/polarity/change, transform state, return/playback/shutter/record buttons, four custom buttons, flight-mode switch, bandwidth, gimbal-control enable. `RCDisplayField`: aileron, elevator, throttle, rudder, gimbal.
- `Custom`: h_speed, distance, update_timestamp. `Deform`: protected, status, mode.
- `CenterBattery`: relative_capacity, voltage, current/full capacity, life, discharge count, error type, current, six cell voltages, numeric serial/product date, temperature, connect state, learn counts, charging/reverse state.
- `SmartBattery`: useful/go-home/land time, go-home/land battery, safe radius, volume consumption, status, go-home status/countdown, voltage, percent, warning thresholds/actions, reserve.
- `SmartBatteryGroup::Static`: index, designed capacity, loop times, full voltage, version, life, type; `Dynamic`: index, voltage, current, full/remaining capacity, temperature, cell count, percent, state; `SingleVoltage`: index, cell count, cell voltages.
- `Camera`: connection/USB/timer state, single-photo and recording states, SD presence/state/capacities, upgrade/heat/capture-disable/DDR/continuous-capture/HDMI/encryption/file-sync/RC-button/focus/panorama/tracking states, work mode, remaining photos/video time, record time, camera type.
- `AppTip`, `AppWarn`, `AppSeriousWarn`: message. `AppGPS`: longitude, latitude. `RCGPS`: date/time, latitude/longitude, X/Y speeds, satellite count, accuracy, validity.
- `Recover`: product, app platform/version, aircraft/camera/RC/battery identities, aircraft name, timestamp. `Firmware`: sender/subsender/version. `ComponentSerial`: component type/serial.
- `MCParams`: failsafe protection, MVO, obstacle avoidance, user avoidance. `OFDM`: signal percent/direction.
- `VirtualStick`: vertical, roll/pitch and yaw control modes, coordinate system, roll, pitch, yaw, throttle.
- `KeyStorage`: feature point and opaque data; `KeyStorageRecover`, `JPEG`, `Unknown`, and `Invalid` expose opaque byte vectors only.
- `Frame.osd`: fly time, position/heights, X/Y/Z speeds and maxima, attitude, flight mode/command/action, GPS validity/cause/count/level, drone/battery types, wave/vision, go-home, ground/motor and all normalized fault flags.
- `Frame.battery`: charge, voltage/current, current/full capacity, cell count/voltages/deviation/max deviation, estimated-cell flag, temperature/min/max. `Frame.gimbal`: mode/orientation/limits/stuck. `Frame.camera`: photo/video/SD state. `Frame.rc`: uplink/downlink and four sticks. `Frame.home`: position/configuration/limits/compass/IOC fields. `Frame.custom`: timestamp. `Frame.recover`: app and component identities. `Frame.app`: tip/warn.
- `Details`: sub-street/street/city/area, favorite/new/upload flags, line count/checksum, start time/location, total distance/time, maxima, capture/video summaries, four full/shrunk preview buffer lengths and coordinates, takeoff altitude, product, aircraft name, aircraft/camera/RC/battery identities, app platform/version.
