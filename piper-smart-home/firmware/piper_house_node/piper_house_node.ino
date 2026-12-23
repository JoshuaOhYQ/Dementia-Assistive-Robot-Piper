/*
 * PIPER — Dementia Assistive Robot
 * Smart Home Node (house01)
 *
 * Runs on the "smart house" ESP32. Subscribes to piper/cmd/# and drives the
 * appliance outputs. Publishes retained state on piper/state/# so the robot's
 * Python backend always knows the true state of the house.
 *
 * Implements MQTT contract v1.0 (see docs/MQTT_CONTRACT.md).
 *
 * Libraries (Arduino IDE -> Library Manager):
 *   PubSubClient  by Nick O'Leary   >= 2.8
 *   ArduinoJson   by Benoit Blanchon >= 7.0
 *
 * Board: "ESP32 Dev Module"
 *
 * ---------------------------------------------------------------------------
 * WIRING (all outputs active-HIGH; an LED + 220R to GND is enough to demo)
 *   GPIO 26 -> living room light   (LED / relay IN1)
 *   GPIO 27 -> bedroom light       (LED / relay IN2)
 *   GPIO 18 -> kitchen light       (LED)
 *   GPIO 25 -> fan                 (SG90 360-degree continuous servo: spins the fan blades)
 *   GPIO 33 -> stove indicator     (RED LED / relay IN3)
 *   GPIO 14 <- kitchen presence    (FC-51 IR obstacle sensor OUT; VCC -> 3V3, GND)
 *              FC-51 OUT goes LOW when it sees something. Turn the blue
 *              potentiometer on the sensor to set how far it sees (its LED
 *              lights when it detects). Serial Monitor prints [IR  ] lines.
 *   GPIO 32 <- stove knob           (push button to GND, internal pull-up)
 *              The ONLY way to switch the stove ON. Publishes source "manual",
 *              so the backend writes it in the diary.
 *   GPIO  2 -> onboard LED, used as the "MQTT connected" heartbeat
 * ---------------------------------------------------------------------------
 */

#include <WiFi.h>
#include <ESPmDNS.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>

// ===========================================================================
// 1. CONFIGURATION  — the only block you need to edit
// ===========================================================================

// --- Choose ONE build target -----------------------------------------------
// 0 = real hardware on your home Wi-Fi, talking to Mosquitto on your PC
// 1 = Wokwi simulator, talking to a public test broker
#define BUILD_FOR_WOKWI 0

#if BUILD_FOR_WOKWI
  const char *WIFI_SSID     = "Wokwi-GUEST";
  const char *WIFI_PASS     = "";
  const char *MQTT_HOST     = "broker.emqx.io";   // public, unencrypted, demo only
  const uint16_t MQTT_PORT  = 1883;
#else
  const char *WIFI_SSID     = "BigDong";
  const char *WIFI_PASS     = "645619123";
  const char *MQTT_HOST     = "172.20.10.5";      // fallback: the IP from preflight
  const uint16_t MQTT_PORT  = 1883;
#endif

// The broker is looked up by name first (piper-home.local, announced by
// server.py), so a new laptop IP needs no re-flash. MQTT_HOST above is only
// used if the name is not found.
const char *BRAIN_HOSTNAME = "piper-home";

// If you run more than one copy of this node (real + Wokwi) at the same time on
// a PUBLIC broker, give each a different NODE_ID and TOPIC_ROOT so you do not
// collide with other students on the internet.
const char *NODE_ID    = "house01";
const char *TOPIC_ROOT = "piper";      // e.g. "piper-g2-24013567" on a public broker

// Broker credentials — leave empty for an open local Mosquitto
const char *MQTT_USER = "";
const char *MQTT_PASS = "";

// ===========================================================================
// 2. DEVICE TABLE
// ===========================================================================

enum DevType { SWITCH_DEV, DIMMABLE_DEV };

struct Device {
  const char *id;
  uint8_t     pin;
  DevType     type;
  bool        allowOn;      // false => the AI may only ever turn this OFF
  bool        state;        // current on/off
  uint8_t     value;        // 0-100, dimmables only
  char        reqId[12];
  char        source[10];
};

