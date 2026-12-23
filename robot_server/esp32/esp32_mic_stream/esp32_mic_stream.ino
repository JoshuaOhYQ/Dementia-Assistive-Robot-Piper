/*
  PIPER - ESP32 voice link: microphone up, speech back (ESP32 core 3.x)

  Two TCP links, both opened by the ESP32 to the robot server:

    port 5001  mic      ESP32 -> PC    raw 16 kHz 16-bit mono PCM,
                                       32 ms per packet, no header.

    port 5002  speaker  PC -> ESP32    one message per spoken clip:
                                         uint32  PCM byte count  (LE)
                                         uint32  sample rate Hz  (LE)
                                         int16   mono PCM        (LE)
                                       The ESP32 answers with one 0x01
                                       byte once the clip has played.

  That 0x01 reply is what keeps the robot from transcribing its own
  voice, so it is sent only after the audio has actually come out of
  the speaker - not when the last bytes are merely queued in DMA.

  Microphone audio pauses while a reply plays. That is deliberate: the
  server throws away anything buffered before it listens again, and the
  mic receiver tolerates a long gap (45 s) before calling the link dead.

  1. Start  python test_chat.py  (or services/esp32_mic_receiver.py)
     from the robot_server folder. It announces itself on the network
     as piper-server.local (mDNS), so no IP needs to be typed in here.
  2. Upload. The robot joins the demo hotspot (BUILT_IN_SSID below) by itself.
     If that is not around it tries the Wi-Fi saved on the setup page, and if
     that fails too it opens its own Wi-Fi "PIPER-Setup"
     (no password): join it with your phone and pick your Wi-Fi on the
     page that opens (or go to 192.168.4.1). It is remembered. Hold BOOT
     while pressing EN/RESET to change it later.
  3. The blue LED (GPIO 2) shows how far the robot got:
       fast blink (4x a second)  setup page is open (join "PIPER-Setup")
       slow blink (1x a second)  joining Wi-Fi
       double blink, pause       Wi-Fi OK, but the laptop is not reached
                                 (PIPER not running, wrong IP, firewall)
       on, short dip every 2 s   mic connected, speaker link not yet
       solid on                  mic and speaker both connected - ready

  If the network blocks mDNS (some campus networks do), the sketch uses
  the laptop IP typed on the setup page (or SERVER_IP_FALLBACK below).

  Campus Wi-Fi (SunwayEdu-MainCampus) keeps devices from reaching each
  other, so the ESP32 and the laptop both join the phone hotspot
  "BigDong" instead (2.4 GHz).

  Wiring:
    INMP441     VDD -> 3V3   GND -> GND   L/R -> GND
                SCK -> G19   WS  -> G4    SD  -> G34

    GF1002      5V  -> 5V    GND -> GND          (PAM8403, analog input)
    (PAM8403)   L   -> D25   G   -> GND          R -> not connected
                L+ / L- -> speaker. Never connect L- to GND.
                Start with its volume knob low: the DAC signal is strong.

  The speaker is driven by the ESP32's built-in 8-bit DAC on D25.
  The DAC borrows I2S unit 0, so the mic uses I2S unit 1.
*/

#include <WiFi.h>
#include <ESPmDNS.h>
#include <ESP_I2S.h>
#include <Preferences.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <freertos/stream_buffer.h>
#include "driver/dac_continuous.h"
// Wi-Fi is set from a phone on the setup page (like the Instructables
// project), not in the code. secrets.h is no longer used.

// ---- Wi-Fi setup page ----
// First start (nothing saved yet), or when the saved Wi-Fi can't be joined:
// the robot makes its own open Wi-Fi called SETUP_AP_NAME. Join it with a
// phone, a page opens (or go to 192.168.4.1), pick your Wi-Fi, type the
// password and press Save. It is remembered, even after power-off.
// To change networks later: hold the BOOT button while pressing EN/RESET,
// keep holding for 2 s, and the setup page opens.
const char *SETUP_AP_NAME = "PIPER-Setup";
const char *SETUP_AP_PASS = "";                 // "" = open, like Instructables;
                                                // or 8+ characters to lock it
