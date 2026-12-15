import os
import io
import csv
import time
from datetime import datetime, timezone
from collections import deque
import requests
import psycopg2
from flask import Flask, request, jsonify, render_template, Response

app = Flask(__name__)

# Konfiguracja ze zmiennych środowiskowych na Renderze
DRONE_API_KEY = os.environ.get("DRONE_API_KEY", "dev_secret_key")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Stan bieżący w pamięci RAM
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

recording_state = {
    "active": False,
    "mission_id": None,
    "points_saved": 0
}

telemetry_history = deque(maxlen=60)
alerts_history = deque(maxlen=50)
last_alert_sent_time = 0
ALERT_COOLDOWN_SEC = 30


def get_db_connection():
    if not DATABASE_URL:
        return None
    return psycopg2.connect(DATABASE_URL)


def init_db_if_needed():
    """Upewnia się przy starcie serwera, że tabela mission_logs istnieje."""
    if not DATABASE_URL:
        return
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mission_logs (
                id SERIAL PRIMARY KEY,
                mission_id VARCHAR(50),
                recorded_at TIMESTAMPTZ DEFAULT NOW(),
                lat DOUBLE PRECISION,
                lon DOUBLE PRECISION,
                speed REAL,
                depth_m REAL,
                battery_pct INT,
                purity_index REAL,
                turbidity_ntu REAL,
                microplastic_score REAL,
                peak_wavelength_nm REAL
            );
        """)
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"[DB Init Warning] {e}")


init_db_if_needed()


def save_point_to_db(mission_id: str, data: dict) -> bool:
    if not DATABASE_URL:
        return False
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        gps = data.get("gps", {})
        sys_d = data.get("system", {})
        spec = data.get("spectrometer", {})

        cur.execute("""
            INSERT INTO mission_logs
            (mission_id, lat, lon, speed, depth_m, battery_pct, purity_index, turbidity_ntu, microplastic_score, peak_wavelength_nm)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            mission_id,
            gps.get("lat"),
            gps.get("lon"),
            gps.get("speed"),
            sys_d.get("depth_m"),
            sys_d.get("battery_pct"),
            spec.get("purity_index"),
            spec.get("turbidity_ntu"),
            spec.get("microplastic_score"),
            spec.get("peak_wavelength_nm")
        ))
        conn.commit()
        cur.close()
        conn.close()
        return True
    except Exception as e:
        print(f"[DB Insert Error] {e}")
        return False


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
    return jsonify({"status": "ok", "db_configured": bool(DATABASE_URL)}), 200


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

    latest_telemetry["status"] = "ONLINE"
    latest_telemetry["last_seen"] = now_utc
    latest_telemetry["timestamp_unix"] = now_unix

    if "gps" in data:
        latest_telemetry["gps"].update(data["gps"])
    if "system" in data:
        latest_telemetry["system"].update(data["system"])
    if "spectrometer" in data:
        latest_telemetry["spectrometer"].update(data["spectrometer"])

    # Zapis do bazy Neon TYLKO gdy nagrywanie misji jest włączone
    if recording_state["active"] and recording_state["mission_id"]:
        if save_point_to_db(recording_state["mission_id"], data):
            recording_state["points_saved"] += 1

    # Bufor wykresu na żywo
    telemetry_history.append({
        "time": now_utc.replace(" UTC", ""),
        "purity": latest_telemetry["spectrometer"].get("purity_index", 100.0),
        "turbidity": latest_telemetry["spectrometer"].get("turbidity_ntu", 0.0),
        "microplastic": latest_telemetry["spectrometer"].get("microplastic_score", 0.0)
    })

    # Obsługa alarmów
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

    return jsonify({
        "status": "received",
        "server_time": now_utc,
        "recording": recording_state["active"]
    }), 200


@app.route("/api/recording/toggle", methods=["POST"])
def toggle_recording():
    auth_key = request.headers.get("X-API-Key", "")
    if auth_key != DRONE_API_KEY:
        return jsonify({"error": "Nieprawidłowy klucz API"}), 401

    if not DATABASE_URL:
        return jsonify({"error": "Brak skonfigurowanej bazy DATABASE_URL na Renderze"}), 500

    if not recording_state["active"]:
        mission_name = datetime.now(timezone.utc).strftime("MISJA_%Y-%m-%d_%H-%M-%S")
        recording_state["active"] = True
        recording_state["mission_id"] = mission_name
        recording_state["points_saved"] = 0
    else:
        recording_state["active"] = False

    return jsonify(recording_state), 200


@app.route("/api/missions", methods=["GET"])
def list_missions():
    if not DATABASE_URL:
        return jsonify({"missions": [], "db_connected": False})
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            SELECT 
                mission_id,
                COUNT(*) as points_count,
                MIN(recorded_at) as started_at,
                MAX(recorded_at) as ended_at,
                ROUND(AVG(purity_index)::numeric, 1) as avg_purity
            FROM mission_logs
            GROUP BY mission_id
            ORDER BY MIN(recorded_at) DESC
            LIMIT 25;
        """)
        rows = cur.fetchall()
        cur.close()
        conn.close()

        missions = []
        for r in rows:
            missions.append({
                "mission_id": r[0],
                "points_count": r[1],
                "started_at": r[2].strftime("%Y-%m-%d %H:%M:%S UTC") if r[2] else "",
                "ended_at": r[3].strftime("%H:%M:%S UTC") if r[3] else "",
                "avg_purity": float(r[4]) if r[4] is not None else 0.0
            })
        return jsonify({"missions": missions, "db_connected": True})
    except Exception as e:
        print(f"[DB List Error] {e}")
        return jsonify({"missions": [], "db_connected": False, "error": str(e)})


@app.route("/api/export/<mission_id>", methods=["GET"])
def export_csv(mission_id):
    if not DATABASE_URL:
        return jsonify({"error": "Brak DATABASE_URL"}), 500
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            SELECT id, mission_id, recorded_at, lat, lon, speed, depth_m, battery_pct,
                   purity_index, turbidity_ntu, microplastic_score, peak_wavelength_nm
            FROM mission_logs
            WHERE mission_id = %s
            ORDER BY id ASC
        """, (mission_id,))
        rows = cur.fetchall()
        colnames = [desc[0] for desc in cur.description]
        cur.close()
        conn.close()

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(colnames)
        writer.writerows(rows)

        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment;filename={mission_id}.csv"}
        )
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/status", methods=["GET"])
def get_status():
    if latest_telemetry["timestamp_unix"] > 0 and (time.time() - latest_telemetry["timestamp_unix"] > 15):
        latest_telemetry["status"] = "OFFLINE"

    return jsonify({
        "current": latest_telemetry,
        "recording": recording_state,
        "history": list(telemetry_history),
        "alerts": list(alerts_history)
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)