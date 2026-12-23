// =====================================================================
//  PIPER thermal fall detection — core algorithm
//
//  Pure C++ (no Arduino calls), so the SAME file runs on:
//    * the ESP32 (included by piper_fall_detect.ino), and
//    * the PC (compiled into replay/replay.cpp to re-run recorded sessions).
//  What the board decides and what the report's evaluation measures are
//  therefore guaranteed to be the same code.
//
//  Pipeline for each 32x24 frame:
//    1. Per-pixel background  ->  foreground = pixels warmer than their own background
//    2. Blob labelling        ->  keep the person, ignore small/static heat sources
//    3. Body features         ->  image moments: centroid, top, bottom, height, width,
//                                 elongation, fraction on the floor, motion
//    4. Posture               ->  UPRIGHT / LOW / FLOOR / REST (bed or sofa)
//    5. State machine         ->  MONITORING -> DESCENT -> ON_FLOOR -> FALL_ALERT
//                                 plus a separate "long lie" path
//  All timings are in milliseconds, so behaviour does not depend on frame rate.
// =====================================================================
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <math.h>

// AI posture model (written by tools/ml_train.py). Without the file, the
// detector simply uses the rules.
#if defined(__has_include)
#  if __has_include("posture_model.h")
#    include "posture_model.h"
#    define FALL_HAVE_MODEL 1
#  endif
#endif
#ifndef FALL_HAVE_MODEL
#  define FALL_HAVE_MODEL 0
#endif

namespace fall {

static const int W = 32;
static const int H = 24;
static const int N = W * H;
static const double PI_D = 3.14159265358979323846;

// ---- Room zones (one per pixel, set once per room) ------------------
//  '.' normal (wall, furniture tops, air)
//  'F' floor      — a body lying here counts as "on the floor"
//  'B' bed / sofa — lying here is resting, never a fall
//  'X' ignore     — radiator, TV, window in sun, kettle corner ...
enum Zone : uint8_t { Z_NORMAL = 0, Z_FLOOR = 1, Z_REST = 2, Z_IGNORE = 3 };

enum Mount : uint8_t { MOUNT_WALL = 0, MOUNT_CEILING = 1 };

enum Posture : uint8_t { P_NONE = 0, P_UPRIGHT, P_LOW, P_FLOOR, P_REST };

enum State : uint8_t {
  S_MONITORING = 0,  // normal
  S_DESCENT,         // fast downward movement seen, waiting to see where they end up
  S_ON_FLOOR,        // ended up on the floor after a descent, checking for recovery
  S_FALL_ALERT,      // confirmed — latched until person is upright again or someone clears it
  S_SAT_DOWN         // fast descent ended SITTING on the floor, watching whether they get up
};

enum Reason : uint8_t {
  R_NONE = 0,
  R_DESCENT_STILL,    // fast descent -> on floor -> not moving
  R_DESCENT_FLOOR,    // fast descent -> still on floor after floorConfirmMs (even if moving)
  R_LONG_LIE,         // on the floor and still for longLieMs, no descent seen (slow slide)
  R_FLOOR_TOO_LONG,   // on the floor for floorMaxMs, moving or not
  R_LOST_ON_FLOOR,    // was on the floor after a descent, then disappeared from view
  R_SIT_NOT_UP,       // (check) descent -> sitting on floor -> not up within sitNotUpMs
  R_SIT_STILL,        // (check) descent -> sitting on floor -> still for sitStillMs
  R_SIT_TOO_LONG,     // (check) sitting on the floor for sitMaxMs, no descent needed
  R_SUDDEN_DROP,      // sudden drop from standing, not back up within dropConfirmMs
  R_CLEAR_RECOVERED,  // (clear reasons) person seen upright again
  R_CLEAR_MANUAL,     // caregiver / dashboard button
  R_CLEAR_USER_OK     // PIPER asked and the person said they are fine
};

// Event bits returned by update() for the frame on which they happen
enum Event : uint16_t {
  EV_DESCENT   = 1 << 0,  // fast descent detected
  EV_ON_FLOOR  = 1 << 1,  // landed on the floor after a descent
  EV_STUMBLE   = 1 << 2,  // descent + floor, but got up before confirmation (near-fall)
  EV_FALL      = 1 << 3,  // fall confirmed -> alert raised
  EV_RECOVERED = 1 << 4,  // alert ended because the person is upright again
  EV_CLEARED   = 1 << 5,  // alert ended by command (manual / user_ok)
  EV_PERSON_IN = 1 << 6,
  EV_PERSON_OUT= 1 << 7,
  EV_SAT_DOWN  = 1 << 8,  // descent ended sitting on the floor (watching)
  EV_DROP_IGNORED = 1 << 9 // descent ended neither lying nor sitting on the floor (see dashboard log)
};

// ---- Tuning ---------------------------------------------------------
// Defaults are starting points. Tune them on YOUR recordings with
// tools/evaluate.py (it accepts --set name=value and --sweep).
struct Config {
  uint8_t  mount           = MOUNT_WALL;

  // Foreground / background
  float    fgDelta         = 1.3f;    // °C above a pixel's own background = body
  int      minBlobPixels   = 6;       // smaller warm blobs are ignored
  int      mergeGap        = 2;       // join body fragments within this many pixels
  float    bgAlpha         = 0.05f;   // learning rate for empty pixels (per frame)
  float    staticAlpha     = 0.01f;   // absorb heat sources that never move
  float    maxBlobFrac     = 0.45f;   // a warm blob bigger than this share of the image is the room warming, not a person
  float    moveToTrack     = 2.0f;    // px of net movement before a blob counts as a person that moved

  // Posture (wall mount)
  float    floorFracMin    = 0.60f;   // share of body pixels on floor zone to count as on floor
  float    floorFracSure   = 0.85f;   // ... this share counts even if the blob looks tall
  float    restFracMin     = 0.50f;   // share on bed/sofa zone to count as resting
  float    uprightRatio    = 1.20f;   // body height / width at or above this = upright
  // Lying vs sitting on the floor: compare the body's height now with its height
  // when the same person was last standing. Lying is much lower than sitting.
  // 1.0 = check off. Calibrate it: see "vs standing" on the dashboard.
  float    lyingHeightFrac = 1.00f;   // on floor counts as LYING only if height <= this x standing height
  // Backup for when the standing height is not known yet (person was already
  // low when they came into view): lying = height/width <= this. 0 = off.
  float    lyingRatioMax   = 0.00f;

