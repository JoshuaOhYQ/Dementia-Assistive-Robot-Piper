# PIPER tests

This branch (`testing`) is a copy of `main` plus this folder. The robot's own code is not changed.
Test numbers match the test plan.

## Set up (once)

1. Open PowerShell and type:

   ```
   cd $HOME
   git clone --depth 1 -b testing https://github.com/JoshuaOhYQ/Dementia-Assistive-Robot-Piper.git Piper-Testing
   ```

2. Open the `Piper-Testing\testing` folder and double-click `setup.bat`.

## Run

Close the normal PIPER windows (`server.py` and `run_piper.py`) first. Double-click `run_tests.bat` and choose a number.

| Order | Choose | Test | Needs | Passes when |
|---|---|---|---|---|
| 1 | 0 | Automatic checks | Broker on (choose `b`), house board off | Every check passes |
| 2 | 6 | Remembering 10 facts | Internet | PIPER says the fact |
| 3 | 7 | Changing 10 facts, 3 pairs to keep | Internet | New fact is said, not the old one |
| 4 | 8 | 10 caregiver changes | Internet | New schedule is said at once |
| 5 | 9 | 15 things never told | Internet | PIPER says it does not know |
| 6 | 1 | 22 commands, 3 rounds | House board | The right light, fan or stove action happens |
| 7 | 1b | The same without Gemini, to compare | House board | The same |
| 8 | 3 | Stove left on, person returns | House board | Warning at 30 s, off at 60 s |
| 9 | 4 | Board unplugged | House board | PIPER says it could not do it |
| 10 | 5 | 100 orders in a row | House board | Every order is confirmed |
| 11 | 2 | Speed of 30 commands | House board | Time is measured |

Before the house board tests: join the hotspot, switch on the board, then choose `b` to start the broker.

After each answer the script says PASS or FAIL. Press Enter if you agree, or `n` to change it and say why.

## Results

Each run makes a new folder in `testing\results`:

- `report.html`: tables and percentages, ready for the report
- `trials.csv`: every trial, opens in Excel

Results stay on the laptop and are not uploaded to GitHub.

## Good to know

- The tests use a new, empty database. The real memory and the caregiver website are not touched.
- Test 8 writes changes straight into the schedule table. Test the website itself by hand.
- Memory tests type to PIPER, so they do not measure speech recognition.
- Do not merge this branch into `main`.
