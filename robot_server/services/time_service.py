from datetime import datetime, timedelta, timezone


# Malaysia is UTC+08:00 year-round and does not observe daylight saving time.
MALAYSIA_TIMEZONE = timezone(timedelta(hours=8), name="Asia/Kuala_Lumpur")


def get_current_time():
    return datetime.now(MALAYSIA_TIMEZONE).strftime("%I:%M %p")


def get_current_date():
    return datetime.now(MALAYSIA_TIMEZONE).strftime("%A, %d %B %Y")