  // Descent (wall mount): top of body drops fast while feet stay put
  uint32_t descentWindowMs = 1000;    // drop must happen within this time (falls take < ~1 s)
  float    descentMinRows  = 3.0f;    // top of body must drop at least this many rows
  float    descentMinFrac  = 0.40f;   // ... and at least this fraction of body height
  float    descentShrink   = 0.75f;   // body height must shrink to <= this ratio
  float    bottomRiseMax   = 2.0f;    // bottom edge may rise at most this (walking away raises it)

  // Ceiling mount (top-down view)
  float    ceilAreaGrowth  = 1.6f;    // area grows by this factor within the window = descent
  float    ceilLyingElong  = 1.8f;    // elongation at or above this = lying
  float    ceilLyingArea   = 1.8f;    // area >= this x upright area = lying
  float    ceilUprightArea = 12.0f;   // starting guess of upright area (pixels), learned online

  // Stillness
  float    stillMotion     = 0.15f;   // °C mean change per pixel (above sensor noise) = still
  uint32_t motionTauMs     = 700;     // smoothing time constant for motion

  // Timers (ms)
  uint32_t postureHoldMs   = 400;     // a new posture must persist this long
  uint32_t dropConfirmMs   = 15000;   // SIMPLE RULE: sudden drop -> FALL unless standing again (or on bed/sofa) after this
  uint32_t impactWindowMs  = 3000;    // (not used by the simple rule)
  uint32_t stillConfirmMs  = 6000;    // on floor after descent + still this long -> FALL
  uint32_t floorConfirmMs  = 15000;   // on floor after descent this long (moving or not) -> FALL
  uint32_t longLieMs       = 30000;   // on floor + still this long, no descent needed -> FALL
  uint32_t floorMaxMs      = 120000;  // on floor this long, moving or not -> FALL (0 = off)
  uint32_t recoverMs       = 3000;    // upright this long -> recovered
  uint32_t missingMs       = 2000;    // blob gone this long -> person gone
  uint32_t lostConfirmMs   = 10000;   // gone this long after landing on floor -> FALL

  // Falling into a SITTING position -> a gentle "check" (PIPER asks "are you okay?")
  float    sitFloorFrac    = 0.15f;   // share of body on floor zone to count as sitting ON THE FLOOR (rules)
  float    sitHeightFrac   = 0.75f;   // ... and height <= this x standing height (a chair is higher). 1 = skip
  float    sitFloorFracAI  = 0.05f;   // with the AI: AI says "sitting" + body touches the floor zone this much
  uint32_t sitNotUpMs      = 30000;   // after a drop: sitting on floor, not up again this long -> check
  uint32_t sitStillMs      = 10000;   // after a drop: sitting on floor and still this long -> check
  uint32_t sitToLieMs      = 5000;    // after a drop: sitting -> lying within this = still the same FALL
  uint32_t sitMaxMs        = 600000;  // sitting on the floor this long, no drop needed -> check (0 = off)

  // AI posture model (v3)
  uint8_t  useML           = 1;       // 1 = use posture_model.h when present, 0 = rules only
  uint32_t mlTauMs         = 500;     // smoothing of the AI's probabilities
  float    aiStandMinRatio = 0.80f;   // AI "standing" only believed if body H/W >= this (lying flat is ~0.4)

