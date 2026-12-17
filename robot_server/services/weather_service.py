import requests

# Sunway University
LATITUDE = 3.0738
LONGITUDE = 101.5183


WEATHER_CODES = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    71: "light snow",
    80: "rain showers",
    95: "thunderstorm"
}


def get_weather():

    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={LATITUDE}"
        f"&longitude={LONGITUDE}"
        "&current=temperature_2m,weather_code"
    )

    response = requests.get(url, timeout=5)
    response.raise_for_status()

    data = response.json()

    temp = data["current"]["temperature_2m"]

    code = data["current"]["weather_code"]

    weather = WEATHER_CODES.get(code, "unknown")

    return f"{weather}, {temp}°C"