Device devices[] = {
  { "living_light",  26, SWITCH_DEV,   true,  false, 0, "boot", "boot" },
  { "bedroom_light", 27, SWITCH_DEV,   true,  false, 0, "boot", "boot" },
  { "kitchen_light", 18, SWITCH_DEV,   true,  false, 0, "boot", "boot" },
  { "fan",           25, DIMMABLE_DEV, true,  false, 0, "boot", "boot" },
  { "stove",         33, SWITCH_DEV,   false, false, 0, "boot", "boot" },  // safety: off-only
};
const uint8_t DEVICE_COUNT = sizeof(devices) / sizeof(devices[0]);

const uint8_t PIN_OCCUPANCY = 14;

// --- Kitchen presence (FC-51) ---------------------------------------------
const bool     PRESENCE_ACTIVE_LOW = true;    // FC-51: LOW = something in front of it
const uint32_t PRESENCE_HOLD_MS    = 15000;   // "occupied" lasts 15 s after the last sighting
// Topic name kept as before so the backend rules need no change.
const char    *OCCUPANCY_SENSOR_ID = "living_occupancy";

// --- Stove safety ON THE BOARD (works with no Wi-Fi and no laptop) ---------
// "Unattended" = stove on AND nobody seen by the IR sensor (after the hold).
// The backend warns and switches off first (it can speak, log the diary and
// send Telegram). This board-level cut-off is the backstop if the laptop or
// Wi-Fi is down, so set it a little LATER than the backend's cut-off.
//   Demo / test : backend 60 s  -> board 75 s
//   Real use    : backend 1200 s (20 min) -> board 1260 s
const uint32_t STOVE_LOCAL_CUTOFF_S = 75;
const uint32_t STOVE_TIMER_PUB_MS   = 5000;   // how often the timers are sent
const uint8_t PIN_STOVE_KNOB = 32;     // push button -> GND
const uint32_t KNOB_DEBOUNCE_MS = 50;
const uint8_t PIN_HEARTBEAT = 2;

// Fan = SG90 360-degree (continuous rotation) servo spinning the fan blades.
// For this servo the pulse width sets SPEED, not angle:
//   1500 us = stop, further from 1500 = faster (above = one way, below = the other).
// ON = spin, the % value sets the speed, OFF = stop sending pulses (no creep).
// Speed changes ramp gently so the start-up current does not reset the ESP32.
// Driven with the ESP32's own LEDC PWM at 50 Hz, so no extra library is needed.
const uint8_t  FAN_CHANNEL     = 0;
const uint32_t SERVO_FREQ_HZ   = 50;      // standard servo frame: 20 ms
const uint8_t  SERVO_RES_BITS  = 14;      // 0-16383 over 20 ms
const int      FAN_STOP_US     = 1500;    // no movement (adjust if yours creeps here)
const int      FAN_SLOW_DELTA  = 80;      // 1 %   -> 1500 + 80  = 1580 us (slowest that still turns)
const int      FAN_FAST_DELTA  = 500;     // 100 % -> 1500 + 500 = 2000 us (full speed)
const int      FAN_DIRECTION   = 1;       // change to -1 to spin the other way
const int      FAN_RAMP_US     = 10;      // pulse change per step while speeding up/down
const uint16_t FAN_RAMP_MS     = 20;      // one ramp step every 20 ms

// ===========================================================================
// 3. GLOBALS
// ===========================================================================

WiFiClient   wifiClient;
PubSubClient mqtt(wifiClient);

char topicCmdWildcard[64];
char topicAvailability[64];

bool     lastOccupancy      = false;
bool     occupied           = false;  // held presence (see PRESENCE_HOLD_MS)
bool     irSeenLast         = false;  // raw sensor, for the [IR  ] debug print
uint32_t lastSeenAt         = 0;      // millis() of the last IR sighting, 0 = never
uint32_t lastOccupancyPub   = 0;
uint32_t stoveOnSince       = 0;      // millis() when the stove went on, 0 = off
uint32_t lastStoveTimerPub  = 0;
bool     knobStable         = HIGH;   // HIGH = not pressed (pull-up)
bool     knobLastRead       = HIGH;
uint32_t knobChangedAt      = 0;
uint32_t mqttRetryAt        = 0;
uint16_t mqttBackoffMs      = 1000;   // grows to 30 s
int      fanPulseUs         = FAN_STOP_US;   // pulse currently being sent
uint32_t fanLastStep        = 0;
bool     fanSignalOn        = false;         // false = no pulses at all (fully stopped)

