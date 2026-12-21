# IoT ICU Patient Monitoring & Nurse Alerting System

An end-to-end IoT ICU monitoring platform built around an **ESP32 (38-Pin DevKit)**, **Mosquitto MQTT**, **MySQL**, and a real-time **Flask + Chart.js Nurse Dashboard**. It tracks patient vitals (Heart Rate, SpO2, Body Temperature, and Bed Occupancy), evaluates sensor reliability to reduce false alarms, and triggers both local (RGB LED + Buzzer) and remote nurse alerts.

The repository includes both **real ESP32 hardware firmware** and a **Wokwi simulation** featuring custom I2C/UART sensor chips.

## System Architecture

![System Architecture](path/to/system_architecture.png)

## Database ERD (`iot_project`)

![Database ERD](path/to/database_erd.png)

## Dataset & Research

To study ICU patient vital signs patterns, clinical risk categories, and realistic alert thresholds, we analyzed two reference datasets and used them to build a custom dataset tailored to our monitoring use case:

| Dataset File | Description |
| :--- | :--- |
| `human_vital_signs_dataset_2024.csv` (from `human_vital_signs_dataset_2024.csv.zip`, ~38.8 MB uncompressed) | Reference dataset used to study normal vs. abnormal human vital signs distributions (Heart Rate, SpO2, Body Temperature). |
| `ICU_Patient_Monitoring_Mortality_Prediction_15000.csv` | Reference ICU dataset used to study critical patient monitoring scenarios and risk patterns. |
| `our_dataset_fixed.csv` | Our custom dataset adapted from the reference datasets to match our ESP32 sensors, reliability states, and nurse alerting use case. |

## Features

* **Real-Time Vital Signs Monitoring:** Heart Rate (BPM), Oxygen Saturation (SpO2 %), Body Temperature (°C), and Bed Occupancy (FSR pressure sensor).
* **Sensor Reliability & Fault Detection:** Automatically distinguishes between genuine clinical deterioration and sensor issues (disconnection, flatline readings, or weak/noisy signals).
* **Multi-Tier Alerting:**
  * **Critical:** Low SpO2 (`< 90%`) with good signal quality, or sustained very high temperature (`>= 39.0°C`).
  * **Warning:** Sustained high temperature (`>= 38.0°C` for 3 consecutive reliable readings).
  * **Sensor Fault:** Disconnected sensor, flatline window reached, or noisy/poor signal quality.
  * **Bed Alert:** No pressure detected on the bed sensor (`empty`).
  * **Connection Alert:** Triggered by the watchdog if no telemetry is received within 15 seconds, or on unexpected broker disconnect.
* **Local Hardware Indicators:** RGB LED and active buzzer on the ESP32 reflect current alert severity in real time.
* **Nurse Web Dashboard:** Auto-refreshing Flask dashboard with live Chart.js trends, MQTT connection badge, reading reliability indicator, active alert queue, and one-click alert acknowledgement.
* **Wokwi Simulation Support:** Includes custom `MAX30102` (I2C) and `BP Monitor` (UART) Wokwi chips for testing without physical hardware.

## Repository Structure

| File | Description |
| :--- | :--- |
| `sketch_dec16a.ino` | Real ESP32 firmware (Wi-Fi, Mosquitto MQTT, MAX30102, DS18B20, FSR, RGB LED, Buzzer). |
| `mqtt_mysql_bridge_esp32_final.py` | Python MQTT-to-MySQL bridge with alert evaluation, fault detection, and offline watchdog. |
| `dashboard.py` | Flask + Chart.js nurse dashboard with live MQTT status and alert acknowledgement API. |
| `our_dataset_fixed.csv` | Custom ICU dataset tailored to our project's sensors and alerting rules. |
| `ICU_Patient_Monitoring_Mortality_Prediction_15000.csv` | Reference ICU patient monitoring dataset. |
| `diagram.json` | Wokwi circuit diagram (ESP32, SSD1306 OLED, MAX30102, BP Monitor, DS18B20, Potentiometer/FSR, Buzzer, RGB LED). |
| `sketch.ino` | Starter Wokwi sketch file. |
| `max30102.chip.c` / `.json` | Custom Wokwi I2C chip simulating MAX30102 (`bpm` and `spo2` sliders). |
| `bp-monitor.chip.c` / `.json` | Custom Wokwi UART chip simulating a Blood Pressure Monitor (`SYS`, `DIA`, `PUL` sliders). |
| `diagram.jpeg` | Hardware wiring reference diagram for ESP32 DevKit V1 (38-Pin). |
| `wokwi-project.txt` | Link to the Wokwi simulation project. |

## Hardware Pinout (Real ESP32 Firmware)

Based on `sketch_dec16a.ino`:

| Component | ESP32 Pin | Notes |
| :--- | :--- | :--- |
| **MAX30102** (SDA / SCL) | `GPIO 21` / `GPIO 22` | I2C (`Wire.begin(21, 22)`) |
| **DS18B20** (DQ) | `GPIO 4` | Requires `4.7kΩ` pull-up resistor to `3.3V` |
| **FSR Bed Sensor** (SIG) | `GPIO 34` | Analog input (`12-bit` ADC) |
| **RGB LED** (R / G / B) | `GPIO 25` / `26` / `27` | Common cathode, `220Ω` resistors in series |
| **Active Buzzer** | `GPIO 14` | Driven `HIGH` on `Critical` alerts |