  uint32_t featureTauMs    = 250;     // smoothing time constant for body features (0 = none)
};

// Named access to tuning values (used by the PC tools and the /config page)
struct ParamDef { const char* name; char type; size_t offset; };  // type: 'f' float, 'u' uint32, 'i' int, 'b' uint8
#define FALL_P(t, n) { #n, t, offsetof(Config, n) }
static const ParamDef PARAMS[] = {
  FALL_P('b', mount),
  FALL_P('f', fgDelta), FALL_P('i', minBlobPixels), FALL_P('i', mergeGap),
  FALL_P('f', bgAlpha), FALL_P('f', staticAlpha), FALL_P('f', moveToTrack), FALL_P('f', maxBlobFrac),
  FALL_P('f', floorFracMin), FALL_P('f', floorFracSure), FALL_P('f', restFracMin), FALL_P('f', uprightRatio),
  FALL_P('f', lyingHeightFrac), FALL_P('f', lyingRatioMax),
  FALL_P('u', descentWindowMs), FALL_P('f', descentMinRows), FALL_P('f', descentMinFrac),
  FALL_P('f', descentShrink), FALL_P('f', bottomRiseMax),
  FALL_P('f', ceilAreaGrowth), FALL_P('f', ceilLyingElong), FALL_P('f', ceilLyingArea), FALL_P('f', ceilUprightArea),
  FALL_P('f', stillMotion), FALL_P('u', motionTauMs),
  FALL_P('u', postureHoldMs), FALL_P('u', dropConfirmMs), FALL_P('u', impactWindowMs), FALL_P('u', stillConfirmMs),
  FALL_P('u', floorConfirmMs), FALL_P('u', longLieMs), FALL_P('u', floorMaxMs),
  FALL_P('u', recoverMs), FALL_P('u', missingMs), FALL_P('u', lostConfirmMs),
  FALL_P('f', sitFloorFrac), FALL_P('f', sitHeightFrac), FALL_P('f', sitFloorFracAI),
  FALL_P('u', sitToLieMs), FALL_P('u', sitNotUpMs), FALL_P('u', sitStillMs), FALL_P('u', sitMaxMs),
  FALL_P('b', useML), FALL_P('u', mlTauMs), FALL_P('f', aiStandMinRatio),
  FALL_P('u', featureTauMs),
};
#undef FALL_P
static const int NUM_PARAMS = sizeof(PARAMS) / sizeof(PARAMS[0]);

inline bool setParam(Config& c, const char* name, double v) {
  for (int i = 0; i < NUM_PARAMS; i++) {
    if (strcmp(PARAMS[i].name, name) != 0) continue;
    char* p = reinterpret_cast<char*>(&c) + PARAMS[i].offset;
    switch (PARAMS[i].type) {
      case 'f': *reinterpret_cast<float*>(p)    = (float)v; break;
      case 'u': *reinterpret_cast<uint32_t*>(p) = (uint32_t)(v < 0 ? 0 : v); break;
      case 'i': *reinterpret_cast<int*>(p)      = (int)v; break;
      case 'b': *reinterpret_cast<uint8_t*>(p)  = (uint8_t)v; break;
    }
    return true;
  }
  return false;
}

inline double getParam(const Config& c, int i) {
  const char* p = reinterpret_cast<const char*>(&c) + PARAMS[i].offset;
  switch (PARAMS[i].type) {
    case 'f': return *reinterpret_cast<const float*>(p);
    case 'u': return *reinterpret_cast<const uint32_t*>(p);
    case 'i': return *reinterpret_cast<const int*>(p);
    case 'b': return *reinterpret_cast<const uint8_t*>(p);
  }
  return 0;
}

// Parse a room mask: 24 strings of 32 chars ('.', 'F', 'B', 'X').
// Missing/short rows are treated as '.'.
inline void parseMask(const char* const rows[H], uint8_t zone[N]) {
  for (int y = 0; y < H; y++) {
    const char* r = rows ? rows[y] : nullptr;
    size_t len = r ? strlen(r) : 0;
    for (int x = 0; x < W; x++) {
      char ch = (x < (int)len) ? r[x] : '.';
      zone[y * W + x] = (ch == 'F' || ch == 'f') ? Z_FLOOR
                      : (ch == 'B' || ch == 'b') ? Z_REST
                      : (ch == 'X' || ch == 'x') ? Z_IGNORE : Z_NORMAL;
    }
  }
}

// Same, from one 768-char string (row by row). Used by the PC tools.
inline void parseMaskFlat(const char* flat, uint8_t zone[N]) {
  size_t len = flat ? strlen(flat) : 0;
  for (int i = 0; i < N; i++) {
    char ch = (i < (int)len) ? flat[i] : '.';
    zone[i] = (ch == 'F' || ch == 'f') ? Z_FLOOR
            : (ch == 'B' || ch == 'b') ? Z_REST
            : (ch == 'X' || ch == 'x') ? Z_IGNORE : Z_NORMAL;
  }
}

inline char zoneChar(uint8_t z) { return z == Z_FLOOR ? 'F' : z == Z_REST ? 'B' : z == Z_IGNORE ? 'X' : '.'; }

// ---- Per-frame body features ------------------------------------------
struct Features {
  bool  present = false;   // a person blob was found this frame
  int   pixels = 0;        // blob size
  float cx = 0, cy = 0;    // centroid (column, row)
  float top = 0, bottom = 0, height = 0, width = 0;  // moment-based extents (rows/cols)
  float ratio = 0;         // height / width
  float elong = 1;         // major / minor axis (1 = round)
  float angleDeg = 0;      // major axis angle: 0 = horizontal, 90 = vertical
  float floorFrac = 0;     // share of blob pixels on floor zone
  float restFrac = 0;      // share on bed/sofa zone
  float motion = 0;        // smoothed mean temp change on the body, minus sensor noise
  float noise = 0;         // mean temp change on background pixels (sensor noise level)
  int   bx1 = -1, by1 = -1, bx2 = -1, by2 = -1;  // bounding box (for drawing only)
  float background = 0;    // median background temperature (for display)
};

// ---- Detector ---------------------------------------------------------------
class Detector {
 public:
  Config cfg;
  uint8_t zone[N];

  // Read-only outputs for display / logging
  Features f;
  Posture posture = P_NONE;
  State   state = S_MONITORING;
  Reason  alertReason = R_NONE;   // why the current/last alert was raised
  Reason  clearReason = R_NONE;   // why the last alert ended
  bool    alert = false;
  bool    alertIsCheck = false;       // true = gentle "are you okay?" check, not a confirmed fall
  uint32_t alertSince = 0;
  uint32_t eventCount = 0;        // increments on every fall alert
  bool    still = false;
  uint8_t personMask[N];          // 1 = pixel belongs to the tracked person
  int     aiClass = -1;           // what the AI sees (index into aiClassName), -1 = not used
  float   aiConf = 0;             // its smoothed probability

  static bool modelLoaded() { return FALL_HAVE_MODEL; }
  static const char* aiClassName(int k) {
#if FALL_HAVE_MODEL
    return (k >= 0 && k < pm::OUT) ? pm::CLASSES[k] : "";
#else
    (void)k; return "";
#endif
  }
  bool aiActive() const { return FALL_HAVE_MODEL && cfg.useML; }

  // Boot check: the C++ network must give the same answer as Python did.
  // Returns the largest difference (should be < 0.001), or -1 without a model.
  static float modelSelfTest() {
#if FALL_HAVE_MODEL
    float out[pm::OUT];
    mlForward(pm::TEST_IN, out);
    float e = 0;
    for (int k = 0; k < pm::OUT; k++) e = fmaxf(e, fabsf(out[k] - pm::TEST_OUT[k]));
    return e;
#else
    return -1;
#endif
  }

  Detector() { memset(zone, Z_NORMAL, sizeof(zone)); reset(); }

  void reset() {
    haveBg = false; haveFrame = false;
    memset(personMask, 0, sizeof(personMask));
    memset(prevPersonMask, 0, sizeof(prevPersonMask));
    f = Features();
    posture = P_NONE; candPosture = P_NONE; candSet = false;
    state = S_MONITORING; alert = false; alertReason = R_NONE; clearReason = R_NONE;
    histLen = 0; histHead = 0;
    trackAlive = false; trackMoved = false; trackPersonLike = false; originX = originY = 0; lastT = 0;
    memset(lastSeenMask, 0, sizeof(lastSeenMask)); lastSeenPixels = 0; chosenOverlap = 0;
    lastSeenSet = false; motionEma = 0; still = false; standHeight = 0;
    stillSet = uprightSet = floorSet = sitSet = false; alertIsCheck = false;
    mlHave = false; aiClass = -1; aiConf = 0;
    upArea = cfg.ceilUprightArea;
  }