#define BOOT_BUTTON         0                   // the board's BOOT button
#define WIFI_JOIN_MS        20000               // give up on a network after this
#define SETUP_PAGE_MINUTES  5                   // then restart and try the saved Wi-Fi again

// ---- Demo hotspot, tried first at every start (no phone needed).
// Same one as the fall board and the house board. "" = setup page only.
const char *BUILT_IN_SSID = "BigDong";
const char *BUILT_IN_PASS = "645619123";

// ---- Settings: same Wi-Fi as the laptop
const char *SERVER_HOSTNAME = "piper-server";   // = MDNS_HOSTNAME in config.py, no ".local"
// Only used if the mDNS lookup fails; "" for none. This is the laptop's
// IP on the phone hotspot "BigDong" - the phone may hand out a new one
// another day (run ipconfig). On the laptop's own Windows Mobile Hotspot
// it would always be 192.168.137.1.
const char *SERVER_IP_FALLBACK = "172.20.10.5";   // the laptop on BigDong
const char *ESP32_HOSTNAME = "piper-esp32";     // this board's own mDNS name
const uint16_t MIC_PORT = 5001;
const uint16_t SPEAKER_PORT = 5002;

// ---- Microphone pins (INMP441) ----
#define I2S_SCK 19
#define I2S_WS  4
#define I2S_SD  34

// ---- Amplifier (GF1002 / PAM8403): built-in DAC channel 0 = D25 ----
#define SPEAKER_VOLUME 0.8f   // 0.0 - 1.0. Lower this (or the knob) if it distorts

#define STATUS_LED  2
#define SAMPLE_RATE 16000
#define CHUNK       512  // 32 ms per packet - the size Silero VAD wants
#define GAIN_SHIFT  16   // 16 = no gain, 14 = 4x louder, 13 = 8x. Raise the number if "peak" hits 100 %

// Piper's own rate; every clip carries its real rate in the header,
// so this is only what the DAC starts at.
#define AMP_START_RATE 22050

#define PLAY_CHUNK       512    // bytes pulled from the socket per write
#define CONNECT_TIMEOUT  600    // ms. A closed port refuses faster than this
#define RETRY_MS         3000   // wait before trying a dead link again
#define HEADER_TIMEOUT   4000   // ms to wait for the 8 header bytes
#define CLIP_TIMEOUT     4000   // ms to wait for more audio mid-clip
#define DRAIN_MARGIN_MS  150    // safety on top of the clip's own length
#define MIC_DRAIN_MS     250    // mic audio to bin after the speaker stops
#define MDNS_TIMEOUT     1500   // ms to wait for piper-server.local to answer

// The mic is read by its own task into this buffer, and loop() sends it
// on. A Wi-Fi send that stalls (common on a phone hotspot) or a slow
// connect attempt then only delays the audio instead of losing it: the
// INMP441's own DMA buffer holds well under 0.1 s and used to overflow,
// cutting chunks out of every sentence.
#define MIC_BUFFER_BYTES (SAMPLE_RATE * 2 * 2)   // 2 s of 16-bit audio

I2SClass mic(I2S_NUM_1);          // unit 0 is taken by the DAC
dac_continuous_handle_t dac = NULL;
uint32_t dacRate = 0;
uint8_t dacBuf[PLAY_CHUNK / sizeof(int16_t)];

WiFiClient micClient;
WiFiClient speakerClient;

IPAddress serverIP;          // filled in by findServer()
bool haveServerIP = false;

int32_t raw[CHUNK];          // mic task only
int16_t pcm[CHUNK];          // mic task only
uint8_t sendBuf[CHUNK * sizeof(int16_t)];
int16_t playBuf[PLAY_CHUNK / sizeof(int16_t)];

StreamBufferHandle_t micBuffer;
volatile bool micPaused = false;     // true while a reply plays
volatile int32_t peak = 0;
volatile uint32_t droppedBytes = 0;  // audio lost because the buffer was full
unsigned long lastReport = 0;
unsigned long lastMicTry = 0;
unsigned long lastSpeakerTry = 0;

