import json
import threading
import time
from datetime import datetime
import mysql.connector
from mysql.connector import Error
import paho.mqtt.client as mqtt

# ==============================================================================
# Configuration (Update to match your phpMyAdmin / MySQL & MQTT broker setup)
# ==============================================================================
DEVICE_ID = "ESP32-38P-01"
DEFAULT_PATIENT_ID = 1

MQTT_BROKER = "localhost"  # Set to broker IP/host (e.g. "localhost" or laptop IP)
MQTT_PORT = 1883
MQTT_QOS = 1

TOPIC_VITALS = "icu/room1/vitals"
TOPIC_STATUS = "icu/room1/status"
TOPIC_ALERTS = "icu/room1/alerts"

MYSQL_CONFIG = {
    "host": "127.0.0.1",
    "port": 3306,
    "user": "root",
    "password": "",  # Set your phpMyAdmin / MySQL password if needed
    "database": "iot_project",
}

# Thresholds & detection windows
SPO2_CRITICAL_THRESHOLD = 90.0
TEMP_HIGH_THRESHOLD = 38.0
TEMP_SUSTAINED_COUNT = 3
FLATLINE_WINDOW = 4
DEVICE_TIMEOUT_SEC = 15  # Trigger Connection Alert if no packet arrives within this window

# Thread lock for shared state & DB writes
state_lock = threading.Lock()


def get_db_connection():
    return mysql.connector.connect(**MYSQL_CONFIG)


def normalize_timestamp(raw_ts) -> str:
    """Converts incoming ESP32 timestamp or epoch seconds to YYYY-MM-DD HH:MM:SS."""
    if raw_ts is None or str(raw_ts).strip() == "":
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(raw_ts, (int, float)):
        if raw_ts < 1_000_000_000:
            return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return datetime.fromtimestamp(raw_ts).strftime("%Y-%m-%d %H:%M:%S")
    text = str(raw_ts).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def extract_vitals(payload: dict) -> tuple[int | None, float | None, float | None]:
    """Supports both dataset-style keys and ESP32 JSON keys."""
    hr_raw = payload.get("heart_rate", payload.get("Heart Rate"))
    spo2_raw = payload.get("oxygen_saturation", payload.get("Oxygen Saturation"))
    temp_raw = payload.get("temperature", payload.get("Body Temperature"))

    hr = int(float(hr_raw)) if hr_raw is not None and str(hr_raw).strip() != "" else None
    spo2 = float(spo2_raw) if spo2_raw is not None and str(spo2_raw).strip() != "" else None
    temp = float(temp_raw) if temp_raw is not None and str(temp_raw).strip() != "" else None
    return hr, spo2, temp


