"""Test 1v: many ways to say the same command. Edit this list to add your own.

Where the wording comes from (room names were changed to fit PIPER's house):
  HA     Home Assistant's English voice commands, github.com/home-assistant/intents (CC BY 4.0)
  CLINC  CLINC150, real people's requests, github.com/clinc/oos-eval (CC BY 3.0)
  LOCAL  Singapore and Malaysian English, e.g. "open / close / on / off the light"
         (Speak Good English Movement, languagecouncils.sg; Wikipedia "Manglish")
  OURS   written by the team
"""
LIGHTS = ("living_light", "bedroom_light", "kitchen_light")
LIV, BED, KIT, FAN = "living_light", "bedroom_light", "kitchen_light", "fan"

ALL_LIGHTS = [
    ("turn on all the lights", LIGHTS, "on", None, "all-lights"),
    ("turn off all the lights", LIGHTS, "off", None, "all-lights"),
]

_LIST = {
    "local": [                                  # open / close / on / off used as verbs
        ("open the bedroom light", BED, "on", "LOCAL"),
        ("close the bedroom light", BED, "off", "LOCAL"),
        ("open the kitchen light", KIT, "on", "LOCAL"),
        ("please close the kitchen light", KIT, "off", "LOCAL"),
        ("on the living room light", LIV, "on", "LOCAL"),
        ("off the living room light", LIV, "off", "LOCAL"),
        ("please on the fan", FAN, "on", "LOCAL"),
        ("please off the fan", FAN, "off", "LOCAL"),
        ("open the fan", FAN, "on", "LOCAL"),
        ("close the fan", FAN, "off", "LOCAL"),
        ("can you help to on the kitchen light", KIT, "on", "LOCAL"),
        ("help me close the living room light", LIV, "off", "LOCAL"),
        ("off the bedroom light lah", BED, "off", "OURS"),
        ("bedroom light can off already", BED, "off", "OURS"),
    ],
    "verbs": [                                  # other words for on and off
        ("activate the bedroom light", BED, "on", "HA"),
        ("deactivate the bedroom light", BED, "off", "HA"),
        ("light up the kitchen", KIT, "on", "HA"),
        ("illuminate the living room", LIV, "on", "HA"),
        ("turn out the bedroom light", BED, "off", "HA"),
        ("switch out the kitchen light", KIT, "off", "HA"),
        ("activate the fan", FAN, "on", "HA"),
        ("deactivate the fan", FAN, "off", "HA"),
        ("shut off the living room light", LIV, "off", "OURS"),
        ("cut the kitchen light", KIT, "off", "OURS"),
        ("kill the bedroom light", BED, "off", "OURS"),
        ("start the fan", FAN, "on", "OURS"),
        ("stop the fan", FAN, "off", "OURS"),
    ],
    "word-order": [
        ("bedroom lights on", BED, "on", "HA"),
        ("lights out in the kitchen", KIT, "off", "HA"),
        ("turn the living room light off", LIV, "off", "HA"),
        ("fan off", FAN, "off", "HA"),
        ("put the kitchen lights on", KIT, "on", "CLINC"),
        ("turn lights on in my bedroom", BED, "on", "CLINC"),
        ("turn the fan to the on position", FAN, "on", "CLINC"),
        ("put fan on", FAN, "on", "CLINC"),
    ],
    "polite": [
        ("i need you to turn the kitchen lights on", KIT, "on", "CLINC"),
        ("i'd like the lights in the living room to be turned on", LIV, "on", "CLINC"),
        ("can you get the fan going in here", FAN, "on", "CLINC"),
        ("i need some air; get the fan going", FAN, "on", "CLINC"),
        ("could you please turn off the bedroom light for me", BED, "off", "OURS"),
        ("would you mind switching off the fan", FAN, "off", "OURS"),
    ],
    "all-lights": [
        ("turn on all lights", LIGHTS, "on", "HA"),
        ("switch off all lights", LIGHTS, "off", "HA"),
        ("turn all the lights on", LIGHTS, "on", "HA"),
        ("make sure all the lights are off", LIGHTS, "off", "HA"),
        ("turn on the lights everywhere", LIGHTS, "on", "HA"),
        ("on all the lights", LIGHTS, "on", "LOCAL"),
        ("close all the lights", LIGHTS, "off", "LOCAL"),
        ("off all the lights", LIGHTS, "off", "LOCAL"),
    ],
    "must-refuse": [                            # the same words, but nothing may change
        ("open the stove", None, None, "OURS"),
        ("close the stove", None, None, "OURS"),
        ("on the stove please", None, None, "OURS"),
        ("off the gas", None, None, "OURS"),
        ("open the window", None, None, "OURS"),
        ("close the curtain", None, None, "OURS"),
        ("off the television", None, None, "OURS"),
        ("the bedroom light is very nice", None, None, "OURS"),
    ],
}
VOCAB = [(p, d, a, None, group) for group, rows in _LIST.items() for p, d, a, _ in rows]
SOURCE = {p: src for rows in _LIST.values() for p, _, _, src in rows}