  // Caregiver / dashboard / PIPER "I'm fine" -> end the alert
  uint16_t clear(uint32_t now, Reason why) {
    if (!alert && state == S_MONITORING) return 0;
    alert = false; state = S_MONITORING; clearReason = why;
    // Restart the floor/still timers so the same lie does not re-alert at once.
    // If the person stays down, long-lie / floor-too-long will alert again later.
    if (floorSet) floorSince = now;
    if (stillSet) stillSince = now;
    if (sitSet) sitSince = now;
    return EV_CLEARED;
  }

  // Process one frame (°C, row-major 32x24). Returns event bits.
  uint16_t update(const float* frame, uint32_t now) {
    uint16_t ev = 0;
    if (!haveBg) initBackground(frame);

    // 1) foreground + noise estimate ---------------------------------------
    float noiseSum = 0; int noiseN = 0;
    int fgCount = 0;
    for (int i = 0; i < N; i++) {
      fg[i] = (zone[i] != Z_IGNORE) && (frame[i] - bg[i] > cfg.fgDelta);
      fgCount += fg[i];
    }
    // Most of the image is "warm": the whole room / sensor warmed up (normal in
    // the first minutes after power-on). Re-learn the background fast instead
    // of calling the whole room a person.
    roomShift = fgCount > (int)(cfg.maxBlobFrac * N);
    if (roomShift) {
      // shift the whole background by the typical change (the median ignores
      // the person, who is only a small part of the image), then look again
      for (int i = 0; i < N; i++) scratch[i] = frame[i] - bg[i];
      float shift = median(scratch, N);
      fgCount = 0;
      for (int i = 0; i < N; i++) {
        bg[i] += shift;
        fg[i] = (zone[i] != Z_IGNORE) && (frame[i] - bg[i] > cfg.fgDelta);
        fgCount += fg[i];
      }
      roomShift = fgCount > (int)(cfg.maxBlobFrac * N);   // still? then learn fast below
    }

    // 2) blobs ---------------------------------------------------------------
    int nBlobs = labelBlobs();
    int chosen = choosePerson(nBlobs);

    memset(personMask, 0, sizeof(personMask));
    if (chosen >= 0) {
      int bx1 = blobX1[chosen] - cfg.mergeGap, bx2 = blobX2[chosen] + cfg.mergeGap;
      int by1 = blobY1[chosen] - cfg.mergeGap, by2 = blobY2[chosen] + cfg.mergeGap;
      for (int b = 0; b < nBlobs; b++) {
        bool join = (b == chosen) ||
                    (blobX2[b] >= bx1 && blobX1[b] <= bx2 && blobY2[b] >= by1 && blobY1[b] <= by2);
        if (!join) continue;
        for (int i = 0; i < N; i++) if (label[i] == b + 1) personMask[i] = 1;
      }
    }

    // motion: mean |frame change| on body (now or last frame) minus mean change on background
    float bodySum = 0; int bodyN = 0;
    if (haveFrame) {
      for (int i = 0; i < N; i++) {
        if (zone[i] == Z_IGNORE) continue;
        float d = fabsf(frame[i] - prev[i]);
        if (personMask[i] || prevPersonMask[i]) { bodySum += d; bodyN++; }
        else if (!fg[i]) { noiseSum += d; noiseN++; }
      }
    }
    float noise = noiseN ? noiseSum / noiseN : 0;
    float rawMotion = bodyN ? (bodySum / bodyN - noise) : 0;
    if (rawMotion < 0) rawMotion = 0;

    // 3) background update ---------------------------------------------------
    updateBackground(frame);

    // 4) features ------------------------------------------------------------
    Features nf;
    nf.noise = noise;
    nf.background = bgMedian;
    bool present = computeFeatures(nf);
    if (present) runModel(frame, now); else { mlHave = false; aiClass = -1; aiConf = 0; }

    // Is this the same object we were following? A blob that doesn't overlap
    // where the person was last seen, or is suddenly a third of the size
    // (person walked off, leaving a warm seat or a pet behind), is a new track.
    bool switched = present && trackAlive &&
                    (chosenOverlap == 0 || nf.pixels < 0.35f * (float)lastSeenPixels);

    if (present) {
      if (!trackAlive || switched) {   // new track
        if (!trackAlive) ev |= EV_PERSON_IN;
        trackAlive = true; trackMoved = false; trackPersonLike = false;
        standHeight = 0;
        f = nf; f.motion = 0; motionEma = 0;
        originX = nf.cx; originY = nf.cy;
        histLen = 0;
      } else {
        float a = smoothK(now, cfg.featureTauMs);
        f.present = true; f.pixels = nf.pixels;
        f.cx = lerp(f.cx, nf.cx, a);         f.cy = lerp(f.cy, nf.cy, a);
        f.top = lerp(f.top, nf.top, a);      f.bottom = lerp(f.bottom, nf.bottom, a);
        f.height = lerp(f.height, nf.height, a); f.width = lerp(f.width, nf.width, a);
        f.elong = lerp(f.elong, nf.elong, a);
        f.angleDeg = nf.angleDeg;
        f.ratio = f.width > 0.01f ? f.height / f.width : 0;
        f.floorFrac = lerp(f.floorFrac, nf.floorFrac, a);
        f.restFrac = lerp(f.restFrac, nf.restFrac, a);
        f.bx1 = nf.bx1; f.by1 = nf.by1; f.bx2 = nf.bx2; f.by2 = nf.by2;
        f.noise = nf.noise; f.background = nf.background;
      }
      // net movement since the track appeared (noise jitter does not add up)
      if (!trackMoved) {
        float mx = f.cx - originX, my = f.cy - originY;
        if (sqrtf(mx * mx + my * my) >= cfg.moveToTrack) trackMoved = true;
      }
      motionEma = lerp(motionEma, rawMotion, smoothK(now, cfg.motionTauMs));
      f.motion = motionEma;
      lastSeen = now; lastSeenSet = true;
      memcpy(lastSeenMask, personMask, sizeof(lastSeenMask));
      lastSeenPixels = nf.pixels;
      pushHistory(now);
    } else {
      f.present = false;
      f.noise = nf.noise; f.background = nf.background;
      if (trackAlive && lastSeenSet && (now - lastSeen) >= cfg.missingMs) {
        trackAlive = false;
        ev |= EV_PERSON_OUT;
        histLen = 0;
        f = Features(); f.noise = nf.noise; f.background = nf.background;
      }
    }

    // stillness
    bool nowStill = trackAlive && (motionEma < cfg.stillMotion);
    if (nowStill && !stillSet) { stillSet = true; stillSince = now; }
    if (!nowStill) stillSet = false;
    still = nowStill;

    // 5) posture with hold time ----------------------------------------------
    Posture raw = trackAlive ? (present ? classify() : posture) : P_NONE;
    // Only something that has looked like a person (standing, or in bed) can
    // raise a long-lie alert — a cat or a warm bag on the floor never has.
    if (present && (raw == P_UPRIGHT || raw == P_REST)) trackPersonLike = true;
    if (raw == P_NONE || posture == P_NONE) {
      posture = raw; candSet = false;
    } else if (raw != posture) {
      if (!candSet || candPosture != raw) { candPosture = raw; candSince = now; candSet = true; }
      else if (now - candSince >= cfg.postureHoldMs) { posture = raw; candSet = false; }
    } else {
      candSet = false;
    }

    // remember how tall this person is when standing (follows them as they
    // walk nearer/further, freezes as soon as they are not upright)
    // (raw must be upright too, so the first moments of a fall or of sitting
    //  down do not drag the remembered standing height down)
    if (present && posture == P_UPRIGHT && raw == P_UPRIGHT && f.ratio >= cfg.uprightRatio) {
      standHeight = (standHeight <= 0) ? f.height : lerp(standHeight, f.height, smoothK(now, 1000));
    }

    // ceiling: learn upright area while walking about
    if (cfg.mount == MOUNT_CEILING && present && posture == P_UPRIGHT && !nowStill) {
      upArea = lerp(upArea, (float)f.pixels, 0.05f);
    }

    // timers for upright / floor
    if (posture == P_UPRIGHT) { if (!uprightSet) { uprightSet = true; uprightSince = now; } }
    else uprightSet = false;
    if (posture == P_FLOOR) { if (!floorSet) { floorSet = true; floorSince = now; } }
    else floorSet = false;
    bool sitting = trackAlive && posture == P_LOW && sittingOnFloor();
    if (sitting) { if (!sitSet) { sitSet = true; sitSince = now; } }
    else sitSet = false;

    // 6) state machine ---------------------------------------------------------
    bool descent = present && detectDescent(now);
    switch (state) {
      case S_MONITORING:
        if (descent) {
          state = S_DESCENT; stateSince = now; ev |= EV_DESCENT;
        } else if (floorSet && trackMoved && trackPersonLike) {
          if (stillSet && (now - stillSince) >= cfg.longLieMs && (now - floorSince) >= cfg.longLieMs)
            ev |= raise(now, R_LONG_LIE);
          else if (cfg.floorMaxMs && (now - floorSince) >= cfg.floorMaxMs)
            ev |= raise(now, R_FLOOR_TOO_LONG);
        } else if (sitSet && trackMoved && trackPersonLike && cfg.sitMaxMs &&
                   (now - sitSince) >= cfg.sitMaxMs) {
          ev |= raise(now, R_SIT_TOO_LONG, true);
        }
        break;

      case S_DESCENT:
        // SIMPLE RULE 1: a sudden drop from standing is a FALL, whatever
        // position they end up in - unless they are standing again (near-fall)
        // or landed on a bed / sofa zone when dropConfirmMs is up.
        if (posture == P_REST) {
          state = S_MONITORING;
          ev |= EV_DROP_IGNORED;
        } else if ((now - stateSince) >= cfg.dropConfirmMs) {
          if (trackAlive && posture == P_UPRIGHT) { state = S_MONITORING; ev |= EV_STUMBLE; }
          else ev |= raise(now, R_SUDDEN_DROP);
        }
        break;

      case S_ON_FLOOR:
        if (!trackAlive) {
          if (lastSeenSet && (now - lastSeen) >= cfg.lostConfirmMs) ev |= raise(now, R_LOST_ON_FLOOR);
        } else if (uprightSet && (now - uprightSince) >= cfg.recoverMs) {
          state = S_MONITORING; ev |= EV_STUMBLE;   // got up by themselves: near-fall
        } else if (posture == P_REST) {
          state = S_MONITORING;
        } else if (stillSet && (now - stillSince) >= cfg.stillConfirmMs &&
                   (now - stateSince) >= cfg.stillConfirmMs / 2) {
          ev |= raise(now, R_DESCENT_STILL);
        } else if ((now - stateSince) >= cfg.floorConfirmMs) {
          ev |= raise(now, R_DESCENT_FLOOR);
        }
        break;

      case S_SAT_DOWN:
        if (posture == P_FLOOR) {
          if ((now - stateSince) <= cfg.sitToLieMs) {
            // passed through sitting on the way down: it is the same fall
            state = S_ON_FLOOR; stateSince = now; ev |= EV_ON_FLOOR;
          } else {
            // sat for a while, THEN lay down: lying down on purpose looks like
            // this. The long-lie rule still alerts if they stay down and still.
            state = S_MONITORING;
          }
        } else if (!trackAlive) {
          if (lastSeenSet && (now - lastSeen) >= cfg.lostConfirmMs) ev |= raise(now, R_LOST_ON_FLOOR, true);
        } else if (uprightSet && (now - uprightSince) >= cfg.recoverMs) {
          state = S_MONITORING; ev |= EV_STUMBLE;       // got up by themselves
        } else if (posture == P_REST) {
          state = S_MONITORING;
        } else if (stillSet && (now - stillSince) >= cfg.sitStillMs &&
                   (now - stateSince) >= cfg.sitStillMs / 2) {
          ev |= raise(now, R_SIT_STILL, true);
        } else if ((now - stateSince) >= cfg.sitNotUpMs) {
          ev |= raise(now, R_SIT_NOT_UP, true);
        }
        break;

      case S_FALL_ALERT:
        // Latched. Only ends when the person is clearly upright again, or by clear().
        if (trackAlive && uprightSet && (now - uprightSince) >= cfg.recoverMs) {
          alert = false; state = S_MONITORING; clearReason = R_CLEAR_RECOVERED;
          ev |= EV_RECOVERED;
        }
        break;
    }

    // keep frame for next motion estimate
    lastT = now;
    memcpy(prev, frame, sizeof(prev));
    memcpy(prevPersonMask, personMask, sizeof(prevPersonMask));
    haveFrame = true;
    return ev;
  }