def evaluate_reading(payload: dict, state: dict) -> tuple[str, list[dict]]:
    """
    Evaluates a live ESP32 reading payload and returns:
      - reliability_status: 'reliable' or 'unreliable'
      - triggered_alerts: list of dicts with alert_type and message
    """
    alerts = []

    hr, spo2, temp = extract_vitals(payload)
    bed_status = str(payload.get("bed_status", "occupied")).strip().lower()
    signal_quality = str(payload.get("signal_quality", "good")).strip().lower()
    sensor_status = str(payload.get("sensor_status", "ok")).strip().lower()

    sig_tuple = (hr, spo2, temp)
    if state.get("last_sig") == sig_tuple:
        state["flat_count"] = state.get("flat_count", 1) + 1
    else:
        state["last_sig"] = sig_tuple
        state["flat_count"] = 1

    is_flatline = (sensor_status == "flatline") or (state["flat_count"] >= FLATLINE_WINDOW)
    is_disconnected = (sensor_status == "disconnected") or (temp is not None and float(temp) <= -100.0)
    is_noisy_sensor = (sensor_status == "noisy") or (signal_quality in {"weak", "poor", "noise"})

    if is_disconnected or is_flatline or is_noisy_sensor:
        reliability_status = "unreliable"
    else:
        reliability_status = "reliable"

    # 1. Sensor Faults
    if is_disconnected or is_flatline:
        alerts.append({
            "alert_type": "Sensor Fault",
            "message": "Check sensor: disconnection or flatline reading detected",
        })
    elif spo2 is not None and float(spo2) < SPO2_CRITICAL_THRESHOLD and is_noisy_sensor:
        alerts.append({
            "alert_type": "Sensor Fault",
            "message": "Check sensor: low SpO2 with weak/noisy signal (do not ignore reading)",
        })
    elif is_noisy_sensor:
        alerts.append({
            "alert_type": "Sensor Fault",
            "message": "Check sensor: weak or noisy signal quality",
        })

    # 2. Low SpO2 + good signal -> Critical
    if spo2 is not None and float(spo2) < SPO2_CRITICAL_THRESHOLD and not is_noisy_sensor and not is_disconnected:
        alerts.append({
            "alert_type": "Critical",
            "message": f"Possible patient deterioration: low SpO2 ({float(spo2):.1f}%) with good signal",
        })

    # 3. Sustained high temperature + reliable reading -> Warning / Critical
    if temp is not None and float(temp) >= TEMP_HIGH_THRESHOLD and reliability_status == "reliable":
        state["high_temp_count"] = state.get("high_temp_count", 0) + 1
    else:
        state["high_temp_count"] = 0

    if state["high_temp_count"] >= TEMP_SUSTAINED_COUNT:
        alert_kind = "Critical" if float(temp) >= 39.0 else "Warning"
        alerts.append({
            "alert_type": alert_kind,
            "message": f"Reading requires follow-up: sustained high temperature ({float(temp):.1f} C)",
        })

    # 4. Bed occupancy check -> Bed Alert
    if bed_status in {"empty", "no_pressure", "0", "false"}:
        alerts.append({
            "alert_type": "Bed Alert",
            "message": "Verify patient presence on bed: no pressure detected",
        })

    return reliability_status, alerts


def ensure_device_registered(cursor, device_id: str, patient_id: int):
    cursor.execute("SELECT patient_id FROM patients WHERE patient_id = %s", (patient_id,))
    if cursor.fetchone() is None:
        cursor.execute(
            """
            INSERT INTO patients (patient_id, full_name, room_number, bed_number)
            VALUES (%s, %s, 'Room 1', 'Bed 1')
            """,
            (patient_id, f"ICU Patient {patient_id:02d}"),
        )

    cursor.execute("SELECT device_id FROM devices WHERE device_id = %s", (device_id,))
    if cursor.fetchone() is None:
        cursor.execute(
            """
            INSERT INTO devices (device_id, patient_id, room_number, bed_number, status, last_seen, firmware_version)
            VALUES (%s, %s, 'Room 1', 'Bed 1', 'online', NOW(), 'esp32-live')
            """,
            (device_id, patient_id),
        )