// ---- Status LED: what the robot is doing, at a glance ----
enum LedState : uint8_t {
  LED_OFF,        // starting up
  LED_SETUP,      // fast blink: setup page open
  LED_JOINING,    // slow blink: joining Wi-Fi
  LED_NO_SERVER,  // double blink: Wi-Fi OK, laptop not reached
  LED_MIC_ONLY,   // on with a short dip: mic linked, speaker not yet
  LED_READY       // solid: mic and speaker linked
};
volatile LedState ledState = LED_OFF;

// Runs on its own so the LED keeps blinking while loop() is blocked
// joining Wi-Fi, connecting, or playing a clip.
static void ledTask(void *) {
  for (;;) {
    unsigned long t = millis();
    bool on = false;
    switch (ledState) {
      case LED_SETUP:     on = (t / 125) % 2;                 break;
      case LED_JOINING:   on = (t / 500) % 2;                 break;
      case LED_NO_SERVER: { unsigned long p = t % 2000;       // blink-blink-pause
                            on = p < 150 || (p >= 300 && p < 450); } break;
      case LED_MIC_ONLY:  on = (t % 2000) >= 150;             break;
      case LED_READY:     on = true;                          break;
      default:            on = false;                         break;
    }
    digitalWrite(STATUS_LED, on);
    vTaskDelay(pdMS_TO_TICKS(20));
  }
}

// The state once Wi-Fi is up, from which links are connected.
static void showLinkState();

// millis() comparisons written so they survive the 49-day rollover
static inline bool reached(unsigned long deadline) {
  return (long)(millis() - deadline) >= 0;
}

static bool dueAgain(unsigned long &last, uint32_t interval) {
  if (last != 0 && !reached(last + interval)) {
    return false;
  }
  last = millis();
  return true;
}

