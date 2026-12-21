import json
import threading
from datetime import datetime
import mysql.connector
from mysql.connector import Error
import paho.mqtt.client as mqtt
import pandas as pd
from flask import Flask, jsonify, render_template_string, request

# ==============================================================================
# Configuration (Match your phpMyAdmin / MySQL & MQTT broker settings)
# ==============================================================================
MYSQL_CONFIG = {
    "host": "127.0.0.1",
    "port": 3306,
    "user": "root",
    "password": "",
    "database": "iot_project",
}

MQTT_BROKER = "localhost"
MQTT_PORT = 1883
TOPIC_VITALS = "icu/room1/vitals"
TOPIC_STATUS = "icu/room1/status"
TOPIC_ALERTS = "icu/room1/alerts"

app = Flask(__name__)

# Shared live MQTT state (thread-safe via lock)
state_lock = threading.Lock()
live_state = {
    "mqtt_connected": False,
    "last_mqtt_message": None,
    "latest_alert_event": None,
    "device_status_mqtt": "unknown",
}


def get_db_connection():
    return mysql.connector.connect(**MYSQL_CONFIG)


def mqtt_listener_thread():
    def on_connect(client, userdata, flags, rc):
        with state_lock:
            live_state["mqtt_connected"] = (rc == 0)
        if rc == 0:
            client.subscribe([(TOPIC_VITALS, 1), (TOPIC_STATUS, 1), (TOPIC_ALERTS, 1)])

    def on_disconnect(client, userdata, rc):
        with state_lock:
            live_state["mqtt_connected"] = False

    def on_message(client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with state_lock:
                live_state["last_mqtt_message"] = now_str
                if msg.topic == TOPIC_STATUS:
                    live_state["device_status_mqtt"] = payload.get("status", "unknown")
                elif msg.topic == TOPIC_ALERTS:
                    live_state["latest_alert_event"] = payload
        except Exception:
            pass

    client = mqtt.Client(client_id="icu_nurse_dashboard_sub", protocol=mqtt.MQTTv311)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message

    while True:
        try:
            client.connect(MQTT_BROKER, MQTT_PORT, keepalive=30)
            client.loop_forever()
        except Exception:
            with state_lock:
                live_state["mqtt_connected"] = False
            threading.Event().wait(3.0)


@app.route("/api/dashboard")
def api_dashboard():
    patient_id = request.args.get("patient_id", default=1, type=int)
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # Patient & device info
        cursor.execute(
            """
            SELECT p.patient_id, p.full_name, p.room_number, p.bed_number,
                   d.device_id, d.status AS device_status, d.last_seen, d.firmware_version
            FROM patients p
            LEFT JOIN devices d ON d.patient_id = p.patient_id
            WHERE p.patient_id = %s
            LIMIT 1
            """,
            (patient_id,),
        )
        patient_info = cursor.fetchone() or {
            "patient_id": patient_id,
            "full_name": f"ICU Patient {patient_id:02d}",
            "room_number": "Room 1",
            "bed_number": "Bed 1",
            "device_id": "ESP32-38P-01",
            "device_status": "offline",
            "last_seen": None,
            "firmware_version": "N/A",
        }

        # Latest sensor reading
        cursor.execute(
            """
            SELECT reading_id, patient_id, device_id, heart_rate, oxygen_saturation,
                   temperature, bed_status, signal_quality, sensor_status,
                   reliability_status, dataset_risk_category, recorded_at
            FROM sensor_readings
            WHERE patient_id = %s
            ORDER BY recorded_at DESC, reading_id DESC
            LIMIT 1
            """,
            (patient_id,),
        )
        latest_reading = cursor.fetchone()

        # Recent 30 readings for trend chart (chronological order)
        cursor.execute(
            """
            SELECT reading_id, heart_rate, oxygen_saturation, temperature,
                   bed_status, signal_quality, sensor_status, reliability_status, recorded_at
            FROM sensor_readings
            WHERE patient_id = %s
            ORDER BY recorded_at DESC, reading_id DESC
            LIMIT 30
            """,
            (patient_id,),
        )
        history_rows = cursor.fetchall()
        history_rows.reverse()

        # Active (unresolved) alerts
        cursor.execute(
            """
            SELECT a.alert_id, a.patient_id, a.device_id, a.reading_id, a.alert_type,
                   COALESCE(NULLIF(a.message, ''), 'Alert triggered') AS message,
                   a.is_resolved, a.created_at
            FROM alerts a
            WHERE (a.patient_id = %s OR a.patient_id IS NULL)
              AND a.is_resolved = FALSE
            ORDER BY a.created_at DESC, a.alert_id DESC
            LIMIT 25
            """,
            (patient_id,),
        )
        active_alerts = cursor.fetchall()

        # Recent acknowledged / resolved alerts
        cursor.execute(
            """
            SELECT a.alert_id, a.alert_type,
                   COALESCE(NULLIF(a.message, ''), 'Alert triggered') AS message,
                   a.resolved_at, aa.nurse_id, aa.notes
            FROM alerts a
            LEFT JOIN alert_acknowledgements aa ON aa.alert_id = a.alert_id
            WHERE (a.patient_id = %s OR a.patient_id IS NULL)
              AND a.is_resolved = TRUE
            ORDER BY a.resolved_at DESC, a.alert_id DESC
            LIMIT 10
            """,
            (patient_id,),
        )
        resolved_alerts = cursor.fetchall()

        cursor.close()

        for r in ([latest_reading] if latest_reading else []) + history_rows:
            for k, v in list(r.items()):
                if hasattr(v, "strftime"):
                    r[k] = v.strftime("%Y-%m-%d %H:%M:%S")
                elif isinstance(v, pd.Timestamp):
                    r[k] = v.strftime("%Y-%m-%d %H:%M:%S")
                elif hasattr(v, "__float__") and not isinstance(v, (int, float, bool)):
                    r[k] = float(v)

        for a in active_alerts + resolved_alerts:
            for k, v in list(a.items()):
                if hasattr(v, "strftime"):
                    a[k] = v.strftime("%Y-%m-%d %H:%M:%S")

        if patient_info.get("last_seen") and hasattr(patient_info["last_seen"], "strftime"):
            patient_info["last_seen"] = patient_info["last_seen"].strftime("%Y-%m-%d %H:%M:%S")

        with state_lock:
            mqtt_snapshot = dict(live_state)

        return jsonify({
            "ok": True,
            "patient": patient_info,
            "latest_reading": latest_reading,
            "history": history_rows,
            "active_alerts": active_alerts,
            "resolved_alerts": resolved_alerts,
            "mqtt": mqtt_snapshot,
        })
    except Error as e:
        print(f"[ERROR /api/dashboard] {e}")
        return jsonify({"ok": False, "error": f"Database error: {e}"}), 500
    finally:
        if conn and conn.is_connected():
            conn.close()


@app.route("/api/alerts/<int:alert_id>/acknowledge", methods=["POST"])
def acknowledge_alert(alert_id: int):
    body = request.get_json(silent=True) or {}
    nurse_id = (body.get("nurse_id") or "Nurse-01").strip()
    notes = (body.get("notes") or "Acknowledged on dashboard").strip()

    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO alert_acknowledgements (alert_id, nurse_id, notes)
            VALUES (%s, %s, %s)
            """,
            (alert_id, nurse_id, notes),
        )
        cursor.execute(
            """
            UPDATE alerts
            SET is_resolved = TRUE, resolved_at = NOW()
            WHERE alert_id = %s
            """,
            (alert_id,),
        )
        conn.commit()
        cursor.close()
        return jsonify({"ok": True, "alert_id": alert_id})
    except Error as e:
        print(f"[ERROR /api/alerts/acknowledge] {e}")
        return jsonify({"ok": False, "error": f"Database error: {e}"}), 500
    finally:
        if conn and conn.is_connected():
            conn.close()


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>ICU Patient Monitoring & Nurse Alerting Dashboard</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <style>
    :root {
      --bg: #0f172a;
      --card: #1e293b;
      --card-2: #0b1220;
      --text: #f8fafc;
      --muted: #94a3b8;
      --border: #334155;
      --ok: #22c55e;
      --warn: #eab308;
      --crit: #ef4444;
      --fault: #f97316;
      --bed: #38bdf8;
      --conn: #a855f7;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
    }
    header {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      padding: 16px 24px;
      background: var(--card-2);
      border-bottom: 1px solid var(--border);
    }
    header h1 { margin: 0; font-size: 1.2rem; }
    .meta { display: flex; flex-wrap: wrap; gap: 14px; align-items: center; font-size: 0.88rem; color: var(--muted); }
    .pill {
      padding: 4px 10px;
      border-radius: 999px;
      font-weight: 600;
      font-size: 0.78rem;
      border: 1px solid var(--border);
    }
    .pill-ok { background: rgba(34, 197, 94, 0.15); color: #86efac; border-color: rgba(34, 197, 94, 0.4); }
    .pill-bad { background: rgba(239, 68, 68, 0.15); color: #fca5a5; border-color: rgba(239, 68, 68, 0.4); }
    .pill-warn { background: rgba(234, 179, 8, 0.15); color: #fde047; border-color: rgba(234, 179, 8, 0.4); }

    main { padding: 20px 24px; max-width: 1440px; margin: 0 auto; display: grid; gap: 18px; }
    .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 16px; }
    .grid-2 { display: grid; grid-template-columns: 1.45fr 1fr; gap: 18px; }
    @media (max-width: 1024px) { .grid-2 { grid-template-columns: 1fr; } }

    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
    }
    .card-title { font-size: 0.85rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; margin-bottom: 8px; }
    .vital-val { font-size: 2rem; font-weight: 700; margin: 4px 0; }
    .vital-sub { font-size: 0.85rem; color: var(--muted); }

    .status-strip {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
      font-size: 0.88rem;
    }
    .badge {
      display: inline-block;
      padding: 3px 9px;
      border-radius: 6px;
      font-size: 0.78rem;
      font-weight: 700;
    }
    .b-Critical { background: rgba(239, 68, 68, 0.2); color: #fca5a5; border: 1px solid #ef4444; }
    .b-Warning { background: rgba(234, 179, 8, 0.2); color: #fde047; border: 1px solid #eab308; }
    .b-Sensor\ Fault { background: rgba(249, 115, 22, 0.2); color: #fdba74; border: 1px solid #f97316; }
    .b-Bed\ Alert { background: rgba(56, 189, 248, 0.2); color: #7dd3fc; border: 1px solid #38bdf8; }
    .b-Connection\ Alert { background: rgba(168, 85, 247, 0.2); color: #d8b4fe; border: 1px solid #a855f7; }

    table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
    th, td { text-align: left; padding: 9px 8px; border-bottom: 1px solid var(--border); vertical-align: top; }
    th { color: var(--muted); font-weight: 600; }
    button {
      background: #2563eb;
      color: white;
      border: none;
      border-radius: 6px;
      padding: 6px 10px;
      font-size: 0.8rem;
      cursor: pointer;
      font-weight: 600;
    }
    button:hover { background: #1d4ed8; }
    .chart-box { position: relative; height: 290px; }
    .empty-msg { color: var(--muted); font-size: 0.9rem; padding: 12px 0; }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>ICU Patient Monitoring &amp; Nurse Alerting Dashboard</h1>
      <div class="meta" id="patientMeta">Loading patient &amp; ESP32 device status...</div>
    </div>
    <div class="meta">
      <span id="mqttBadge" class="pill pill-bad">MQTT: Disconnected</span>
      <span id="relBadge" class="pill pill-warn">Reliability: Unknown</span>
      <span id="lastUpdate">Last sync: --</span>
    </div>
  </header>

  <main>
    <section class="grid-4">
      <div class="card">
        <div class="card-title">Heart Rate (MAX30102)</div>
        <div class="vital-val" id="hrVal">-- <span style="font-size:1rem;font-weight:400;">bpm</span></div>
        <div class="vital-sub" id="hrSub">Waiting for data...</div>
      </div>

      <div class="card">
        <div class="card-title">Oxygen Saturation / SpO2</div>
        <div class="vital-val" id="spo2Val">-- <span style="font-size:1rem;font-weight:400;">%</span></div>
        <div class="vital-sub" id="spo2Sub">Signal quality: --</div>
      </div>

      <div class="card">
        <div class="card-title">Body Temperature (DS18B20)</div>
        <div class="vital-val" id="tempVal">-- <span style="font-size:1rem;font-weight:400;">°C</span></div>
        <div class="vital-sub" id="tempSub">Sensor status: --</div>
      </div>

      <div class="card">
        <div class="card-title">Bed Occupancy (FSR)</div>
        <div class="vital-val" id="bedVal">--</div>
        <div class="vital-sub" id="bedSub">Monitoring pressure</div>
      </div>
    </section>

    <section class="card status-strip" id="healthStrip">
      <strong>Diagnostic Health:</strong>
      <span id="diagSignal">Signal: --</span>
      <span id="diagSensor">Sensor Status: --</span>
      <span id="diagReliability">Reliability: --</span>
      <span id="diagRecorded">Recorded At: --</span>
    </section>

    <section class="grid-2">
      <div class="card">
        <div class="card-title">Recent Vitals Trend (HR, SpO2, Temperature)</div>
        <div class="chart-box">
          <canvas id="vitalsChart"></canvas>
        </div>
      </div>

      <div class="card">
        <div class="card-title">Active Nurse Alerts</div>
        <div id="alertsContainer" class="empty-msg">No active alerts.</div>
      </div>
    </section>

    <section class="card">
      <div class="card-title">Recently Acknowledged Alerts</div>
      <div id="resolvedContainer" class="empty-msg">No acknowledged alerts yet.</div>
    </section>
  </main>

  <script>
    const ctx = document.getElementById("vitalsChart").getContext("2d");
    const vitalsChart = new Chart(ctx, {
      type: "line",
      data: {
        labels: [],
        datasets: [
          { label: "Heart Rate (bpm)", data: [], borderColor: "#38bdf8", tension: 0.25, yAxisID: "y" },
          { label: "SpO2 (%)", data: [], borderColor: "#22c55e", tension: 0.25, yAxisID: "y" },
          { label: "Temp (°C)", data: [], borderColor: "#f97316", tension: 0.25, yAxisID: "y1" }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        scales: {
          x: { ticks: { color: "#94a3b8", maxTicksLimit: 8 }, grid: { color: "#1e293b" } },
          y: {
            type: "linear", position: "left", min: 0, max: 140,
            ticks: { color: "#94a3b8" }, grid: { color: "#334155" }
          },
          y1: {
            type: "linear", position: "right", min: 30, max: 42,
            ticks: { color: "#fdba74" }, grid: { drawOnChartArea: false }
          }
        },
        plugins: { legend: { labels: { color: "#f8fafc" } } }
      }
    });

    async function ackAlert(alertId) {
      const res = await fetch(`/api/alerts/${alertId}/acknowledge`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ nurse_id: "Nurse-01", notes: "Checked via dashboard" })
      });
      const data = await res.json();
      if (data.ok) refreshDashboard();
    }

    function badgeClass(type) {
      return `badge b-${type.replace(/\s+/g, "\\ ")}`;
    }

    async function refreshDashboard() {
      try {
        const res = await fetch("/api/dashboard?patient_id=1");
        const data = await res.json();
        if (!data.ok) return;

        const p = data.patient;
        document.getElementById("patientMeta").textContent =
          `${p.full_name || "Patient"} | ${p.room_number} - ${p.bed_number} | Device: ${p.device_id || "N/A"} (${p.device_status || "offline"}) | Last Seen: ${p.last_seen || "Never"}`;

        const mqttPill = document.getElementById("mqttBadge");
        if (data.mqtt.mqtt_connected) {
          mqttPill.textContent = "MQTT: Connected";
          mqttPill.className = "pill pill-ok";
        } else {
          mqttPill.textContent = "MQTT: Disconnected";
          mqttPill.className = "pill pill-bad";
        }

        const r = data.latest_reading;
        const relBadge = document.getElementById("relBadge");
        if (r) {
          document.getElementById("hrVal").innerHTML = `${r.heart_rate ?? "--"} <span style="font-size:1rem;font-weight:400;">bpm</span>`;
          document.getElementById("spo2Val").innerHTML = `${r.oxygen_saturation ?? "--"} <span style="font-size:1rem;font-weight:400;">%</span>`;
          document.getElementById("tempVal").innerHTML = `${r.temperature ?? "--"} <span style="font-size:1rem;font-weight:400;">°C</span>`;

          const bedText = (r.bed_status || "unknown").toUpperCase();
          document.getElementById("bedVal").textContent = bedText;
          document.getElementById("bedSub").textContent =
            bedText === "EMPTY" ? "No bed pressure detected" : "Bed occupancy detected";

          document.getElementById("spo2Sub").textContent = `Signal quality: ${r.signal_quality}`;
          document.getElementById("tempSub").textContent = `Sensor status: ${r.sensor_status}`;
          document.getElementById("hrSub").textContent = `Reliability: ${r.reliability_status}`;

          document.getElementById("diagSignal").textContent = `Signal: ${r.signal_quality}`;
          document.getElementById("diagSensor").textContent = `Sensor Status: ${r.sensor_status}`;
          document.getElementById("diagReliability").textContent = `Reliability: ${r.reliability_status}`;
          document.getElementById("diagRecorded").textContent = `Recorded At: ${r.recorded_at}`;

          if (r.reliability_status === "reliable") {
            relBadge.textContent = "Reading: Reliable";
            relBadge.className = "pill pill-ok";
          } else {
            relBadge.textContent = "Reading: Unreliable / Check Sensor";
            relBadge.className = "pill pill-warn";
          }
        }

        const hist = data.history || [];
        vitalsChart.data.labels = hist.map(x => (x.recorded_at || "").slice(11));
        vitalsChart.data.datasets[0].data = hist.map(x => x.heart_rate);
        vitalsChart.data.datasets[1].data = hist.map(x => x.oxygen_saturation);
        vitalsChart.data.datasets[2].data = hist.map(x => x.temperature);
        vitalsChart.update("none");

        const alerts = data.active_alerts || [];
        const alertsEl = document.getElementById("alertsContainer");
        if (alerts.length === 0) {
          alertsEl.innerHTML = `<div class="empty-msg">No active alerts.</div>`;
        } else {
          let html = `<table><thead><tr><th>Type</th><th>Message</th><th>Time</th><th>Action</th></tr></thead><tbody>`;
          for (const a of alerts) {
            html += `<tr>
              <td><span class="${badgeClass(a.alert_type)}">${a.alert_type}</span></td>
              <td>${a.message}</td>
              <td>${a.created_at}</td>
              <td><button onclick="ackAlert(${a.alert_id})">Acknowledge</button></td>
            </tr>`;
          }
          html += `</tbody></table>`;
          alertsEl.innerHTML = html;
        }

        const resolved = data.resolved_alerts || [];
        const resEl = document.getElementById("resolvedContainer");
        if (resolved.length === 0) {
          resEl.innerHTML = `<div class="empty-msg">No acknowledged alerts yet.</div>`;
        } else {
          let rhtml = `<table><thead><tr><th>Type</th><th>Message</th><th>Resolved At</th><th>Nurse</th></tr></thead><tbody>`;
          for (const item of resolved) {
            rhtml += `<tr>
              <td>${item.alert_type}</td>
              <td>${item.message}</td>
              <td>${item.resolved_at || "-"}</td>
              <td>${item.nurse_id || "-"}</td>
            </tr>`;
          }
          rhtml += `</tbody></table>`;
          resEl.innerHTML = rhtml;
        }

        document.getElementById("lastUpdate").textContent = `Last sync: ${new Date().toLocaleTimeString()}`;
      } catch (err) {
        console.error(err);
      }
    }

    refreshDashboard();
    setInterval(refreshDashboard, 1500);
  </script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(DASHBOARD_HTML)


if __name__ == "__main__":
    t = threading.Thread(target=mqtt_listener_thread, daemon=True)
    t.start()
    app.run(host="0.0.0.0", port=5000, debug=False)