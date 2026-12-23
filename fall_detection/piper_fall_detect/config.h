// =====================================================================
//  PIPER fall node — settings you change for your setup
// =====================================================================
#pragma once
#include "fall_algo.h"

// ---- Identity ---------------------------------------------------------
// (Each #ifndef lets these be overridden from build flags, so the file can be
//  shared in git without anyone's Wi-Fi password in it.)
#ifndef NODE_ID
#define NODE_ID        "fall01"          // MQTT topics use this: piper/sensor/fall01 ...
#endif

// ---- Wi-Fi --------------------------------------------------------------
// Put the same 2.4 GHz hotspot the PC and the other ESP32s use.
// Leave WIFI_SSID empty to run stand-alone: the board makes its own network.
#ifndef WIFI_SSID
#define WIFI_SSID      "BigDong"
#endif
#ifndef WIFI_PASS
#define WIFI_PASS      "645619123"
#endif

// Stand-alone network (used when WIFI_SSID is empty or cannot connect).
// CHANGE THE PASSWORD before the demo (8+ characters).
#define AP_SSID        "Fall_Detection-" NODE_ID
#ifndef AP_PASS
#define AP_PASS        "12345678"
#endif

// ---- MQTT (needs WIFI_SSID) -------------------------------------------------
#ifndef MQTT_ENABLED
#define MQTT_ENABLED   1                  // link to the PIPER brain (voice + smart home)
#endif
// The board looks for the brain by name (piper-home.local, announced by
// server.py), so a new laptop IP needs no re-flash. MQTT_HOST is only the
// fallback if the name is not found. A missing laptop never slows the sensor:
// the search runs in its own task, and Telegram does not need the laptop.
#ifndef BRAIN_HOSTNAME
#define BRAIN_HOSTNAME "piper-home"
#endif
#ifndef MQTT_HOST
#define MQTT_HOST      "172.20.10.5"       // fallback: the laptop on the BigDong hotspot
#endif
#ifndef MQTT_PORT
#define MQTT_PORT      1883
#endif
#ifndef MQTT_USER
#define MQTT_USER      ""                 // set once the broker password is turned on
#endif
#ifndef MQTT_PASS
#define MQTT_PASS      ""
#endif

// ---- Sensor wiring ------------------------------------------------------------
#define RXD2           16                 // ESP32 RX2 <- GY-MCU90640 TX
#define TXD2           17                 // ESP32 TX2 -> GY-MCU90640 RX
#define ALERT_LED_PIN  2                  // onboard LED
#define STRICT_CHECKSUM 0                 // 1 = drop frames with a bad checksum

// ---- Serial logging -------------------------------------------------------------
#define SERIAL_FEATURES 0                 // 1 = print one CSV line of features per frame

// ---- How the sensor is mounted ---------------------------------------------------
//   fall::MOUNT_WALL    — on a wall/shelf looking across the room (default)
//   fall::MOUNT_CEILING — on the ceiling looking straight down
#define SENSOR_MOUNT   fall::MOUNT_WALL

// ---- Room map: 24 rows x 32 columns, as the sensor sees the room ----------------
//   '.'  normal (wall, furniture, air)
//   'F'  floor     — someone lying here counts as "on the floor"
//   'B'  bed/sofa  — lying here is resting, never a fall
//   'X'  ignore    — radiator, TV, sunny window, kettle ...
// Row 0 is the TOP of the image. Use the dashboard's "Zones" overlay and the
// row/column read-out under the image to place them. See docs/SETUP.md.
// Default: floor = only the bottom 6 rows (18-23) of the image.
// If a person lying far away shows "On floor" under 60%, paint more floor
// on the dashboard (Edit zones -> Floor) and press Save.
static const char* const ROOM_MASK[24] = {
  //0         1         2         3
  //01234567890123456789012345678901
  "................................",  // 0  (top of image)
  "................................",  // 1
  "................................",  // 2
  "................................",  // 3
  "................................",  // 4
  "................................",  // 5
  "................................",  // 6
  "................................",  // 7
  "................................",  // 8
  "................................",  // 9
  "................................",  // 10
  "................................",  // 11
  "................................",  // 12
  "................................",  // 13
  "................................",  // 14
  "................................",  // 15
  "................................",  // 16
  "................................",  // 17
  "................................",  // 18
  "................................",  // 19
  "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF",  // 20
  "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF",  // 21
  "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF",  // 22
  "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF",  // 23 (bottom of image)
};

// ---- Tuning ------------------------------------------------------------------
// Change values here after testing them on recordings with tools/evaluate.py.
// The full list with explanations is in fall_algo.h (struct Config).
inline void applyTuning(fall::Config& c) {
  c.mount = SENSOR_MOUNT;
  // examples:
  c.fgDelta        = 0.8f;    // 
  // c.stillConfirmMs = 6000;
  // c.longLieMs      = 30000;
  c.descentWindowMs = 1500;   // was 1000: allow a slower fall
  c.descentMinRows  = 2.0f;   // was 3: top of body only needs to drop 2 rows
  c.descentMinFrac  = 0.30f;  // was 0.40: drop of 30% of body height is enough
  c.descentShrink   = 0.85f;  // was 0.75: body only needs to shrink to 85%

  // Sitting on the floor vs lying on the floor.
  // Easiest: use the dashboard card "Teach: sitting vs lying" — it measures you
  // and saves the result on the sensor (that overrides these two lines).
  // 1.00 / 0.00 = off.
  c.lyingHeightFrac = 1.00f;  // lying = body height <= this x standing height
  c.lyingRatioMax   = 0.00f;  // backup when standing height is unknown: lying = H/W <= this
  (void)c;
}

// The bot token and chat IDs are in secrets.h, which Git ignores: this repo is
// public, and anyone with the token could read and send the alerts.
// New computer? Copy secrets.example.h to secrets.h and fill it in.
#include "secrets.h"
#define ROOM_NAME            "Bedroom"
