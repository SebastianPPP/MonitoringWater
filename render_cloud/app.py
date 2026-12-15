import os
import time
from datetime import datetime, timezone
from collections import deque
import requests
from flask import Flask, request, jsonify, render_template

app = Flask(__name__)

# Konfiguracja ze zmiennych środowiskowych na Renderze
DRONE_API_KEY = os.environ.get("DRONE_API_KEY", "dev_secret_key")
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Stan w pamięci RAM (wystarczający dla pojedynczego workera Gunicorna)
latest_telemetry = {
    "status": "OFFLINE",
    "last_seen": None,
    "timestamp_unix": 0,
    "gps": {"lat": 54.3717, "lon": 18.6124, "speed": 0.0, "heading": 0},
    "system": {"battery_v": 0.0, "battery_pct": 0, "depth_m": 0.0, "mode": "IDLE"},
    "spectrometer": {
        "purity_index": 100.0,
        "turbidity_ntu": 0.0,
        "microplastic_score": 0.0,
        "peak_wavelength_nm": 0.0,
        "spectrum_preview": []
    }
}

telemetry_history = deque(maxlen=60)   # Ostatnie ~2 minuty pomiarów do wykresów
alerts_history = deque(maxlen=50)      # Ostatnie 50 alarmów
last_alert_sent_time = 0
ALERT_COOLDOWN_SEC = 30                # Antyspam dla powiadomień zewnętrznych


def send_external_alert(message: str):
    global last_alert_sent_time
    now = time.time()
    if now - last_alert_sent_time < ALERT_COOLDOWN_SEC:
        return
    last_alert_sent_time = now

    if DISCORD_WEBHOOK_URL:
        try:
            requests.post(DISCORD_WEBHOOK_URL, json={"content": f"🚨 **USV ALERT:** {message}"}, timeout=4)
        except Exception as e:
            print(f"[Discord Error] {e}")

    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
            requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": f"🚨 USV ALERT:\n{message}"}, timeout=4)
        except Exception as e:
            print(f"[Telegram Error] {e}")


@app.route("/")
def dashboard():
    return render_template("index.html")


@app.route("/health")
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/api/telemetry", methods=["POST"])
def receive_telemetry():
    auth_key = request.headers.get("X-API-Key", "")
    if auth_key != DRONE_API_KEY:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400

    now_utc = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
    now_unix = time.time()

    # Aktualizacja stanu drona
    latest_telemetry["status"] = "ONLINE"
    latest_telemetry["last_seen"] = now_utc
    latest_telemetry["timestamp_unix"] = now_unix

    if "gps" in data:
        latest_telemetry["gps"].update(data["gps"])
    if "system" in data:
        latest_telemetry["system"].update(data["system"])
    if "spectrometer" in data:
        latest_telemetry["spectrometer"].update(data["spectrometer"])

    # Zapis do historii dla wykresu trendu
    telemetry_history.append({
        "time": now_utc.replace(" UTC", ""),
        "purity": latest_telemetry["spectrometer"].get("purity_index", 100.0),
        "turbidity": latest_telemetry["spectrometer"].get("turbidity_ntu", 0.0),
        "microplastic": latest_telemetry["spectrometer"].get("microplastic_score", 0.0)
    })

    # Obsługa alarmów (przesłanych jawnie z RPi lub wykrytych po progach)
    alert_msg = data.get("alert")
    spec = latest_telemetry["spectrometer"]
    sys_info = latest_telemetry["system"]

    if not alert_msg:
        if spec.get("purity_index", 100) < 60.0:
            alert_msg = f"Wykryto skażenie wody! Indeks czystości: {spec['purity_index']}%"
        elif spec.get("microplastic_score", 0) > 70.0:
            alert_msg = f"Wysokie stężenie mikroplastiku ({spec['microplastic_score']}%)"
        elif 0 < sys_info.get("depth_m", 10) < 0.4:
            alert_msg = f"Uwaga: płytka woda ({sys_info['depth_m']} m)"

    if alert_msg:
        lat = latest_telemetry["gps"]["lat"]
        lon = latest_telemetry["gps"]["lon"]
        full_alert = f"[{now_utc}] {alert_msg} (GPS: {lat:.5f}, {lon:.5f})"
        alerts_history.appendleft(full_alert)
        send_external_alert(full_alert)

    return jsonify({"status": "received", "server_time": now_utc}), 200


@app.route("/api/status", methods=["GET"])
def get_status():
    # Oznacz jako OFFLINE, jeśli brak pakietów przez ponad 15 sekund
    if latest_telemetry["timestamp_unix"] > 0 and (time.time() - latest_telemetry["timestamp_unix"] > 15):
        latest_telemetry["status"] = "OFFLINE"

    return jsonify({
        "current": latest_telemetry,
        "history": list(telemetry_history),
        "alerts": list(alerts_history)
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)