> **Note:** The Wokwi `diagram.json` uses a slightly different pin mapping for the RGB LED (`GPIO 26/27/14`) and Buzzer (`GPIO 25`), and adds an SSD1306 OLED (`0x3C`) plus the UART BP Monitor (`TX -> GPIO 16`, `RX -> GPIO 17`).

## MQTT Topics & Payloads

* **Broker:** Mosquitto on port `1883`
* **QoS:** `1`

### 1. Vitals (`icu/room1/vitals`)

Published by the ESP32 every 2 seconds:

```json
{
  "device_id": "ESP32-38P-01",
  "patient_id": 1,
  "heart_rate": 78,
  "oxygen_saturation": 98.0,
  "temperature": 36.8,
  "fsr_raw": 1240,
  "bed_status": "occupied",
  "signal_quality": "good",
  "sensor_status": "ok"
}
```

### 2. Device Status (`icu/room1/status`)

Uses MQTT Last Will and Testament (LWT) with retained messages:

```json
{ "device_id": "ESP32-38P-01", "status": "online" }
```

### 3. Alerts (`icu/room1/alerts`)

Published by `mqtt_mysql_bridge_esp32_final.py` whenever an alert rule triggers:

```json
{
  "reading_id": 42,
  "device_id": "ESP32-38P-01",
  "patient_id": 1,
  "alert_type": "Critical",
  "message": "Possible patient deterioration: low SpO2 (86.0%) with good signal",
  "timestamp": "2026-12-21 18:30:00"
}
```

## Prerequisites & Setup

### 1. Mosquitto MQTT Broker

Install and start [Eclipse Mosquitto](https://mosquitto.org/) on your host machine (port `1883`). If your ESP32 connects over Wi-Fi/LAN, ensure `mosquitto.conf` allows remote connections:

```conf
listener 1883 0.0.0.0
allow_anonymous true
```

### 2. MySQL Database

Create the `iot_project` database (e.g., via phpMyAdmin or MySQL CLI) matching the **Database ERD** above:

* `patients` (`patient_id`, `full_name`, `room_number`, `bed_number`)
* `devices` (`device_id`, `patient_id`, `room_number`, `bed_number`, `status`, `last_seen`, `firmware_version`)
* `sensor_readings` (`reading_id`, `patient_id`, `device_id`, `heart_rate`, `oxygen_saturation`, `temperature`, `bed_status`, `signal_quality`, `sensor_status`, `reliability_status`, `dataset_risk_category`, `recorded_at`)
* `alerts` (`alert_id`, `patient_id`, `device_id`, `reading_id`, `alert_type`, `message`, `is_resolved`, `resolved_at`, `created_at`)
* `alert_acknowledgements` (`acknowledgement_id`, `alert_id`, `nurse_id`, `notes`, `acknowledgement_time`)

Update `MYSQL_CONFIG` in both `mqtt_mysql_bridge_esp32_final.py` and `dashboard.py` if your credentials differ from the defaults (`root`, empty password, `127.0.0.1:3306`).

### 3. Python Dependencies

```bash
pip install flask paho-mqtt mysql-connector-python pandas
```

### 4. ESP32 Firmware (`sketch_dec16a.ino`)

1. Open `sketch_dec16a.ino` in the Arduino IDE.
2. Install required libraries:
   * `PubSubClient`
   * `OneWire`
   * `DallasTemperature`
   * `SparkFun MAX3010x Pulse and Proximity Sensor Library` (`MAX30105.h`, `spo2_algorithm.h`)
3. Update `WIFI_SSID`, `WIFI_PASS`, and `MQTT_SERVER` to match your network and Mosquitto broker IP.
4. Flash to your **ESP32 DevKit**.

## Running the System

1. **Start Mosquitto** and **MySQL**.
2. **Start the MQTT-to-MySQL Bridge:**
   ```bash
   python mqtt_mysql_bridge_esp32_final.py
   ```
3. **Start the Nurse Dashboard:**
   ```bash
   python dashboard.py
   ```
4. Open your browser at:
   ```text
   http://localhost:5000
   ```

## Wokwi Simulation

You can simulate the hardware layout online using the project link in `wokwi-project.txt`:

* https://wokwi.com/projects/481587132646648833

The simulation includes interactive sliders for:
* **MAX30102 Sensor:** Heart Rate (`40–200 BPM`) and SpO2 (`70–100%`)
* **BP Monitor (UART):** Systolic (`70–200 mmHg`), Diastolic (`40–130 mmHg`), and Pulse (`40–180 BPM`)
* **DS18B20:** Body Temperature
* **Potentiometer (`fsr_sim`):** Simulates FSR bed pressure

## Configuration Tips

* **ESP32 Thresholds (`sketch_dec16a.ino`):** Adjust `FSR_OCCUPIED_THRESHOLD`, `SPO2_LOW_THRESHOLD`, `TEMP_HIGH_THRESHOLD`, and `PUBLISH_INTERVAL_MS`.
* **Bridge Rules (`mqtt_mysql_bridge_esp32_final.py`):** Adjust `TEMP_SUSTAINED_COUNT`, `FLATLINE_WINDOW`, and `DEVICE_TIMEOUT_SEC`.
* **Status Alignment:** Note that `sketch_dec16a.ino` emits `"sensor_status": "fault"` when a sensor fails, while the Python bridge expects `"ok"`, `"flatline"`, `"disconnected"`, or `"noisy"`. Aligning those values is recommended if you want `fault` readings flagged identically in MySQL.