static uint32_t le32(const uint8_t *b) {
  return (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
}

Preferences prefs;
String wifiSsid, wifiPass, serverFallback;

static void loadSettings() {
  prefs.begin("piper", true);
  wifiSsid = prefs.getString("ssid", "");      // empty until set on the setup page
  wifiPass = prefs.getString("pass", "");
  serverFallback = prefs.getString("server", SERVER_IP_FALLBACK);
  prefs.end();
}

static String htmlEscape(const String &in) {
  String out;
  for (char c : in) {
    if (c == '<') out += "&lt;";
    else if (c == '>') out += "&gt;";
    else if (c == '&') out += "&amp;";
    else if (c == '"') out += "&quot;";
    else out += c;
  }
  return out;
}

// The robot's own Wi-Fi with a page for choosing the real network.
// Never returns: it restarts after Save, or after SETUP_PAGE_MINUTES.
static void runSetupPage() {
  Serial.printf("\nWi-Fi setup: on your phone join \"%s\"%s, then open 192.168.4.1\n",
                SETUP_AP_NAME, SETUP_AP_PASS[0] ? " (password set in the sketch)" : " (no password)");

  WiFi.disconnect(true);
  WiFi.mode(WIFI_AP_STA);
  int found = WiFi.scanNetworks();            // list nearby networks for the page
  WiFi.softAP(SETUP_AP_NAME, SETUP_AP_PASS[0] ? SETUP_AP_PASS : NULL);

  DNSServer dns;                              // sends every web address to this page,
  dns.start(53, "*", WiFi.softAPIP());        // so phones open it by themselves
  WebServer web(80);

  web.on("/save", HTTP_POST, [&]() {
    String ssid = web.arg("ssid");
    if (ssid.length() == 0) ssid = web.arg("ssid_typed");
    ssid.trim();
    if (ssid.length() == 0) {
      web.send(400, "text/html", "<p>Pick or type a Wi-Fi name. <a href='/'>Back</a></p>");
      return;
    }
    prefs.begin("piper", false);
    prefs.putString("ssid", ssid);
    prefs.putString("pass", web.arg("pass"));
    String server = web.arg("server");
    server.trim();
    prefs.putString("server", server.length() ? server : String(SERVER_IP_FALLBACK));
    prefs.end();
    web.send(200, "text/html",
             "<meta name=viewport content='width=device-width'>"
             "<h2>Saved</h2><p>PIPER is restarting and joining <b>" + htmlEscape(ssid) +
             "</b>. You can leave this network now.</p>");
    Serial.printf("Saved Wi-Fi \"%s\" - restarting.\n", ssid.c_str());
    delay(1500);
    ESP.restart();
  });

  web.onNotFound([&]() {
    String page =
        "<meta name=viewport content='width=device-width'>"
        "<style>body{font-family:sans-serif;max-width:420px;margin:auto;padding:16px}"
        "input,select,button{width:100%;padding:10px;margin:6px 0;font-size:16px}</style>"
        "<h2>PIPER Wi-Fi setup</h2><form method=post action=/save>"
        "<label>Wi-Fi network</label><select name=ssid><option value=''>(type it below)</option>";
    for (int i = 0; i < found; i++) {
      String n = htmlEscape(WiFi.SSID(i));
      page += "<option" + String(WiFi.SSID(i) == wifiSsid ? " selected" : "") + ">" + n + "</option>";
    }
    page +=
        "</select><input name=ssid_typed placeholder='or type the name (hidden networks)'>"
        "<label>Password</label><input name=pass type=password>"
        "<label>Laptop IP (optional, only if PIPER can't find the laptop)</label>"
        "<input name=server value='" + htmlEscape(serverFallback) + "'>"
        "<button>Save</button></form>"
        "<p style='color:#666'>Use a 2.4 GHz network. The laptop must be on the same Wi-Fi.</p>";
    web.send(200, "text/html", page);
  });
  web.begin();

  ledState = LED_SETUP;
  unsigned long until = millis() + SETUP_PAGE_MINUTES * 60000UL;
  while (millis() < until) {
    dns.processNextRequest();
    web.handleClient();
    delay(2);
  }
  Serial.println("Setup page timed out - restarting to try the saved Wi-Fi again.");
  ESP.restart();
}

static bool bootButtonHeld() {
  pinMode(BOOT_BUTTON, INPUT_PULLUP);
  unsigned long start = millis();
  while (digitalRead(BOOT_BUTTON) == LOW) {
    if (millis() - start > 2000) return true;
    delay(10);
  }
  return false;
}

static bool joinWiFi(const char *ssid, const char *pass) {
  Serial.printf("Joining Wi-Fi \"%s\"", ssid);
  WiFi.disconnect();                          // forget a half-made earlier attempt
  WiFi.begin(ssid, pass);
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED) {
    if (millis() - start > WIFI_JOIN_MS) {
      Serial.println("\nCould not join that Wi-Fi.");
      return false;
    }
    delay(500);
    Serial.print(".");
  }
  return true;
}

void connectWiFi() {
  ledState = LED_JOINING;
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);  // no power saving: steadier audio

  bool joined = false;
  if (BUILT_IN_SSID[0] && joinWiFi(BUILT_IN_SSID, BUILT_IN_PASS)) {
    joined = true;
    serverFallback = SERVER_IP_FALLBACK;      // not an old address from the setup page
  }
  // also when the setup page has BigDong with a newer password
  if (!joined && wifiSsid.length() &&
      (wifiSsid != BUILT_IN_SSID || wifiPass != BUILT_IN_PASS)) {
    joined = joinWiFi(wifiSsid.c_str(), wifiPass.c_str());
  }
  if (!joined) {
    runSetupPage();                           // does not return
  }
  ledState = LED_NO_SERVER;
  Serial.printf("\nWi-Fi connected, ESP32 IP %s\n", WiFi.localIP().toString().c_str());

  // mDNS has to be running on the ESP32 before it can look names up.
  MDNS.end();
  if (!MDNS.begin(ESP32_HOSTNAME)) {
    Serial.println("mDNS failed to start - will use the laptop IP fallback.");
  }
}