// ===========================================================================
// 4. HELPERS
// ===========================================================================

Device *findDevice(const char *id) {
  for (uint8_t i = 0; i < DEVICE_COUNT; i++) {
    if (strcmp(devices[i].id, id) == 0) return &devices[i];
  }
  return nullptr;
}

/* The LEDC (PWM) API changed between ESP32 Arduino core 2.x and 3.x.
   These wrappers let the same sketch compile on either. */
inline void servoPwmInit(uint8_t pin) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(pin, SERVO_FREQ_HZ, SERVO_RES_BITS);
#else
  ledcSetup(FAN_CHANNEL, SERVO_FREQ_HZ, SERVO_RES_BITS);
  ledcAttachPin(pin, FAN_CHANNEL);
#endif
}

inline void servoPwmWrite(uint8_t pin, uint32_t duty) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(pin, duty);
#else
  (void)pin;
  ledcWrite(FAN_CHANNEL, duty);
#endif
}

// Pulse width in microseconds -> LEDC duty (0 = no pulse at all).
inline void servoWriteUs(uint8_t pin, uint32_t us) {
  servoPwmWrite(pin, us * ((1UL << SERVO_RES_BITS) - 1) / 20000UL);
}

// Target pulse for the fan's current state: stop, or a speed from 1-100 %.
int fanTargetUs(const Device *f) {
  if (!f->state || f->value == 0) return FAN_STOP_US;
  int delta = map(constrain(f->value, 1, 100), 1, 100, FAN_SLOW_DELTA, FAN_FAST_DELTA);
  return FAN_STOP_US + FAN_DIRECTION * delta;
}

void applyOutput(Device *d) {
  if (d->type == DIMMABLE_DEV) {
    // The fan is ramped towards its new speed in updateFan(); nothing to do here.
    (void)d;
  } else {
    digitalWrite(d->pin, d->state ? HIGH : LOW);
  }
}

// Called every loop: ramps the fan pulse towards the target speed, and cuts the
// signal completely once it has slowed to a stop, so the servo cannot creep.
void updateFan(uint32_t now) {
  Device *f = findDevice("fan");
  if (!f) return;
  if (now - fanLastStep < FAN_RAMP_MS) return;
  fanLastStep = now;

  int target = fanTargetUs(f);
  if (target == FAN_STOP_US && fanPulseUs == FAN_STOP_US) {
    if (fanSignalOn) { servoWriteUs(f->pin, 0); fanSignalOn = false; }   // stopped: no pulses
    return;
  }

  if (fanPulseUs < target)      fanPulseUs = min(fanPulseUs + FAN_RAMP_US, target);
  else if (fanPulseUs > target) fanPulseUs = max(fanPulseUs - FAN_RAMP_US, target);
  servoWriteUs(f->pin, fanPulseUs);
  fanSignalOn = true;
}

/* Publish retained state for one device. This is the ONLY place state leaves
   the node, so the backend can never be told something the hardware is not
   actually doing. */
void publishState(Device *d) {
  char topic[80];
  snprintf(topic, sizeof(topic), "%s/state/%s", TOPIC_ROOT, d->id);

  JsonDocument doc;
  doc["state"]  = d->state ? "on" : "off";
  doc["value"]  = d->type == DIMMABLE_DEV ? d->value : (d->state ? 100 : 0);
  doc["req_id"] = d->reqId;
  doc["source"] = d->source;
  doc["ts"]     = millis() / 1000;     // uptime seconds; PC timestamps the diary

  char payload[192];
  size_t n = serializeJson(doc, payload, sizeof(payload));
  mqtt.publish(topic, (const uint8_t *)payload, n, true);   // retain = true

  Serial.printf("[STATE] %s -> %s\n", topic, payload);
}

void publishSensor(const char *sensorId, JsonDocument &doc) {
  char topic[80];
  snprintf(topic, sizeof(topic), "%s/sensor/%s", TOPIC_ROOT, sensorId);
  char payload[128];
  size_t n = serializeJson(doc, payload, sizeof(payload));
  mqtt.publish(topic, (const uint8_t *)payload, n, true);
}