  const float* backgroundPtr() const { return bg; }

  // Body height now / height when last standing (-1 = not known yet).
  float heightVsStanding() const {
    return (trackAlive && f.present && standHeight > 0.5f) ? f.height / standHeight : -1.0f;
  }

 private:
  // background
  float bg[N];
  float prev[N];
  float bgMedian = 25.0f;
  bool  haveBg = false, haveFrame = false;
  uint8_t fg[N];
  uint8_t prevPersonMask[N];
  uint8_t protect[N];
  float   scratch[N];
  bool    roomShift = false;

  // blobs
  static const int MAXB = 32;
  uint8_t label[N];                // 0 = none, else blob index + 1
  int16_t stackBuf[N];
  int blobSize[MAXB], blobX1[MAXB], blobX2[MAXB], blobY1[MAXB], blobY2[MAXB];

  // track
  bool  trackAlive = false, trackMoved = false, trackPersonLike = false;
  uint8_t lastSeenMask[N];       // where the tracked person was last seen (identity)
  int   lastSeenPixels = 0;
  int   chosenOverlap = 0;
  float originX = 0, originY = 0;
  uint32_t lastT = 0;
  uint32_t lastSeen = 0; bool lastSeenSet = false;
  float motionEma = 0;
  float upArea = 12.0f;
  float standHeight = 0;         // body height while last seen standing (rows)

