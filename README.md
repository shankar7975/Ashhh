# Ashhh – Smart Electricity Monitoring & Wastage Detection System

Ashhh is a full-stack smart energy monitoring prototype built for hackathons. It combines a **Python FastAPI + SQLite** backend with a **React + Tailwind CSS + Recharts** frontend to monitor appliance consumption, detect electricity wastage, generate smart alerts, calculate electricity bills in Indian Rupees (₹), and provide AI-style rule-based saving recommendations.

## Project Structure

```text
.
├── backend/
│   ├── database.py        # SQLite schema & realistic 30-day sample seeding
│   ├── engine.py          # Wastage detection, alerts, bill calc, AI rules & simulator
│   ├── main.py            # FastAPI REST API endpoints
│   ├── requirements.txt   # Python dependencies
│   ├── test_api.py        # Automated API tests
│   └── *.db               # Auto-created SQLite database
└── frontend/
    ├── index.html
    ├── package.json
    ├── vite.config.js     # Proxies /api to http://127.0.0.1:8000
    └── src/
        ├── api.js
        ├── App.jsx
        ├── components/
        └── pages/
```

## How to Run the Application

### 1. Start the Backend (FastAPI)

Open a terminal in the `backend/` folder:

```powershell
cd backend
.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000
```

- API runs at: `http://127.0.0.1:8000`
- Interactive API docs (Swagger): `http://127.0.0.1:8000/docs`

### 2. Start the Frontend (React + Vite)

Open a second terminal in the `frontend/` folder:

```powershell
cd frontend
npm run dev
```

- Open Ashhh in your browser at: `http://127.0.0.1:5173`

## Key Features Implemented

1. **Dashboard**: Total kWh, estimated bill (₹), today's usage, monthly usage, wastage %, energy-saving score, 7-day trend & category charts, quick device controls, and live Demo Mode simulation.
2. **Device Monitoring**: Covers Lights, Fans, Air Conditioners, Refrigerators, Computers, and Television with live watts, kWh, ₹ cost, ON/OFF controls, and "Add Smart Device".
3. **Wastage Detection & Smart Alerts**: Detects extended runtimes, phantom standby power, daily/monthly budget breaches, and lets you resolve alerts or adjust thresholds.
4. **Electricity Bill Calculator**: Supports both editable flat tariff (₹/kWh) and Indian domestic slab billing, with option to persist your default tariff to SQLite.
5. **Energy Analytics**: Interactive Recharts for daily, weekly, monthly, device-wise, wastage comparison, and energy-saving score trends.
6. **AI Energy Recommendations**: Personalized rule-based suggestions with estimated monthly ₹ & kWh savings and one-click actions.
7. **Energy Saving Tips**: Searchable, filterable practical tips with an interactive home habit checklist.
8. **IoT-Ready Architecture**: `POST /api/iot/ingest` webhook endpoint ready for ESP32 / smart plug hardware telemetry, testable directly from the **About & IoT Ready** page.