// Look up piper-server.local. Done before every mic connection attempt,
// so a laptop that changed IP is found again without re-flashing.
static void findServer() {
  IPAddress ip = MDNS.queryHost(SERVER_HOSTNAME, MDNS_TIMEOUT);

  if (ip != IPAddress()) {
    if (!haveServerIP || ip != serverIP) {
      Serial.printf("Found %s.local at %s\n", SERVER_HOSTNAME, ip.toString().c_str());
    }
    serverIP = ip;
    haveServerIP = true;
    return;
  }

  // Lookup failed: keep the last address that worked, else the fallback.
  if (!haveServerIP && serverFallback.length() && serverIP.fromString(serverFallback.c_str())) {
    haveServerIP = true;
  }
  Serial.printf("%s.local did not answer (server not running, or the network blocks mDNS)%s\n",
                SERVER_HOSTNAME, haveServerIP ? " - trying the last known IP." : ".");
}

// Runs forever on its own task: read the mic every 32 ms, no matter what
// loop() is busy with, and queue the audio for sending.
static void micTask(void *) {
  for (;;) {
    size_t bytesRead = mic.readBytes((char *)raw, sizeof(raw));
    int n = bytesRead / sizeof(int32_t);
    if (n == 0) {
      continue;
    }

    // 24-bit mic samples -> 16-bit with some gain, clipped to the int16 range.
    int32_t pk = peak;
    for (int i = 0; i < n; i++) {
      int32_t s = raw[i] >> GAIN_SHIFT;
      if (s > 32767) s = 32767;
      if (s < -32768) s = -32768;
      pcm[i] = (int16_t)s;
      int32_t a = (s < 0) ? -s : s;
      if (a > pk) pk = a;
    }
    peak = pk;

    // While a reply plays, the mic only hears Piper: don't queue it.
    if (micPaused) {
      continue;
    }

    // Whole blocks only, so a full buffer can't split a sample in half.
    size_t bytes = n * sizeof(int16_t);
    if (xStreamBufferSpacesAvailable(micBuffer) >= bytes) {
      xStreamBufferSend(micBuffer, pcm, bytes, 0);
    } else {
      droppedBytes += bytes;
    }
  }
}

// Throw away queued mic audio, e.g. what it heard of Piper's own voice.
static void clearMic() {
  xStreamBufferReset(micBuffer);
  droppedBytes = 0;   // overflow while offline or paused isn't a real loss
}

// Fill `dst` with exactly `need` bytes. Returns false if the link dies
// or goes quiet for `timeoutMs`; any progress restarts that clock.
static bool readExact(WiFiClient &client, uint8_t *dst, size_t need, uint32_t timeoutMs) {
  size_t got = 0;
  unsigned long deadline = millis() + timeoutMs;

  while (got < need) {
    if (!client.connected() && client.available() == 0) {
      return false;
    }

    int n = client.read(dst + got, need - got);

    if (n > 0) {
      got += (size_t)n;
      deadline = millis() + timeoutMs;
    } else if (reached(deadline)) {
      return false;
    } else {
      delay(1);
    }
  }

  return true;
}

// (Re)start the DAC at `rate`. It can't change rate while running.
static bool dacStart(uint32_t rate) {
  if (dac != NULL && dacRate == rate) return true;
  if (dac != NULL) {
    dac_continuous_disable(dac);
    dac_continuous_del_channels(dac);
    dac = NULL;
  }
  dac_continuous_config_t cfg = {};
  cfg.chan_mask = DAC_CHANNEL_MASK_CH0;   // D25
  cfg.desc_num  = 8;
  cfg.buf_size  = 1024;
  cfg.freq_hz   = rate;
  cfg.offset    = 0;
  cfg.clk_src   = DAC_DIGI_CLK_SRC_DEFAULT;
  cfg.chan_mode = DAC_CHANNEL_MODE_SIMUL;
  if (dac_continuous_new_channels(&cfg, &dac) != ESP_OK) { dac = NULL; return false; }
  if (dac_continuous_enable(dac) != ESP_OK) {
    dac_continuous_del_channels(dac);
    dac = NULL;
    return false;
  }
  dacRate = rate;
  return true;
}