  // posture/timers
  Posture candPosture = P_NONE; uint32_t candSince = 0; bool candSet = false;
  uint32_t stateSince = 0;
  uint32_t stillSince = 0;   bool stillSet = false;
  uint32_t uprightSince = 0; bool uprightSet = false;
  uint32_t floorSince = 0;   bool floorSet = false;
  uint32_t sitSince = 0;     bool sitSet = false;

  // sitting ON THE FLOOR (not on a chair): low, partly on floor pixels, and
  // clearly shorter than when standing (if the standing height is known)
  bool sittingOnFloor() const {
    if (!f.present) return false;
#if FALL_HAVE_MODEL
    // AI on: it already told sitting from standing / lying, and a chair or sofa
    // should be painted as a Bed/sofa zone. Only check the body reaches the floor.
    if (cfg.useML && mlHave && aiClass >= 0 && !strcmp(pm::CLASSES[aiClass], "sitting"))
      return f.floorFrac >= cfg.sitFloorFracAI;
#endif
    if (f.floorFrac < cfg.sitFloorFrac) return false;
    if (cfg.sitHeightFrac < 1.0f && standHeight > 0.5f && f.height > cfg.sitHeightFrac * standHeight)
      return false;
    return true;
  }

  // history for descent detection (time-based window)
  struct Hist { uint32_t t; float top, bottom, height; int pixels; uint8_t upright; };
  static const int HMAX = 64;
  Hist hist[HMAX];
  int histLen = 0, histHead = 0;

  static float lerp(float a, float b, float t) { return a + (b - a) * t; }

  // Exponential smoothing factor for the time since the last frame, so the
  // same time constant gives the same behaviour at 4 fps or 16 fps.
  float smoothK(uint32_t now, uint32_t tauMs) const {
    if (tauMs == 0 || !haveFrame) return 1.0f;
    float dt = (float)(now - lastT);
    if (dt <= 0) return 1.0f;
    return 1.0f - expf(-dt / (float)tauMs);
  }

  uint16_t raise(uint32_t now, Reason r, bool isCheck = false) {
    state = S_FALL_ALERT; alert = true; alertReason = r; alertSince = now; alertIsCheck = isCheck;
    clearReason = R_NONE; eventCount++;
    return EV_FALL;
  }

  void initBackground(const float* frame) {
    // start from the frame median everywhere; empty pixels converge to their
    // true value within a few seconds, the person is never learned in.
    memcpy(scratch, frame, sizeof(scratch));
    bgMedian = median(scratch, N);
    for (int i = 0; i < N; i++) bg[i] = bgMedian;
    haveBg = true;
  }

  static float median(float* a, int n) {
    // nth_element-style quickselect (no <algorithm> on purpose)
    int k = n / 2, lo = 0, hi = n - 1;
    while (lo < hi) {
      float pivot = a[(lo + hi) / 2];
      int i = lo, j = hi;
      while (i <= j) {
        while (a[i] < pivot) i++;
        while (a[j] > pivot) j--;
        if (i <= j) { float t = a[i]; a[i] = a[j]; a[j] = t; i++; j--; }
      }
      if (k <= j) hi = j; else if (k >= i) lo = i; else break;
    }
    return a[k];
  }

  void updateBackground(const float* frame) {
    // protect the person (dilated by 1 px) from being learned into the background
    memset(protect, 0, sizeof(protect));
    for (int y = 0; y < H; y++)
      for (int x = 0; x < W; x++) {
        if (!personMask[y * W + x]) continue;
        for (int dy = -1; dy <= 1; dy++)
          for (int dx = -1; dx <= 1; dx++) {
            int xx = x + dx, yy = y + dy;
            if (xx >= 0 && xx < W && yy >= 0 && yy < H) protect[yy * W + xx] = 1;
          }
      }
    bool personStatic = trackAlive && !trackMoved;   // e.g. a radiator picked up as "person"
    for (int i = 0; i < N; i++) {
      if (protect[i]) {
        if (personStatic) bg[i] += cfg.staticAlpha * (frame[i] - bg[i]);
      } else if (fg[i] && !roomShift) {
        bg[i] += cfg.staticAlpha * (frame[i] - bg[i]);   // other warm blobs: absorb slowly
      } else {
        bg[i] += cfg.bgAlpha * (frame[i] - bg[i]);       // empty: follow the room
      }
    }
    // display value: median of background
    memcpy(scratch, bg, sizeof(scratch));
    bgMedian = median(scratch, N);
  }

