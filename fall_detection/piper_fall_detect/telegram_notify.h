// =====================================================================
//  PIPER fall node — Telegram alerts sent straight from the board
//
//  The board talks to Telegram over the internet by itself, so no laptop,
//  Mosquitto or fixed IP address is needed. It only needs Wi-Fi with internet.
//
//  Sending runs in its own background task (core 0), so a slow or missing
//  internet connection never stops the sensor or the fall detector.
//
//  Settings go in config.h (see the block at the bottom of that file):
//    TELEGRAM_BOT_TOKEN   from @BotFather
//    TELEGRAM_CHAT_IDS    one or more chat IDs, comma-separated
//    ROOM_NAME            used in the message, e.g. "Bedroom"
// =====================================================================
#pragma once
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <stdarg.h>

#ifndef TELEGRAM_ENABLED
#define TELEGRAM_ENABLED      1
#endif
#ifndef TELEGRAM_BOT_TOKEN
#define TELEGRAM_BOT_TOKEN    ""
#endif
#ifndef TELEGRAM_CHAT_IDS
#define TELEGRAM_CHAT_IDS     ""
#endif
#ifndef ROOM_NAME
#define ROOM_NAME             "Bedroom"
#endif
#ifndef TELEGRAM_SEND_CHECKS
#define TELEGRAM_SEND_CHECKS  1      // also send gentle "are you okay?" checks
#endif
#ifndef TELEGRAM_REMIND_MIN
#define TELEGRAM_REMIND_MIN   5      // repeat a FALL ALERT every N minutes until cleared (0 = never)
#endif

namespace tg {

struct Msg { char text[480]; };
static QueueHandle_t queue = nullptr;
static volatile uint32_t sentOk = 0, sentFail = 0;

inline bool enabled() {
  return TELEGRAM_ENABLED && strlen(TELEGRAM_BOT_TOKEN) > 20 && strlen(TELEGRAM_CHAT_IDS) > 0;
}

inline String urlEncode(const char* s) {
  static const char* hex = "0123456789ABCDEF";
  String out;
  out.reserve(strlen(s) * 3);
  for (const unsigned char* p = (const unsigned char*)s; *p; p++) {
    unsigned char c = *p;
    if (isalnum(c) || c == '-' || c == '_' || c == '.' || c == '~') out += (char)c;
    else { out += '%'; out += hex[c >> 4]; out += hex[c & 15]; }
  }
  return out;
}

// One HTTPS request to Telegram. Returns the HTTP code (200 = delivered).
inline int sendOne(const char* chatId, const char* text) {
  WiFiClientSecure client;
  client.setInsecure();            // no certificate check: simpler, fine for a prototype
  HTTPClient http;
  http.setTimeout(10000);
  String url = String("https://api.telegram.org/bot") + TELEGRAM_BOT_TOKEN + "/sendMessage";
  if (!http.begin(client, url)) return -1;
  http.addHeader("Content-Type", "application/x-www-form-urlencoded");
  String body = String("chat_id=") + urlEncode(chatId) + "&text=" + urlEncode(text);
  int code = http.POST(body);
  if (code != 200) {
    String resp = http.getString();
    Serial.printf("[telegram] chat %s: HTTP %d %s\n", chatId, code, resp.substring(0, 160).c_str());
  }
  http.end();
  return code;
}

inline void task(void*) {
  Msg m;
  for (;;) {
    if (xQueueReceive(queue, &m, portMAX_DELAY) != pdTRUE) continue;
    // wait up to 60 s for Wi-Fi
    for (int i = 0; i < 120 && WiFi.status() != WL_CONNECTED; i++) vTaskDelay(pdMS_TO_TICKS(500));
    char ids[160];
    strncpy(ids, TELEGRAM_CHAT_IDS, sizeof(ids) - 1);
    ids[sizeof(ids) - 1] = 0;
    char* save = nullptr;
    for (char* id = strtok_r(ids, ",", &save); id; id = strtok_r(nullptr, ",", &save)) {
      while (*id == ' ') id++;
      if (!*id) continue;
      int code = 0;
      for (int attempt = 1; attempt <= 3; attempt++) {
        code = sendOne(id, m.text);
        if (code == 200) break;
        if (code == 400 || code == 401 || code == 403 || code == 404) break;  // wrong token / chat id: no point retrying
        vTaskDelay(pdMS_TO_TICKS(3000 * attempt));
      }
      if (code == 200) { sentOk++; Serial.printf("[telegram] sent to %s\n", id); }
      else { sentFail++; Serial.printf("[telegram] FAILED to %s (HTTP %d)\n", id, code); }
    }
  }
}

inline void begin() {
  if (!enabled()) {
    Serial.println("[telegram] off (no bot token / chat id in config.h)");
    return;
  }
  queue = xQueueCreate(6, sizeof(Msg));
  xTaskCreatePinnedToCore(task, "telegram", 16384, nullptr, 1, nullptr, 0);
  Serial.println("[telegram] on");
}

// printf-style; queues the message and returns at once
inline void send(const char* fmt, ...) {
  if (!queue) return;
  Msg m;
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(m.text, sizeof(m.text), fmt, ap);
  va_end(ap);
  if (xQueueSend(queue, &m, 0) != pdTRUE) Serial.println("[telegram] queue full, message dropped");
}

// Plain-language reason, from fall::reasonName()
inline const char* reasonText(const char* r) {
  if (!strcmp(r, "sudden_drop"))               return "a sudden drop, still on the floor";
  if (!strcmp(r, "sudden_drop_sitting"))       return "a sudden drop into a sitting position";
  if (!strcmp(r, "descent_then_still"))        return "a fall, then lying still";
  if (!strcmp(r, "descent_then_on_floor"))     return "a fall, then staying on the floor";
  if (!strcmp(r, "long_lie"))                  return "lying still on the floor for 30 seconds";
  if (!strcmp(r, "floor_too_long"))            return "on the floor for more than 2 minutes";
  if (!strcmp(r, "lost_from_view_on_floor"))   return "lost from view while on the floor";
  if (!strcmp(r, "sat_after_drop_not_up"))     return "sitting on the floor after a drop, not up again";
  if (!strcmp(r, "sat_after_drop_still"))      return "sitting still on the floor after a drop";
  if (!strcmp(r, "sitting_on_floor_too_long")) return "sitting on the floor for 10 minutes";
  return r;
}

inline const char* clearText(const char* r) {
  if (!strcmp(r, "recovered")) return "They got up again";
  if (!strcmp(r, "user_ok"))   return "They said they're OK";
  if (!strcmp(r, "manual"))    return "Someone cleared the alert";
  return "The alert ended";
}

}  // namespace tg