// 16-bit audio -> the DAC's 8-bit format (0-255, 128 = silence) on D25.
static bool dacPlay(const int16_t *in, size_t samples) {
  for (size_t i = 0; i < samples; i++) {
    int32_t s = (int32_t)(in[i] * SPEAKER_VOLUME);
    dacBuf[i] = (uint8_t)((s >> 8) + 128);
  }
  size_t loaded = 0;
  return dac_continuous_write(dac, dacBuf, samples, &loaded, 1000) == ESP_OK;
}

// A little silence (mid-level) so the speaker doesn't click.
static void dacSilence(size_t samples) {
  memset(dacBuf, 128, sizeof(dacBuf));
  while (samples > 0) {
    size_t n = samples < sizeof(dacBuf) ? samples : sizeof(dacBuf);
    size_t loaded = 0;
    dac_continuous_write(dac, dacBuf, n, &loaded, 1000);
    samples -= n;
  }
}

// One clip: header, audio, then the 0x01 "finished playing" reply.
static void playClip() {
  uint8_t header[8];

  if (!readExact(speakerClient, header, sizeof(header), HEADER_TIMEOUT)) {
    Serial.println("[speaker] header never arrived - dropping the link.");
    speakerClient.stop();
    return;
  }

  uint32_t payloadBytes = le32(header);
  uint32_t rate = le32(header + 4);

  // A bad header means the byte stream is out of step. There is no way
  // to resync mid-stream, so drop the link and let it reconnect clean.
  if (payloadBytes == 0 || (payloadBytes & 1) || rate < 8000 || rate > 48000) {
    Serial.printf("[speaker] nonsense header (%u bytes, %u Hz) - reconnecting.\n",
                  (unsigned)payloadBytes, (unsigned)rate);
    speakerClient.stop();
    return;
  }

  if (!dacStart(rate)) {
    Serial.printf("[speaker] DAC refused %u Hz.\n", (unsigned)rate);
    speakerClient.stop();
    return;
  }

  const uint32_t samples = payloadBytes / sizeof(int16_t);
  uint32_t remaining = payloadBytes;
  unsigned long firstWrite = 0;

  while (remaining > 0) {
    size_t want = remaining < sizeof(playBuf) ? (size_t)remaining : sizeof(playBuf);

    if (!readExact(speakerClient, (uint8_t *)playBuf, want, CLIP_TIMEOUT)) {
      Serial.println("[speaker] clip cut short - dropping the link.");
      speakerClient.stop();
      return;
    }

    if (firstWrite == 0) {
      firstWrite = millis();
    }

    if (!dacPlay(playBuf, want / sizeof(int16_t))) {
      Serial.println("[speaker] DAC write failed.");
      speakerClient.stop();
      return;
    }

    remaining -= want;
  }
  dacSilence(rate / 50);   // 20 ms of quiet after the last word

  // write() only queues audio for DMA. Sit out the clip's real length
  // before answering, or the robot starts listening while the end of
  // the sentence is still playing - and then transcribes itself.
  uint32_t playMs = (uint32_t)(((uint64_t)samples * 1000ULL) / rate);
  unsigned long doneAt = firstWrite + playMs + DRAIN_MARGIN_MS;
  while (!reached(doneAt)) {
    delay(5);
  }

  if (speakerClient.write((uint8_t)0x01) != 1) {
    Serial.println("[speaker] could not send the finished-playing reply.");
    speakerClient.stop();
    return;
  }

  Serial.printf("[speaker] played %.2f s at %u Hz\n", samples / (float)rate, (unsigned)rate);
}

static void ensureMicLink() {
  if (micClient.connected()) {
    return;
  }

  if (!dueAgain(lastMicTry, RETRY_MS)) {
    return;
  }

  findServer();
  if (!haveServerIP) {
    return;
  }

  Serial.printf("Connecting mic to %s:%u ... ", serverIP.toString().c_str(), MIC_PORT);

  if (!micClient.connect(serverIP, MIC_PORT, CONNECT_TIMEOUT)) {
    Serial.println("failed. Is PIPER (python run_piper.py) running on the laptop?");
    return;
  }

  micClient.setNoDelay(true);
  Serial.println("connected, streaming.");
  clearMic();   // start from fresh audio, not what queued while offline
}