  int labelBlobs() {
    memset(label, 0, sizeof(label));
    int nb = 0;
    for (int s = 0; s < N; s++) {
      if (!fg[s] || label[s]) continue;
      if (nb >= MAXB) break;
      int id = nb + 1, sp = 0, size = 0;
      int x1 = W, x2 = -1, y1 = H, y2 = -1;
      stackBuf[sp++] = (int16_t)s; label[s] = (uint8_t)id;
      while (sp) {
        int p = stackBuf[--sp];
        int px = p % W, py = p / W;
        size++;
        if (px < x1) x1 = px;
        if (px > x2) x2 = px;
        if (py < y1) y1 = py;
        if (py > y2) y2 = py;
        for (int dy = -1; dy <= 1; dy++)
          for (int dx = -1; dx <= 1; dx++) {
            int xx = px + dx, yy = py + dy;
            if (xx < 0 || xx >= W || yy < 0 || yy >= H) continue;
            int q = yy * W + xx;
            if (fg[q] && !label[q]) { label[q] = (uint8_t)id; stackBuf[sp++] = (int16_t)q; }
          }
      }
      blobSize[nb] = size; blobX1[nb] = x1; blobX2[nb] = x2; blobY1[nb] = y1; blobY2[nb] = y2;
      nb++;
    }
    return nb;
  }

  int choosePerson(int nb) {
    // Following a person who has moved: keep the blob that overlaps where they
    // were last seen. Otherwise (nobody yet, or only a static warm thing so far):
    // take the largest blob, so a radiator can't hide someone walking in.
    bool sticky = trackAlive && trackMoved;
    int best = -1, bestOverlap = -1, bestSize = 0;
    for (int b = 0; b < nb; b++) {
      if (blobSize[b] < cfg.minBlobPixels) continue;
      if (blobSize[b] > (int)(cfg.maxBlobFrac * N)) continue;   // room, not a person
      int overlap = 0;
      for (int i = 0; i < N; i++) if (label[i] == b + 1 && lastSeenMask[i]) overlap++;
      bool better = sticky ? (overlap > bestOverlap || (overlap == bestOverlap && blobSize[b] > bestSize))
                           : (blobSize[b] > bestSize);
      if (better) { best = b; bestOverlap = overlap; bestSize = blobSize[b]; }
    }
    chosenOverlap = best >= 0 ? bestOverlap : 0;
    return best;
  }

  bool computeFeatures(Features& o) {
    int n = 0, nFloor = 0, nRest = 0;
    double sx = 0, sy = 0;
    int x1 = W, x2 = -1, y1 = H, y2 = -1;
    for (int y = 0; y < H; y++)
      for (int x = 0; x < W; x++) {
        int i = y * W + x;
        if (!personMask[i]) continue;
        n++; sx += x; sy += y;
        if (zone[i] == Z_FLOOR) nFloor++;
        else if (zone[i] == Z_REST) nRest++;
        if (x < x1) x1 = x;
        if (x > x2) x2 = x;
        if (y < y1) y1 = y;
        if (y > y2) y2 = y;
      }
    if (n < cfg.minBlobPixels) { o.present = false; return false; }
    double mx = sx / n, my = sy / n;
    double cxx = 0, cyy = 0, cxy = 0;
    for (int y = 0; y < H; y++)
      for (int x = 0; x < W; x++) {
        if (!personMask[y * W + x]) continue;
        double dx = x - mx, dy = y - my;
        cxx += dx * dx; cyy += dy * dy; cxy += dx * dy;
      }
    // +1/12 = variance of a 1-pixel-wide cell, keeps thin blobs from collapsing to 0
    cxx = cxx / n + 1.0 / 12; cyy = cyy / n + 1.0 / 12; cxy /= n;
    double tr = cxx + cyy, det = cxx * cyy - cxy * cxy;
    double disc = sqrt(fmax(0.0, tr * tr / 4 - det));
    double l1 = tr / 2 + disc, l2 = fmax(1e-6, tr / 2 - disc);
    // For a uniform bar of length L, std = L/sqrt(12): extent = sqrt(12)*std ≈ 3.46*std
    const double K = 3.4641;
    double sdy = sqrt(cyy), sdx = sqrt(cxx);
    o.present = true;
    o.pixels = n;
    o.cx = (float)mx; o.cy = (float)my;
    o.height = (float)(K * sdy); o.width = (float)(K * sdx);
    o.top = (float)(my - K / 2 * sdy); o.bottom = (float)(my + K / 2 * sdy);
    o.ratio = o.width > 0.01f ? o.height / o.width : 0;
    o.elong = (float)sqrt(l1 / l2);
    o.angleDeg = (float)(fabs(0.5 * atan2(2 * cxy, cxx - cyy)) * 180.0 / PI_D);
    o.floorFrac = (float)nFloor / n;
    o.restFrac = (float)nRest / n;
    o.bx1 = x1; o.bx2 = x2; o.by1 = y1; o.by2 = y2;
    return true;
  }

  Posture classify() const {
    if (f.restFrac >= cfg.restFracMin) return P_REST;     // bed / sofa zone always wins
#if FALL_HAVE_MODEL
    if (cfg.useML && mlHave && aiClass >= 0) {
      const char* c = pm::CLASSES[aiClass];
      // Sanity check: a clearly wide, flat body is never "standing",
      // whatever the AI says - then the rules decide.
      if (!strcmp(c, "standing")) return f.ratio >= cfg.aiStandMinRatio ? P_UPRIGHT : classifyRules();
      if (!strcmp(c, "sitting"))  return P_LOW;
      if (!strcmp(c, "fallen"))   return P_FLOOR;
      // "empty" while a blob is present (pet, warm seat...): use the rules
    }
#endif
    return classifyRules();
  }

  Posture classifyRules() const {
    if (cfg.mount == MOUNT_CEILING) {
      bool lying = (f.elong >= cfg.ceilLyingElong) ||
                   (upArea > 0 && f.pixels >= cfg.ceilLyingArea * upArea);
      if (lying && f.floorFrac >= cfg.floorFracMin) return P_FLOOR;
      return lying ? P_LOW : P_UPRIGHT;
    }
    // Wall mount: a body lying on the floor only covers floor pixels;
    // a standing body also covers the wall behind it.
    bool onFloor = f.floorFrac >= cfg.floorFracMin &&
                   (f.ratio < cfg.uprightRatio || f.floorFrac >= cfg.floorFracSure);
    // Sitting on the floor: on floor pixels, but still too tall to be lying down.
    if (onFloor) {
      if (cfg.lyingHeightFrac < 1.0f && standHeight > 0.5f) {
        if (f.height > cfg.lyingHeightFrac * standHeight) onFloor = false;
      } else if (cfg.lyingRatioMax > 0.0f && f.ratio > cfg.lyingRatioMax) {
        onFloor = false;   // standing height unknown: use body shape instead
      }
    }
    if (onFloor) return P_FLOOR;
    if (f.ratio >= cfg.uprightRatio) return P_UPRIGHT;
    return P_LOW;
  }

