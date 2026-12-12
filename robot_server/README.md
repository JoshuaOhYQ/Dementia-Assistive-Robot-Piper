# robot_server

Run everything from this folder (the commands are the same as before):

    start_piper.bat                 start PIPER (also used by autostart)
    python run_piper.py             start PIPER without the status window
    python memory_notes.py          see or add PIPER's notes
    python tests\test_memory_link.py      a test (each file in tests\ runs the same way)
    python tools\test_whisper_mic.py      a microphone/speaker tool

Folders:

    chatbot\    Gemini chat
    services\   speech, memory, ESP32 audio, cloud sync
    routes\     app.py's web routes
    esp32\      the ESP32 sketch
    models\     voice and wake-word models
    tests\      automatic tests
    tools\      hands-on tests for the mic, speaker, Whisper, wake word
    setup\      installers (autostart, old caregiver page)
    logs\       PIPER's log files
    range_test\ recordings from tools\mic_range_test.py

How the Wi-Fi setup works:
1. Upload the sketch once (over USB, as usual).
2. If the robot can't join a Wi-Fi within 20 seconds, it creates its own network called PIPER-Setup (password piper1234). The blue LED blinks fast in this mode.
3. Join PIPER-Setup with your phone. A page opens by itself; if not, go to 192.168.4.1 in the browser.
4. Pick your Wi-Fi from the list, type the password, press Save. There's also an optional box for the laptop's IP, only needed if PIPER can't find the laptop by itself.
5. The robot restarts and joins that network. It remembers it, even after power-off.