static void ensureSpeakerLink() {
  if (speakerClient.connected()) {
    return;
  }

  if (!dueAgain(lastSpeakerTry, RETRY_MS)) {
    return;
  }

  // Quiet about this one: the mic is what matters, and the server only
  // opens this port when SPEAKER_SOURCE is "esp32" in config.py.
  // Uses the address the mic link found; no lookup of its own.
  if (!haveServerIP || !speakerClient.connect(serverIP, SPEAKER_PORT, CONNECT_TIMEOUT)) {
    return;
  }

  speakerClient.setNoDelay(true);
  Serial.printf("[speaker] connected to %s:%u - replies play on the robot.\n",
                serverIP.toString().c_str(), SPEAKER_PORT);
}

// Send whatever the mic task has queued. Waits up to 40 ms for audio,
// which is what paces this loop while streaming.
static void streamMic() {
  size_t got = xStreamBufferReceive(micBuffer, sendBuf, sizeof(sendBuf), pdMS_TO_TICKS(40));

  if (got > 0 && micClient.write(sendBuf, got) != got) {
    Serial.println("Mic send failed - reconnecting.");
    micClient.stop();
    return;
  }

  if (millis() - lastReport > 5000) {
    lastReport = millis();
    uint32_t lost = droppedBytes;
    droppedBytes = 0;
    Serial.printf("streaming, peak %d %%", (int)(100L * peak / 32768));
    if (lost > 0) {
      // Wi-Fi stalled for over 2 s: the buffer filled up and audio was lost.
      Serial.printf(", LOST %.1f s of audio (Wi-Fi too slow)",
                    lost / (float)(SAMPLE_RATE * sizeof(int16_t)));
    }
    Serial.println();
    peak = 0;
  }
}

static void showLinkState() {
  if (!micClient.connected())          ledState = LED_NO_SERVER;
  else if (!speakerClient.connected()) ledState = LED_MIC_ONLY;
  else                                 ledState = LED_READY;
}

void setup() {
  Serial.begin(115200);
  delay(500);
  pinMode(STATUS_LED, OUTPUT);
  digitalWrite(STATUS_LED, LOW);
  xTaskCreatePinnedToCore(ledTask, "led", 2048, NULL, 1, NULL, 0);

  // DAC first: it needs I2S unit 0, so the mic gets unit 1.
  if (dacStart(AMP_START_RATE)) {
    dacSilence(AMP_START_RATE / 10);
  } else {
    Serial.println("Speaker DAC start FAILED - mic will still work.");
  }

  mic.setPins(I2S_SCK, I2S_WS, -1, I2S_SD);
  if (!mic.begin(I2S_MODE_STD, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_32BIT,
                 I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT)) {
    Serial.println("Mic I2S begin FAILED - check the pin numbers.");
    while (true) delay(1000);
  }


  micBuffer = xStreamBufferCreate(MIC_BUFFER_BYTES, 1);
  if (micBuffer == NULL) {
    Serial.println("Not enough memory for the mic buffer.");
    while (true) delay(1000);
  }
  // Higher priority than loop(), so reading the mic always comes first.
  xTaskCreatePinnedToCore(micTask, "mic", 4096, NULL, 5, NULL, 1);

  loadSettings();
  if (bootButtonHeld()) {
    runSetupPage();                           // BOOT held at start-up: change Wi-Fi
  }
  connectWiFi();
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    micClient.stop();
    speakerClient.stop();
    connectWiFi();
  }

  ensureMicLink();
  ensureSpeakerLink();
  showLinkState();

  // A waiting reply wins: play it, with the mic paused meanwhile.
  if (speakerClient.connected() && speakerClient.available() > 0) {
    micPaused = true;
    playClip();
    delay(MIC_DRAIN_MS);   // let the room go quiet after the last word
    clearMic();
    micPaused = false;
    return;
  }

  if (micClient.connected()) {
    streamMic();
  } else {
    delay(20);   // nothing to do but wait out the reconnect cooldown
  }
}
