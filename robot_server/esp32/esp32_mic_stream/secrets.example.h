// Template: copy this file to secrets.h and fill in your Wi-Fi.
// secrets.h is in .gitignore so the password never gets committed.
//
// Use a network where the ESP32 and the laptop can reach each other,
// e.g. a phone hotspot that both join. Campus Wi-Fi
// (SunwayEdu-MainCampus) blocks devices from talking to each other.
// The ESP32 only supports 2.4 GHz Wi-Fi - on a phone hotspot turn on
// "Maximise compatibility" (iPhone) or pick the 2.4 GHz band (Android).
// For an open network with no password, leave WIFI_PASS as "".
#pragma once

#define WIFI_SSID "YOUR_WIFI_NAME"
#define WIFI_PASS "YOUR_WIFI_PASSWORD"
