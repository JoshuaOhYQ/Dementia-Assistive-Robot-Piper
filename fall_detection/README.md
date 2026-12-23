[PIPER_Fall_Detection_v3.5.1.md](https://github.com/user-attachments/files/36608658/PIPER_Fall_Detection_v3.5.1.md)
# PIPER Fall Detection — Version 3.5.1

Thermal fall-detection node for **PIPER**, a home robot for seniors with dementia.
An ESP32 with a GY-MCU90640 thermal camera (32 × 24) watches one room, decides when someone has fallen,
and sends a **Telegram** alert straight from the board to the caregivers.

| | |
|---|---|
| Firmware | 3.5.1 |
| Board | ESP32 Dev Module (Arduino core 3.x) |
| Sensor | GY-MCU90640, 32 × 24 pixels, UART (TX → GPIO16, RX → GPIO17), wall-mounted |
| Alerts | Telegram bot `@piper_fall_bot`, sent directly from the board |
| Dashboard | `http://<board-ip>/` on the same Wi-Fi (backup: `http://192.168.4.1/`) |

---

## What changed in 3.5.1

| Change | Details |
|---|---|
| Telegram from the board | New `telegram_notify.h`. No laptop, Mosquitto or fixed IP needed |
| Stand-up window 5 s → **15 s** | After a sudden drop the person has 15 s to stand up before a fall alert |
| MQTT off by default | `MQTT_ENABLED 0`; an unreachable broker would pause the sensor loop |
| Boot message | Telegram "ON and watching" with the current dashboard link |
| Fall logic | Unchanged from 3.5.0 (the three simple rules) |
| Real-life testing | 280 trials, 100% of falls caught, 96.4% correct overall (see below) |

---

## How the whole system works

```mermaid
flowchart TD
    A["Thermal camera<br/>768 temperatures, 3 times a second"] --> B["Body mask<br/>warm pixels vs the empty room"]
    B --> C["AI: posture<br/>stand, sit, lie or empty"]
    B --> D["Rules: timing<br/>drop speed, 15 s, 30 s, zones"]
    C -->|posture| D
    D --> E{"Alert decided<br/>fall alert or gentle check"}
    E --> F["Telegram<br/>4 caregivers, sent from the board"]
    E --> G["Dashboard<br/>live view on the same Wi-Fi"]
```

- **Body mask:** each pixel remembers the empty room's temperature; pixels more than 0.8 °C warmer form the body.
- **AI:** a small neural network (multilayer perceptron, 192 → 32 → 16 → 4) reads the 16 × 12 mask and says the posture.
- **Rules:** decide *when* a posture becomes a fall, using speed and time.
- **Safety net:** if the AI fails its boot self-test or contradicts a clearly flat body, the rules use the body's shape alone.

## How a fall is decided

```mermaid
flowchart TD
    P["Person in view"] --> Q{"How did they go down?"}
    Q --> S1["Sudden drop<br/>fast fall, any position"]
    Q --> S2["Slow sit on floor"]
    Q --> S3["Slow lie on floor"]
    S1 --> T1{"Up within 15 s?"}
    T1 -->|yes| N["Near-fall logged<br/>no alert"]
    T1 -->|no| F1["FALL ALERT"]
    S2 --> T2{"Still sitting after 10 min?"}
    T2 -->|yes| C2["CHECK: are you okay?"]
    T2 -->|gets up| OK2["No alert"]
    S3 --> T3{"Still 30 s,<br/>or on floor 2 min?"}
    T3 -->|yes| F3["FALL ALERT"]
    T3 -->|moves / gets up| W["Keep watching"]
    F1 --> TG["Telegram to caregivers"]
    C2 --> TG
    F3 --> TG
    TG --> AC["ALL CLEAR when they get up or say they're OK<br/>reminder every 5 min while a fall is active"]
```

Lying down in a **bed or sofa zone** (painted on the dashboard) never raises an alarm.

## Telegram messages

| Message | When |
|---|---|
| ✅ ON and watching + dashboard link | Board starts on Wi-Fi |
| 🚨 FALL ALERT + reason + live-view link | A fall is decided |
| ⚠️ CHECK: are you okay? | Sitting on the floor for 10 minutes |
| 🚨 STILL ACTIVE | Every 5 min while a fall alert is not cleared |
| ✅ ALL CLEAR | They got up, or "Person says they're OK" was pressed |
| ℹ️ Back on Wi-Fi + new link | The board's address changed |

---

## Real-life test results (Dec 2026)

**4 volunteers × 7 scenarios × 10 trials = 280 trials**, sensor wall-mounted, firmware 3.5.1 (15 s stand-up window).
A trial passes when the system does the right thing: alert for a real fall, no alert otherwise.

| Scenario | Expected | Passed | Success |
|---|---|---|---|
| Fall flat | Fall alert | 40 / 40 | 100% |
| Fall to sitting | Fall alert | 40 / 40 | 100% |
| Fall flat, then stand up | Near-fall, no alert | 35 / 40 | 87.5% |
| Fall to sitting, then stand up | Near-fall, no alert | 40 / 40 | 100% |
| Sit on a chair | No alert | 40 / 40 | 100% |
| Stand | No alert | 40 / 40 | 100% |
| Sit on the floor slowly | No alert | 35 / 40 | 87.5% |
| **All** | | **270 / 280** | **96.4%** |

| Measure | Result |
|---|---|
| Real falls caught (sensitivity) | **80 / 80 = 100%** (fall flat + fall to sitting) |
| Correct "no alert" on non-falls (specificity) | **190 / 200 = 95%** |
| Wrong results | 10, all in non-fall scenarios |

**Where it failed**
- *Fall flat, then stand up* — 5 fails (volunteer 1: 3, volunteer 4: 2). Likely the person was not detected as standing within 15 s.
- *Sit on the floor slowly* — 5 fails, **all from one volunteer** (trials 14, 17–20). Points to body size or sitting position for that person, not a general fault.
- No real fall was missed.

> The sheet records pass/fail only. The table assumes each fail in a "no alert" scenario was an unwanted alert; confirm this before quoting a false-alarm rate.

---

## Files

| File | Purpose |
|---|---|
| `piper_fall_detect.ino` | Main sketch: sensor, web dashboard, Telegram hooks (upload this) |
| `config.h` | Your settings: Wi-Fi, Telegram, zones, tuning |
| `fall_algo.h` | Detection algorithm (body mask, rules, AI) |
| `posture_model.h` | Trained AI weights (6,772 numbers) |
| `telegram_notify.h` | Sends Telegram messages in the background |
| `dashboard.h` | Web page |
| `tools/ml_collect.py`, `tools/ml_train.py` | Record data and train the AI (PC) |
| `tools/telegram_alert.py` | Optional PC version (MQTT → Telegram); also lists chat IDs |

## Setup

1. **Telegram bot:** in Telegram, @BotFather → `/newbot` → copy the token. Each caregiver presses **START** on the bot.
2. **Chat IDs:** in Anaconda Prompt, `cd /d <path>\tools`, then `python telegram_alert.py --chat-ids`.
3. **`config.h`:**
   ```c
   #define WIFI_SSID            "YourHotspot"      // 2.4 GHz, with mobile data
   #define WIFI_PASS            "YourPassword"
   #define MQTT_ENABLED         0
   #define TELEGRAM_BOT_TOKEN   "123456789:AA..."  // keep private
   #define TELEGRAM_CHAT_IDS    "id1,id2,id3,id4"
   #define ROOM_NAME            "Bedroom"
   ```
4. **Upload** `piper_fall_detect.ino` in Arduino IDE (if "Sketch too big": Tools → Partition Scheme → Huge APP).
5. **Check:** Serial Monitor (115200) shows `PIPER fall node 3.5.1` and `[telegram] on`; Telegram shows "ON and watching".
6. **Learn the room:** leave the room for 1 minute after power-on.

## Main settings

| Setting | Value | Meaning |
|---|---|---|
| `dropConfirmMs` | 15000 | Time to stand up after a sudden drop |
| `longLieMs` | 30000 | Lying still on the floor → fall |
| `floorMaxMs` | 120000 | On the floor this long → fall |
| `sitMaxMs` | 600000 | Sitting on the floor → check |
| `fgDelta` | 0.8 °C | How much warmer than the room counts as body |
| `TELEGRAM_REMIND_MIN` | 5 | Reminder interval while a fall is active |

## Troubleshooting

| Problem | Fix |
|---|---|
| `Wi-Fi failed`, board makes its own network | Check hotspot name/password; use 2.4 GHz (iPhone: Maximize Compatibility) |
| `[telegram] off` | Token or chat IDs empty in `config.h` |
| `HTTP 401` | Wrong or revoked token |
| `HTTP 400 chat not found` | Wrong chat ID, or that person has not pressed START |
| `HTTP -1` | Hotspot has no internet |
| Dashboard won't open | Your phone/laptop must be on the same Wi-Fi as the board; use the link from Telegram |

## Known limits

- One room, one person, one sensor position; moving the sensor needs new recordings and retraining.
- AI accuracy: 99.9 % on held-out recordings from the same room; 53.5 % / 65.6 % when trained at one time of day and tested at the other. The final model is trained on both.
- The AI is not trained on falls; falls are decided by the timing rules.
- Real-life tests: 4 young volunteers, one room, one sensor position, staged falls onto a mat. Not yet tested with elderly people or in other rooms.
- Telegram needs internet; the board cannot report its own power loss.
- The dashboard is only reachable on the same Wi-Fi.
- The 15 s window means an alert reaches caregivers about 15 s after the drop.