void publishAllStates() {
  for (uint8_t i = 0; i < DEVICE_COUNT; i++) publishState(&devices[i]);
}

// ===========================================================================
// 4b. STOVE KNOB — the human-only way to switch the stove on
// ===========================================================================

/* Each press toggles the stove. This is a physical action by the person, so
   the remote "off-only" interlock does not apply here. It runs even when the
   Wi-Fi or broker is down: the stove must always respond to its own knob. The
   new state is published when connected, and re-published on reconnect. */
void handleStoveKnob(uint32_t now) {
  bool reading = digitalRead(PIN_STOVE_KNOB);
  if (reading != knobLastRead) {
    knobLastRead = reading;
    knobChangedAt = now;
  }
  if (now - knobChangedAt < KNOB_DEBOUNCE_MS || reading == knobStable) return;

  knobStable = reading;
  if (knobStable != LOW) return;          // act on the press, not the release

  Device *d = findDevice("stove");
  if (!d) return;
  d->state = !d->state;
  strncpy(d->reqId,  "manual", sizeof(d->reqId) - 1);
  strncpy(d->source, "manual", sizeof(d->source) - 1);
  d->reqId[sizeof(d->reqId) - 1] = '\0';
  d->source[sizeof(d->source) - 1] = '\0';
  applyOutput(d);
  stoveOnSince = d->state ? now : 0;
  Serial.printf("[KNOB] stove turned %s by hand\n", d->state ? "ON" : "OFF");
  if (mqtt.connected()) publishState(d);
}

// ===========================================================================
// 4c. KITCHEN PRESENCE + STOVE SAFETY (run every loop, network or not)
// ===========================================================================

void updatePresence(uint32_t now) {
  bool raw  = digitalRead(PIN_OCCUPANCY);
  bool seen = PRESENCE_ACTIVE_LOW ? (raw == LOW) : (raw == HIGH);
  if (seen != irSeenLast) {
    irSeenLast = seen;
    Serial.printf("[IR  ] %s\n", seen ? "someone/something seen" : "clear");
  }
  if (seen) lastSeenAt = now;
  occupied = seen || (lastSeenAt != 0 && now - lastSeenAt < PRESENCE_HOLD_MS);
}

// Seconds the stove has been on with nobody in the kitchen (0 if off or attended).
uint32_t stoveUnattendedS(uint32_t now) {
  if (!stoveOnSince || occupied) return 0;
  uint32_t start = stoveOnSince;
  if (lastSeenAt != 0 && lastSeenAt + PRESENCE_HOLD_MS > start) start = lastSeenAt + PRESENCE_HOLD_MS;
  return now > start ? (now - start) / 1000 : 0;
}

void stoveSafety(uint32_t now) {
  Device *d = findDevice("stove");
  if (!d || !d->state) return;
  uint32_t alone = stoveUnattendedS(now);
  if (alone < STOVE_LOCAL_CUTOFF_S) return;
  d->state = false;
  strncpy(d->reqId,  "auto", sizeof(d->reqId) - 1);
  strncpy(d->source, "auto", sizeof(d->source) - 1);
  applyOutput(d);
  stoveOnSince = 0;
  Serial.printf("[SAFE] stove switched OFF by the board: unattended %lu s\n",
                (unsigned long)alone);
  if (mqtt.connected()) publishState(d);   // else re-published on reconnect
}

// ===========================================================================
// 5. COMMAND HANDLING
// ===========================================================================

