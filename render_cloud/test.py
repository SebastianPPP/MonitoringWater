import time
import math
import random
import requests

# 1. Wklej swój adres z Rendera (bez ukośnika na końcu przed /api/telemetry)
RENDER_URL = "https://monitoringwater.onrender.com/api/telemetry"

# 2. Wpisz dokładnie ten sam klucz, który ustawiłeś w Environment Variables jako DRONE_API_KEY
API_KEY = "e2c0d2a157b01ff129185f1e72f48366"

HEADERS = {
    "Content-Type": "application/json",
    "X-API-Key": API_KEY
}

def main():
    print(f"Start testu telemetrii USV -> {RENDER_URL}")
    print("Wcisnij Ctrl+C, aby zakonczyc.\n")

    # Pozycja startowa (okolice Gdanska / Martwej Wisly)
    lat = 54.37170
    lon = 18.61240
    step = 0
    battery_pct = 98

    while True:
        step += 1
        # Symulacja ruchu drona po lekkim łuku
        lat += 0.00004 * math.cos(step * 0.1)
        lon += 0.00006 * math.sin(step * 0.1)
        speed = round(random.uniform(1.1, 1.5), 2)
        depth = round(random.uniform(1.2, 2.8), 2)

        if step % 15 == 0 and battery_pct > 20:
            battery_pct -= 1

        # Co 12 pakietów (ok. 24 sekundy) symulacja wykrycia skażenia / mikroplastiku
        is_anomaly = (step % 12 == 0)

        if is_anomaly:
            purity = round(random.uniform(42.0, 56.0), 1)       # Poniżej progu 60% -> wywoła alarm
            microplastic = round(random.uniform(72.0, 88.0), 1) # Powyżej progu 70%
            turbidity = round(random.uniform(28.0, 45.0), 1)
            peak_wl = 532.4
        else:
            purity = round(random.uniform(86.0, 96.5), 1)
            microplastic = round(random.uniform(4.0, 14.0), 1)
            turbidity = round(random.uniform(2.5, 6.8), 1)
            peak_wl = 485.1

        payload = {
            "gps": {
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "speed": speed,
                "heading": (step * 6) % 360
            },
            "system": {
                "battery_v": round(14.8 + (battery_pct / 100.0) * 2.0, 2),
                "battery_pct": battery_pct,
                "depth_m": depth,
                "mode": "AUTO_MISSION"
            },
            "spectrometer": {
                "purity_index": purity,
                "turbidity_ntu": turbidity,
                "microplastic_score": microplastic,
                "peak_wavelength_nm": peak_wl
            }
        }

        try:
            # Timeout 55s na wypadek pierwszego wybudzania darmowej instancji Rendera
            response = requests.post(RENDER_URL, json=payload, headers=HEADERS, timeout=55)
            status_tag = " [ALARM!]" if is_anomaly else ""
            print(f"[{step:03d}] HTTP {response.status_code} | Czystosc: {purity}% | Mikroplastik: {microplastic}%{status_tag}")
        except requests.exceptions.RequestException as e:
            print(f"[{step:03d}] Blad polaczenia: {e}")

        time.sleep(2)

if __name__ == "__main__":
    main()