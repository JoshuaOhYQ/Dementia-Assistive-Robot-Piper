# SQL memory — practice files

`diary.py` and `try_diary.py` here are the first practice version of PIPER's
SQLite diary (`diary_practice.db`). They are kept as a learning record and are
**not** used by the robot.

The versions PIPER actually runs are in `piper-smart-home/backend/`:

| File | What it stores |
|---|---|
| `diary.py` | what **happened**: devices, medicine, stove alerts, visitors (`events` table) |
| `memory.py` | what was **said**: the conversation, so PIPER follows on from the last sentence (`conversation` table), and facts a caregiver gives it (`facts` table) |
| `memory_admin.py` | caregiver tool: add facts, read today's conversation, see repeated questions |

All three tables live in one file, `piper-smart-home/backend/piper_diary.db`.
To look inside it in VS Code, install the recommended **SQLite Viewer**
extension and click the `.db` file.