void onMessage(char *topic, byte *payload, unsigned int len) {
  // topic looks like  piper/cmd/living_light
  const char *lastSlash = strrchr(topic, '/');
  if (!lastSlash) return;
  const char *deviceId = lastSlash + 1;

  Device *d = findDevice(deviceId);
  if (!d) {
    Serial.printf("[CMD ] unknown device '%s' — ignored\n", deviceId);
    return;
  }

  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, payload, len);
  if (err) {
    Serial.printf("[CMD ] bad JSON for %s: %s\n", deviceId, err.c_str());
    return;
  }

  const char *action = doc["action"] | "";
  const char *reqId  = doc["req_id"] | "none";
  const char *source = doc["source"] | "unknown";

  bool newState = d->state;
  uint8_t newValue = d->value;

  if (strcmp(action, "on") == 0) {
    newState = true;
    if (d->type == DIMMABLE_DEV && newValue == 0) newValue = 100;
  } else if (strcmp(action, "off") == 0) {
    newState = false;
  } else if (strcmp(action, "toggle") == 0) {
    newState = !d->state;
    if (newState && d->type == DIMMABLE_DEV && newValue == 0) newValue = 100;
  } else if (strcmp(action, "set") == 0 && d->type == DIMMABLE_DEV) {
    int v = doc["value"] | 0;
    newValue = constrain(v, 0, 100);
    newState = newValue > 0;
  } else {
    Serial.printf("[CMD ] action '%s' not valid for %s\n", action, deviceId);
    return;
  }

  // NO VOICE CONTROL OF THE STOVE — enforced on the device too. A remote stove
  // command is accepted only from the automatic safety rule ("rule") or the
  // carer's dashboard ("manual"); a voice command never reaches the relay.
  if (strcmp(d->id, "stove") == 0 &&
      strcmp(source, "rule") != 0 && strcmp(source, "manual") != 0) {
    Serial.printf("[CMD ] REFUSED: stove command from source '%s'\n", source);
    publishState(d);
    return;
  }

  // SAFETY INTERLOCK — enforced on the device, not only in the backend.
  // Two independent layers must both agree before a heating element energises.
  if (newState && !d->allowOn) {
    Serial.printf("[CMD ] REFUSED: '%s' may not be switched ON remotely\n", deviceId);
    publishState(d);           // re-assert the real state so the backend is not confused
    return;
  }

  d->state = newState;
  d->value = newValue;
  strncpy(d->reqId,  reqId,  sizeof(d->reqId) - 1);
  strncpy(d->source, source, sizeof(d->source) - 1);
  d->reqId[sizeof(d->reqId) - 1] = '\0';
  d->source[sizeof(d->source) - 1] = '\0';

  applyOutput(d);
  publishState(d);

  if (strcmp(d->id, "stove") == 0) {
    stoveOnSince = d->state ? millis() : 0;
  }
}

// ===========================================================================
// 6. CONNECTION MANAGEMENT
// ===========================================================================

void connectWiFi() {
  Serial.printf("[WIFI] connecting to %s ", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);            // no power saving: steadier link (it lagged and dropped on 23 Dec)
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 20000) {
    // keep the stove knob working while we wait for Wi-Fi
    for (int i = 0; i < 30; i++) {
      uint32_t t = millis();
      handleStoveKnob(t); updateFan(t); updatePresence(t); stoveSafety(t);
      delay(10);
    }
    Serial.print('.');
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf(" ok, IP %s\n", WiFi.localIP().toString().c_str());
    MDNS.end();
    MDNS.begin(NODE_ID);             // needed before names can be looked up
  } else {
    Serial.println(" FAILED — will retry");
  }
}

/* Non-blocking reconnect with exponential backoff. A blocking while(!connected)
   loop would freeze the appliances during a broker outage — unacceptable in a
   safety-adjacent system. */
bool connectMQTT() {
  if (millis() < mqttRetryAt) return false;

  char clientId[40];
  snprintf(clientId, sizeof(clientId), "piper-%s-%04X", NODE_ID, (uint16_t)(ESP.getEfuseMac() & 0xFFFF));

  IPAddress broker;                  // stays 0.0.0.0 if the name is not found
#if !BUILD_FOR_WOKWI
  broker = MDNS.queryHost(BRAIN_HOSTNAME, 1000);
#endif
  if ((uint32_t)broker != 0) mqtt.setServer(broker, MQTT_PORT);
  else                       mqtt.setServer(MQTT_HOST, MQTT_PORT);
  Serial.printf("[MQTT] connecting to %s:%u as %s ... ",
                (uint32_t)broker != 0 ? broker.toString().c_str() : MQTT_HOST, MQTT_PORT, clientId);

  bool ok = mqtt.connect(
      clientId,
      strlen(MQTT_USER) ? MQTT_USER : nullptr,
      strlen(MQTT_PASS) ? MQTT_PASS : nullptr,
      topicAvailability,   // will topic
      1,                   // will QoS
      true,                // will retain
      "offline");          // will payload

  if (ok) {
    Serial.println("connected");
    mqttBackoffMs = 1000;
    mqtt.publish(topicAvailability, "online", true);
    mqtt.subscribe(topicCmdWildcard, 1);
    Serial.printf("[MQTT] subscribed to %s\n", topicCmdWildcard);
    publishAllStates();          // re-assert truth after any outage
    digitalWrite(PIN_HEARTBEAT, HIGH);
  } else {
    Serial.printf("failed, rc=%d, retry in %u ms\n", mqtt.state(), mqttBackoffMs);
    mqttRetryAt = millis() + mqttBackoffMs;
    mqttBackoffMs = min<uint16_t>(mqttBackoffMs * 2, 30000);
    digitalWrite(PIN_HEARTBEAT, LOW);
  }
  return ok;
}