  // ---- AI posture model ---------------------------------------------------
#if FALL_HAVE_MODEL
  float mlProb[pm::OUT];
#endif
  bool  mlHave = false;

  // Same as preprocess() in tools/ml_train.py: the detector's own BODY MASK
  // (the white "Body mask" on the dashboard), 2x2 averaged -> 16x12 = 192.
  // It ignores warm objects (it learns the empty room) and does not depend on
  // the room temperature. ml_collect.py records this same mask.
 public:
  static void maskToInput(const uint8_t* mask, float* in) {
    for (int cy = 0; cy < H / 2; cy++)
      for (int cx = 0; cx < W / 2; cx++) {
        int s = mask[(cy * 2) * W + cx * 2] + mask[(cy * 2) * W + cx * 2 + 1] +
                mask[(cy * 2 + 1) * W + cx * 2] + mask[(cy * 2 + 1) * W + cx * 2 + 1];
        in[cy * (W / 2) + cx] = s * 0.25f;
      }
  }
 private:

#if FALL_HAVE_MODEL
  // Dense ReLU layers, softmax output - same as sklearn's MLPClassifier.
  static void mlForward(const float* in, float* out) {
    static const int MAXW = 256;
    float a[MAXW], b[MAXW];
    int n = pm::SIZES[0];
    for (int i = 0; i < n; i++) a[i] = in[i];
    for (int l = 0; l < pm::LAYERS; l++) {
      int m = pm::SIZES[l + 1];
      const float* Wl = pm::WS[l];
      for (int j = 0; j < m; j++) {
        float z = pm::BS[l][j];
        for (int i = 0; i < n; i++) z += a[i] * Wl[i * m + j];
        b[j] = (l < pm::LAYERS - 1) ? (z > 0 ? z : 0) : z;
      }
      for (int j = 0; j < m; j++) a[j] = b[j];
      n = m;
    }
    float mx = a[0];
    for (int j = 1; j < n; j++) mx = fmaxf(mx, a[j]);
    float sum = 0;
    for (int j = 0; j < n; j++) { out[j] = expf(a[j] - mx); sum += out[j]; }
    for (int j = 0; j < n; j++) out[j] /= sum;
  }
#endif

  void runModel(const float* frame, uint32_t now) {
#if FALL_HAVE_MODEL
    if (!cfg.useML) { aiClass = -1; return; }
    float in[N / 4], p[pm::OUT];
    (void)frame;
    maskToInput(personMask, in);
    mlForward(in, p);
    float k = mlHave ? smoothK(now, cfg.mlTauMs) : 1.0f;
    int best = 0;
    for (int j = 0; j < pm::OUT; j++) {
      mlProb[j] = lerp(mlHave ? mlProb[j] : p[j], p[j], k);
      if (mlProb[j] > mlProb[best]) best = j;
    }
    mlHave = true; aiClass = best; aiConf = mlProb[best];
#else
    (void)frame; (void)now;
#endif
  }

  void pushHistory(uint32_t now) {
    Hist& h = hist[histHead];
    h.t = now; h.top = f.top; h.bottom = f.bottom; h.height = f.height; h.pixels = f.pixels;
    h.upright = (posture == P_UPRIGHT);
    histHead = (histHead + 1) % HMAX;
    if (histLen < HMAX) histLen++;
  }

  bool detectDescent(uint32_t now) const {
    if (histLen < 2) return false;
    const Hist& cur = hist[(histHead - 1 + HMAX) % HMAX];
    for (int k = 1; k < histLen; k++) {
      const Hist& h = hist[(histHead - 1 - k + 2 * HMAX) % HMAX];
      if (now - h.t > cfg.descentWindowMs) break;
      if (cfg.mount == MOUNT_CEILING) {
        if (h.pixels > 0 && cur.pixels >= cfg.ceilAreaGrowth * h.pixels) return true;
        continue;
      }
      // A fall starts from STANDING. Sitting -> lying down, or leaning back
      // while sitting, is not a drop (the long-lie rule covers staying down).
      if (!h.upright) continue;
      float drop = cur.top - h.top;               // +ve = top moved down
      if (drop < cfg.descentMinRows) continue;
      if (h.height <= 0.5f) continue;
      if (drop < cfg.descentMinFrac * h.height) continue;
      if (cur.height > cfg.descentShrink * h.height) continue;
      if (h.bottom - cur.bottom > cfg.bottomRiseMax) continue;   // feet moved up: walking away
      return true;
    }
    return false;
  }
};

inline const char* postureName(Posture p) {
  switch (p) { case P_UPRIGHT: return "upright"; case P_LOW: return "low";
               case P_FLOOR: return "floor"; case P_REST: return "rest"; default: return "none"; }
}
inline const char* stateName(State s) {
  switch (s) { case S_DESCENT: return "DESCENT"; case S_ON_FLOOR: return "ON_FLOOR";
               case S_FALL_ALERT: return "FALL_ALERT"; case S_SAT_DOWN: return "SAT_DOWN"; default: return "MONITORING"; }
}
inline const char* reasonName(Reason r) {
  switch (r) {
    case R_DESCENT_STILL: return "descent_then_still";
    case R_DESCENT_FLOOR: return "descent_then_on_floor";
    case R_LONG_LIE: return "long_lie";
    case R_FLOOR_TOO_LONG: return "floor_too_long";
    case R_LOST_ON_FLOOR: return "lost_from_view_on_floor";
    case R_SIT_NOT_UP: return "sat_after_drop_not_up";
    case R_SIT_STILL: return "sat_after_drop_still";
    case R_SIT_TOO_LONG: return "sitting_on_floor_too_long";
    case R_SUDDEN_DROP: return "sudden_drop";
    case R_CLEAR_RECOVERED: return "recovered";
    case R_CLEAR_MANUAL: return "manual";
    case R_CLEAR_USER_OK: return "user_ok";
    default: return "none";
  }
}

}  // namespace fall