def insert_reading_and_alerts(conn, payload: dict, reliability_status: str, alerts: list[dict]):
    cursor = conn.cursor()

    patient_id = int(payload.get("patient_id", DEFAULT_PATIENT_ID))
    device_id = str(payload.get("device_id", DEVICE_ID))
    recorded_at = normalize_timestamp(payload.get("timestamp"))
    hr, spo2, temp = extract_vitals(payload)

    bed_raw = str(payload.get("bed_status", "occupied")).strip().lower()
    bed_status = bed_raw if bed_raw in {"occupied", "empty", "unknown"} else "unknown"

    sq_raw = str(payload.get("signal_quality", "good")).strip().lower()
    signal_quality = sq_raw if sq_raw in {"good", "weak", "poor", "noise"} else "good"

    ss_raw = str(payload.get("sensor_status", "ok")).strip().lower()
    sensor_status = ss_raw if ss_raw in {"ok", "flatline", "disconnected", "noisy"} else "ok"

    ensure_device_registered(cursor, device_id, patient_id)

    sql_reading = """
        INSERT INTO sensor_readings (
            patient_id, device_id, heart_rate, oxygen_saturation, temperature,
            bed_status, signal_quality, sensor_status, reliability_status,
            dataset_risk_category, recorded_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """
    cursor.execute(sql_reading, (
        patient_id,
        device_id,
        hr,
        spo2,
        temp,
        bed_status,
        signal_quality,
        sensor_status,
        reliability_status,
        payload.get("risk_category"),
        recorded_at,
    ))
    reading_id = cursor.lastrowid

    cursor.execute(
        """
        UPDATE devices
        SET status = 'online', last_seen = %s
        WHERE device_id = %s
        """,
        (recorded_at, device_id),
    )

    sql_alert = """
        INSERT INTO alerts (
            patient_id, device_id, reading_id, alert_type, message
        ) VALUES (%s, %s, %s, %s, %s)
    """
    for al in alerts:
        cursor.execute(sql_alert, (
            patient_id,
            device_id,
            reading_id,
            al["alert_type"],
            al["message"],
        ))

    conn.commit()
    cursor.close()
    return reading_id


def log_connection_alert(conn, device_id: str, patient_id: int, reason: str):
    try:
        cursor = conn.cursor()
        ensure_device_registered(cursor, device_id, patient_id)
        cursor.execute(
            """
            UPDATE devices SET status = 'offline' WHERE device_id = %s
            """,
            (device_id,),
        )
        cursor.execute(
            """
            SELECT alert_id FROM alerts
            WHERE device_id = %s AND alert_type = 'Connection Alert' AND is_resolved = FALSE
            LIMIT 1
            """,
            (device_id,),
        )
        if cursor.fetchone() is None:
            cursor.execute(
                """
                INSERT INTO alerts (patient_id, device_id, alert_type, message)
                VALUES (%s, %s, 'Connection Alert', %s)
                """,
                (
                    patient_id,
                    device_id,
                    f"Connection lost ({device_id}): {reason}",
                ),
            )
        conn.commit()
        cursor.close()
    except Error as e:
        print(f"[DB Error logging connection alert] {e}")


def watchdog_loop(stop_event: threading.Event, state: dict):
    """Monitors ESP32 heartbeat/telemetry freshness and logs Connection Alert on timeout."""
    while not stop_event.is_set():
        time.sleep(3.0)
        with state_lock:
            last_rx = state.get("last_esp_rx_time")
            already_alerted = state.get("conn_alert_active", False)
            dev_id = state.get("last_device_id", DEVICE_ID)
            pat_id = state.get("last_patient_id", DEFAULT_PATIENT_ID)

            if last_rx is not None and not already_alerted:
                elapsed = time.time() - last_rx
                if elapsed > DEVICE_TIMEOUT_SEC:
                    conn = None
                    try:
                        conn = get_db_connection()
                        log_connection_alert(
                            conn,
                            dev_id,
                            pat_id,
                            f"No telemetry received from ESP32 for {int(elapsed)}s",
                        )
                        state["conn_alert_active"] = True
                        print(f"  -> ALERT [Connection Alert]: No telemetry from {dev_id} for {int(elapsed)}s")
                    except Error as e:
                        print(f"[Watchdog DB Error] {e}")
                    finally:
                        if conn and conn.is_connected():
                            conn.close()