// ===========================================================================
// 7. SETUP / LOOP
// ===========================================================================

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\n=== PIPER smart home node ===");

  pinMode(PIN_HEARTBEAT, OUTPUT);
  pinMode(PIN_OCCUPANCY, INPUT);          // FC-51 has its own pull-up on OUT
  pinMode(PIN_STOVE_KNOB, INPUT_PULLUP);

  for (uint8_t i = 0; i < DEVICE_COUNT; i++) {
    if (devices[i].type == DIMMABLE_DEV) {
      servoPwmInit(devices[i].pin);           // fan servo: start with no pulses (stopped)
      servoWriteUs(devices[i].pin, 0);
    } else {
      pinMode(devices[i].pin, OUTPUT);
      digitalWrite(devices[i].pin, LOW);
    }
  }

  snprintf(topicCmdWildcard,  sizeof(topicCmdWildcard),  "%s/cmd/+", TOPIC_ROOT);
  snprintf(topicAvailability, sizeof(topicAvailability), "%s/availability/%s", TOPIC_ROOT, NODE_ID);

  connectWiFi();
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(512);
  mqtt.setSocketTimeout(3);       // never freeze the knob and the stove cut-off for long
  mqtt.setKeepAlive(15);          // broker declares us dead ~22 s after a drop
}

void loop() {
  handleStoveKnob(millis());     // first, so the knob works with no network
  updateFan(millis());           // keep the fan running even while reconnecting
  updatePresence(millis());      // kitchen IR sensor
  stoveSafety(millis());         // board-level stove cut-off, even with no network

  if (WiFi.status() != WL_CONNECTED) {
    digitalWrite(PIN_HEARTBEAT, LOW);
    connectWiFi();
    return;
  }
  if (!mqtt.connected()) {
    connectMQTT();
    return;
  }
  mqtt.loop();

  uint32_t now = millis();

  // --- presence (held 15 s): publish on change, and a keep-alive every 30 s --
  if (occupied != lastOccupancy || now - lastOccupancyPub > 30000) {
    lastOccupancy = occupied;
    lastOccupancyPub = now;
    JsonDocument doc;
    doc["value"] = occupied;
    doc["ts"] = now / 1000;
    publishSensor(OCCUPANCY_SENSOR_ID, doc);
    Serial.printf("[SENS] occupancy = %s\n", occupied ? "true" : "false");
  }

  // --- stove timers: the backend's unattended-stove rule feeds on these ----
  if (now - lastStoveTimerPub > STOVE_TIMER_PUB_MS) {
    lastStoveTimerPub = now;
    JsonDocument doc;
    doc["value"] = stoveOnSince ? (now - stoveOnSince) / 1000 : 0;
    doc["ts"] = now / 1000;
    publishSensor("stove_on_seconds", doc);
    JsonDocument alone;
    alone["value"] = stoveUnattendedS(now);
    alone["ts"] = now / 1000;
    publishSensor("stove_unattended_seconds", alone);
    if (stoveOnSince) {
      Serial.printf("[STOVE] on %lu s, unattended %lu s (board cut-off at %lu s)\n",
                    (unsigned long)((now - stoveOnSince) / 1000),
                    (unsigned long)stoveUnattendedS(now),
                    (unsigned long)STOVE_LOCAL_CUTOFF_S);
    }
  }
}