def run_live_esp_bridge():
    db_conn = get_db_connection()
    stop_event = threading.Event()

    state = {
        "flat_count": 0,
        "high_temp_count": 0,
        "last_sig": None,
        "last_esp_rx_time": None,
        "conn_alert_active": False,
        "last_device_id": DEVICE_ID,
        "last_patient_id": DEFAULT_PATIENT_ID,
    }

    client = mqtt.Client(client_id="icu_esp32_live_bridge", protocol=mqtt.MQTTv311)

    def on_connect(c, userdata, flags, rc):
        if rc == 0:
            print(f"[MQTT] Connected to {MQTT_BROKER}:{MQTT_PORT}")
            c.subscribe([(TOPIC_VITALS, MQTT_QOS), (TOPIC_STATUS, MQTT_QOS)])
            print(f"[MQTT] Listening for live ESP32 data on '{TOPIC_VITALS}' and '{TOPIC_STATUS}'...")
        else:
            print(f"[MQTT] Connection failed with code {rc}")

    def on_disconnect(c, userdata, rc):
        print(f"[MQTT] Disconnected from broker (rc={rc})")
        if rc != 0:
            with state_lock:
                dev_id = userdata["state"].get("last_device_id", DEVICE_ID)
                pat_id = userdata["state"].get("last_patient_id", DEFAULT_PATIENT_ID)
            log_connection_alert(db_conn, dev_id, pat_id, f"Broker disconnect (rc={rc})")

    def on_message(c, userdata, msg):
        nonlocal db_conn
        try:
            raw = msg.payload.decode("utf-8")
            data = json.loads(raw)

            if not db_conn.is_connected():
                db_conn.reconnect(attempts=3, delay=1)

            with state_lock:
                st = userdata["state"]
                dev_id = str(data.get("device_id", DEVICE_ID))
                pat_id = int(data.get("patient_id", DEFAULT_PATIENT_ID))
                st["last_esp_rx_time"] = time.time()
                st["conn_alert_active"] = False
                st["last_device_id"] = dev_id
                st["last_patient_id"] = pat_id

                if msg.topic == TOPIC_VITALS:
                    rel, triggered = evaluate_reading(data, st)
                    r_id = insert_reading_and_alerts(db_conn, data, rel, triggered)
                    hr, spo2, temp = extract_vitals(data)
                    print(
                        f"[ESP32 -> DB] id={r_id} dev={dev_id} HR={hr} SpO2={spo2} "
                        f"Temp={temp} Bed={data.get('bed_status')} SQ={data.get('signal_quality')} "
                        f"SS={data.get('sensor_status')} Rel={rel}"
                    )
                    for al in triggered:
                        alert_msg = {
                            "reading_id": r_id,
                            "device_id": dev_id,
                            "patient_id": pat_id,
                            "alert_type": al["alert_type"],
                            "message": al["message"],
                            "timestamp": normalize_timestamp(data.get("timestamp")),
                        }
                        c.publish(TOPIC_ALERTS, json.dumps(alert_msg), qos=MQTT_QOS)
                        print(f"  -> ALERT [{al['alert_type']}]: {al['message']}")

                elif msg.topic == TOPIC_STATUS:
                    status_val = str(data.get("status", "online")).strip().lower()
                    if status_val not in {"online", "offline", "degraded"}:
                        status_val = "online"
                    cur = db_conn.cursor()
                    ensure_device_registered(cur, dev_id, pat_id)
                    cur.execute(
                        """
                        UPDATE devices SET status = %s, last_seen = NOW()
                        WHERE device_id = %s
                        """,
                        (status_val, dev_id),
                    )
                    db_conn.commit()
                    cur.close()
                    print(f"[ESP32 Status] dev={dev_id} status={status_val}")

        except Exception as e:
            print(f"[Error processing ESP32 message] {e}")

    client.user_data_set({"state": state})
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message

    watchdog = threading.Thread(target=watchdog_loop, args=(stop_event, state), daemon=True)
    watchdog.start()

    client.connect(MQTT_BROKER, MQTT_PORT, keepalive=30)
    try:
        client.loop_forever()
    except KeyboardInterrupt:
        print("\n[Stopping] Shutting down live ESP32 bridge...")
    finally:
        stop_event.set()
        client.disconnect()
        if db_conn and db_conn.is_connected():
            db_conn.close()
        print("[Stopped] Bridge closed cleanly.")


if __name__ == "__main__":
    run_live_esp_bridge()