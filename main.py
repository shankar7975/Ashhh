import hmac
import json
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from auth import (
    create_user_session,
    extract_bearer_token,
    get_current_user,
    hash_password,
    hash_token,
    normalize_and_validate_email,
    serialize_user,
    validate_password_strength,
    validate_phone,
    verify_password,
)
from database import db_session, init_db, seed_if_empty
from engine import (
    analyze_wastage,
    calculate_bill,
    compute_device_metrics,
    generate_recommendations,
    get_analytics_payload,
    get_settings_dict,
    scan_and_sync_alerts,
    simulate_reading_tick,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with db_session() as conn:
        scan_and_sync_alerts(conn)
    yield


app = FastAPI(
    title="Ashhh API",
    description="Smart Electricity Monitoring and Wastage Detection System",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class DeviceStatusUpdate(BaseModel):
    status: Literal["ON", "OFF"]


class DeviceCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    category: Literal[
        "Lights",
        "Fans",
        "Air Conditioners",
        "Refrigerators",
        "Computers",
        "Television",
    ]
    room: str = Field(..., min_length=2, max_length=50)
    rated_watts: float = Field(..., gt=0, le=15000)
    standby_watts: float = Field(0.0, ge=0, le=500)
    max_expected_hours: float = Field(6.0, gt=0, le=24)
    is_essential: bool = False
    energy_rating_stars: int = Field(4, ge=1, le=5)


class ConsumptionRecordIn(BaseModel):
    device_id: int
    kwh: float = Field(..., ge=0)
    power_watts: Optional[float] = Field(None, ge=0)
    wasted_kwh: float = Field(0.0, ge=0)
    source: str = "manual"


class IoTIngestIn(BaseModel):
    iot_node_id: str
    power_watts: float = Field(..., ge=0)
    kwh_delta: float = Field(..., ge=0)
    status: Optional[Literal["ON", "OFF"]] = None


class BillCalcRequest(BaseModel):
    units_kwh: float = Field(..., ge=0, le=100000)
    tariff_per_kwh: Optional[float] = Field(None, ge=0, le=100)
    fixed_charge: Optional[float] = Field(None, ge=0, le=10000)
    mode: Literal["flat", "slab"] = "flat"


class SettingsUpdate(BaseModel):
    tariff_per_kwh: Optional[float] = Field(None, gt=0, le=100)
    fixed_monthly_charge: Optional[float] = Field(None, ge=0, le=10000)
    daily_threshold_kwh: Optional[float] = Field(None, gt=0, le=500)
    monthly_threshold_kwh: Optional[float] = Field(None, gt=0, le=20000)
    demo_mode: Optional[bool] = None
    tariff_slabs: Optional[List[Dict[str, Any]]] = None


class ScenarioRequest(BaseModel):
    scenario: Literal["wastage_spike", "eco_optimal", "reset"]


class RegisterRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=150)
    phone: str = Field(..., min_length=7, max_length=25)
    password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=150)
    password: str = Field(..., min_length=1, max_length=128)
    remember_me: bool = False


class ForgotPasswordRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=150)


class ResetPasswordRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=150)
    code: str = Field(..., min_length=6, max_length=12)
    new_password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)


@app.get("/api/health")
def health_check() -> Dict[str, str]:
    return {"status": "ok", "service": "Ashhh API", "timestamp": datetime.now().isoformat(timespec="seconds")}


@app.post("/api/auth/register", status_code=201)
def register_user(payload: RegisterRequest) -> Dict[str, Any]:
    full_name = payload.full_name.strip()
    if len(full_name) < 2:
        raise HTTPException(status_code=422, detail="Full name must be at least 2 characters.")
    email = normalize_and_validate_email(payload.email)
    phone = validate_phone(payload.phone)
    validate_password_strength(payload.password)
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=422, detail="Passwords do not match.")

    now_iso = datetime.now().isoformat(timespec="seconds")
    pw_hash = hash_password(payload.password)

    with db_session() as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            raise HTTPException(
                status_code=409,
                detail="An account with this email address already exists.",
            )

        cur = conn.execute(
            """
            INSERT INTO users (full_name, email, phone, password_hash, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (full_name, email, phone, pw_hash, now_iso),
        )
        user_id = cur.lastrowid
        user_row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        session = create_user_session(conn, user_id, remember_me=False)

        return {
            "message": "Account created successfully! Welcome to Ashhh.",
            "token": session["token"],
            "expires_at": session["expires_at"],
            "user": serialize_user(user_row),
        }


@app.post("/api/auth/login")
def login_user(payload: LoginRequest) -> Dict[str, Any]:
    email = normalize_and_validate_email(payload.email)
    with db_session() as conn:
        user_row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not user_row or not verify_password(payload.password, user_row["password_hash"]):
            raise HTTPException(
                status_code=401,
                detail="Invalid email address or password.",
            )

        session = create_user_session(conn, user_row["id"], remember_me=payload.remember_me)
        return {
            "message": "Signed in successfully.",
            "token": session["token"],
            "expires_at": session["expires_at"],
            "user": serialize_user(user_row),
        }


@app.post("/api/auth/logout")
def logout_user(authorization: Optional[str] = Header(default=None)) -> Dict[str, str]:
    raw_token = extract_bearer_token(authorization)
    token_digest = hash_token(raw_token)
    with db_session() as conn:
        conn.execute("DELETE FROM user_sessions WHERE token_hash = ?", (token_digest,))
    return {"message": "Signed out successfully."}


@app.get("/api/auth/me")
def get_me(current_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return {"user": current_user}


@app.post("/api/auth/forgot-password")
def forgot_password(payload: ForgotPasswordRequest) -> Dict[str, Any]:
    email = normalize_and_validate_email(payload.email)
    now = datetime.now()
    now_iso = now.isoformat(timespec="seconds")
    expires_at = (now + timedelta(minutes=15)).isoformat(timespec="seconds")

    with db_session() as conn:
        user_row = conn.execute("SELECT id, email FROM users WHERE email = ?", (email,)).fetchone()
        if not user_row:
            return {
                "message": "If an account with that email exists, a 6-digit verification code has been issued.",
                "code_issued": False,
                "expires_in_minutes": 15,
            }

        conn.execute(
            "UPDATE password_reset_tokens SET used = 1 WHERE user_id = ? AND used = 0",
            (user_row["id"],),
        )
        code = f"{secrets.randbelow(1_000_000):06d}"
        code_digest = hash_token(f"{user_row['id']}:{code}")

        conn.execute(
            """
            INSERT INTO password_reset_tokens (user_id, code_hash, expires_at, used, created_at)
            VALUES (?, ?, ?, 0, ?)
            """,
            (user_row["id"], code_digest, expires_at, now_iso),
        )

        return {
            "message": "A 6-digit verification code has been generated for your account.",
            "code_issued": True,
            "demo_verification_code": code,
            "expires_in_minutes": 15,
        }


@app.post("/api/auth/reset-password")
def reset_password(payload: ResetPasswordRequest) -> Dict[str, str]:
    email = normalize_and_validate_email(payload.email)
    validate_password_strength(payload.new_password)
    if payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=422, detail="Passwords do not match.")

    now_iso = datetime.now().isoformat(timespec="seconds")
    code_clean = payload.code.strip()

    with db_session() as conn:
        user_row = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if not user_row:
            raise HTTPException(status_code=400, detail="Invalid or expired verification code.")

        token_row = conn.execute(
            """
            SELECT * FROM password_reset_tokens
            WHERE user_id = ? AND used = 0
            ORDER BY id DESC LIMIT 1
            """,
            (user_row["id"],),
        ).fetchone()

        if not token_row or token_row["expires_at"] <= now_iso:
            raise HTTPException(status_code=400, detail="Invalid or expired verification code.")

        expected_digest = hash_token(f"{user_row['id']}:{code_clean}")
        if not hmac.compare_digest(expected_digest, token_row["code_hash"]):
            raise HTTPException(status_code=400, detail="Invalid or expired verification code.")

        new_hash = hash_password(payload.new_password)
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (new_hash, user_row["id"]))
        conn.execute("UPDATE password_reset_tokens SET used = 1 WHERE id = ?", (token_row["id"],))
        conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (user_row["id"],))

    return {"message": "Password reset successful. Please sign in with your new password."}


@app.get("/api/dashboard")
def get_dashboard(_: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        settings = get_settings_dict(conn)
        tariff = settings["tariff_per_kwh"]
        wastage = analyze_wastage(conn)
        alerts = scan_and_sync_alerts(conn)
        analytics = get_analytics_payload(conn)

        month_row = conn.execute(
            "SELECT COALESCE(SUM(kwh), 0) AS total_kwh, COALESCE(SUM(wasted_kwh), 0) AS wasted_kwh FROM consumption_records"
        ).fetchone()
        monthly_kwh = round(float(month_row["total_kwh"]), 2)
        monthly_wasted = round(float(month_row["wasted_kwh"]), 2)

        bill_summary = calculate_bill(
            units_kwh=monthly_kwh,
            tariff_per_kwh=tariff,
            fixed_charge=settings["fixed_monthly_charge"],
            mode="flat",
            slabs=settings["tariff_slabs"],
        )

        active_devices_count = sum(1 for d in wastage["all_devices"] if d["status"] == "ON")
        live_load_watts = round(sum(d["current_watts"] for d in wastage["all_devices"]), 1)

        return {
            "summary": {
                "total_consumption_kwh": monthly_kwh,
                "today_consumption_kwh": wastage["today_kwh"],
                "monthly_consumption_kwh": monthly_kwh,
                "estimated_monthly_bill_inr": bill_summary["total_estimated_bill"],
                "estimated_today_cost_inr": round(wastage["today_kwh"] * tariff, 2),
                "wastage_percentage": wastage["wastage_percentage"],
                "wasted_kwh_today": wastage["wasted_kwh_today"],
                "monthly_wasted_kwh": monthly_wasted,
                "possible_monthly_savings_inr": wastage["possible_monthly_savings_inr"],
                "energy_saving_score": wastage["energy_saving_score"],
                "live_load_watts": live_load_watts,
                "active_devices_count": active_devices_count,
                "total_devices_count": len(wastage["all_devices"]),
                "active_alerts_count": sum(1 for a in alerts if not a["is_resolved"]),
                "tariff_per_kwh": tariff,
                "demo_mode": settings["demo_mode"],
            },
            "devices": wastage["all_devices"],
            "alerts": [a for a in alerts if not a["is_resolved"]][:6],
            "daily_trend": analytics["daily"][-7:],
            "category_breakdown": analytics["category_breakdown"],
        }


@app.get("/api/devices")
def list_devices(_: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        settings = get_settings_dict(conn)
        rows = conn.execute("SELECT * FROM devices ORDER BY id").fetchall()
        devices = [compute_device_metrics(r, settings["tariff_per_kwh"]) for r in rows]
        return {"devices": devices, "tariff_per_kwh": settings["tariff_per_kwh"]}


@app.post("/api/devices", status_code=201)
def create_device(payload: DeviceCreate, _: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    now_iso = datetime.now().isoformat(timespec="seconds")
    with db_session() as conn:
        next_num = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM devices").fetchone()[0]
        iot_node_id = f"WW-NODE-{next_num:02d}"
        cur = conn.execute(
            """
            INSERT INTO devices (
                name, category, room, rated_watts, standby_watts,
                status, runtime_hours_today, max_expected_hours,
                is_essential, energy_rating_stars, iot_node_id, last_updated
            ) VALUES (?, ?, ?, ?, ?, 'ON', 1.0, ?, ?, ?, ?, ?)
            """,
            (
                payload.name.strip(),
                payload.category,
                payload.room.strip(),
                payload.rated_watts,
                payload.standby_watts,
                payload.max_expected_hours,
                1 if payload.is_essential else 0,
                payload.energy_rating_stars,
                iot_node_id,
                now_iso,
            ),
        )
        new_id = cur.lastrowid
        today_str = datetime.now().strftime("%Y-%m-%d")
        init_kwh = round(payload.rated_watts / 1000.0, 3)
        conn.execute(
            """
            INSERT INTO consumption_records (device_id, timestamp, date_str, kwh, wasted_kwh, power_watts, source)
            VALUES (?, ?, ?, ?, 0.0, ?, 'manual')
            """,
            (new_id, now_iso, today_str, init_kwh, payload.rated_watts),
        )
        settings = get_settings_dict(conn)
        row = conn.execute("SELECT * FROM devices WHERE id = ?", (new_id,)).fetchone()
        scan_and_sync_alerts(conn)
        return {"device": compute_device_metrics(row, settings["tariff_per_kwh"])}


@app.patch("/api/devices/{device_id}/status")
def update_device_status(device_id: int, payload: DeviceStatusUpdate, _: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    now_iso = datetime.now().isoformat(timespec="seconds")
    with db_session() as conn:
        row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Device not found")
        conn.execute(
            "UPDATE devices SET status = ?, last_updated = ? WHERE id = ?",
            (payload.status, now_iso, device_id),
        )
        updated = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        settings = get_settings_dict(conn)
        scan_and_sync_alerts(conn)
        return {"device": compute_device_metrics(updated, settings["tariff_per_kwh"])}


@app.post("/api/devices/{device_id}/toggle")
def toggle_device(device_id: int, _: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    now_iso = datetime.now().isoformat(timespec="seconds")
    with db_session() as conn:
        row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Device not found")
        new_status = "OFF" if row["status"] == "ON" else "ON"
        conn.execute(
            "UPDATE devices SET status = ?, last_updated = ? WHERE id = ?",
            (new_status, now_iso, device_id),
        )
        updated = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        settings = get_settings_dict(conn)
        scan_and_sync_alerts(conn)
        return {"device": compute_device_metrics(updated, settings["tariff_per_kwh"])}


@app.post("/api/consumption", status_code=201)
def record_consumption(payload: ConsumptionRecordIn, _: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    now = datetime.now()
    now_iso = now.isoformat(timespec="seconds")
    date_str = now.strftime("%Y-%m-%d")
    with db_session() as conn:
        dev = conn.execute("SELECT * FROM devices WHERE id = ?", (payload.device_id,)).fetchone()
        if not dev:
            raise HTTPException(status_code=404, detail="Device not found")
        watts = payload.power_watts if payload.power_watts is not None else float(dev["rated_watts"])
        conn.execute(
            """
            INSERT INTO consumption_records (device_id, timestamp, date_str, kwh, wasted_kwh, power_watts, source)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (payload.device_id, now_iso, date_str, payload.kwh, payload.wasted_kwh, watts, payload.source),
        )
        added_hours = payload.kwh / max(0.05, float(dev["rated_watts"]) / 1000.0)
        new_hours = min(24.0, round(float(dev["runtime_hours_today"]) + added_hours, 2))
        conn.execute(
            "UPDATE devices SET runtime_hours_today = ?, last_updated = ? WHERE id = ?",
            (new_hours, now_iso, payload.device_id),
        )
        alerts = scan_and_sync_alerts(conn)
        return {"recorded": True, "active_alerts": len([a for a in alerts if not a["is_resolved"]])}


@app.post("/api/iot/ingest")
def iot_hardware_ingest(payload: IoTIngestIn, _: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    now = datetime.now()
    now_iso = now.isoformat(timespec="seconds")
    date_str = now.strftime("%Y-%m-%d")
    with db_session() as conn:
        dev = conn.execute("SELECT * FROM devices WHERE iot_node_id = ?", (payload.iot_node_id,)).fetchone()
        if not dev:
            raise HTTPException(status_code=404, detail=f"Unknown IoT node {payload.iot_node_id}")
        new_status = payload.status or ("ON" if payload.power_watts > float(dev["standby_watts"]) + 5 else "OFF")
        conn.execute(
            "UPDATE devices SET status = ?, last_updated = ? WHERE id = ?",
            (new_status, now_iso, dev["id"]),
        )
        conn.execute(
            """
            INSERT INTO consumption_records (device_id, timestamp, date_str, kwh, wasted_kwh, power_watts, source)
            VALUES (?, ?, ?, ?, 0.0, ?, 'iot_webhook')
            """,
            (dev["id"], now_iso, date_str, payload.kwh_delta, payload.power_watts),
        )
        scan_and_sync_alerts(conn)
        return {"ingested": True, "device_id": dev["id"], "iot_node_id": payload.iot_node_id}


@app.get("/api/wastage")
def get_wastage_report(_: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        return analyze_wastage(conn)


@app.get("/api/alerts")
def list_alerts(_: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        alerts = scan_and_sync_alerts(conn)
        return {
            "alerts": alerts,
            "unresolved_count": sum(1 for a in alerts if not a["is_resolved"]),
        }


@app.post("/api/alerts/scan")
def trigger_alert_scan(_: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        alerts = scan_and_sync_alerts(conn)
        return {
            "scanned": True,
            "alerts": alerts,
            "unresolved_count": sum(1 for a in alerts if not a["is_resolved"]),
        }


@app.patch("/api/alerts/{alert_id}/resolve")
def resolve_alert(alert_id: int, _: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT id FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Alert not found")
        conn.execute("UPDATE alerts SET is_resolved = 1 WHERE id = ?", (alert_id,))
        return {"resolved": True, "alert_id": alert_id}


@app.post("/api/bill/calculate")
def api_calculate_bill(payload: BillCalcRequest, _: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        settings = get_settings_dict(conn)
        tariff = payload.tariff_per_kwh if payload.tariff_per_kwh is not None else settings["tariff_per_kwh"]
        fixed = payload.fixed_charge if payload.fixed_charge is not None else settings["fixed_monthly_charge"]
        return calculate_bill(
            units_kwh=payload.units_kwh,
            tariff_per_kwh=tariff,
            fixed_charge=fixed,
            mode=payload.mode,
            slabs=settings["tariff_slabs"],
        )


@app.get("/api/analytics")
def get_analytics(_: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        return get_analytics_payload(conn)


@app.get("/api/recommendations")
def get_recommendations(_: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        recs = generate_recommendations(conn)
        total_savings_kwh = round(sum(r["estimated_monthly_savings_kwh"] for r in recs), 1)
        total_savings_inr = round(sum(r["estimated_monthly_savings_inr"] for r in recs), 0)
        return {
            "recommendations": recs,
            "total_potential_monthly_savings_kwh": total_savings_kwh,
            "total_potential_monthly_savings_inr": total_savings_inr,
        }


@app.get("/api/settings")
def get_settings(_: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        return get_settings_dict(conn)


@app.put("/api/settings")
def update_settings(payload: SettingsUpdate, _: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    now_iso = datetime.now().isoformat(timespec="seconds")
    with db_session() as conn:
        current = get_settings_dict(conn)
        new_tariff = payload.tariff_per_kwh if payload.tariff_per_kwh is not None else current["tariff_per_kwh"]
        new_fixed = (
            payload.fixed_monthly_charge
            if payload.fixed_monthly_charge is not None
            else current["fixed_monthly_charge"]
        )
        new_daily = (
            payload.daily_threshold_kwh
            if payload.daily_threshold_kwh is not None
            else current["daily_threshold_kwh"]
        )
        new_monthly = (
            payload.monthly_threshold_kwh
            if payload.monthly_threshold_kwh is not None
            else current["monthly_threshold_kwh"]
        )
        new_demo = (
            1 if payload.demo_mode else 0
        ) if payload.demo_mode is not None else (1 if current["demo_mode"] else 0)
        new_slabs = payload.tariff_slabs if payload.tariff_slabs is not None else current["tariff_slabs"]

        conn.execute(
            """
            UPDATE settings
            SET tariff_per_kwh = ?, fixed_monthly_charge = ?,
                daily_threshold_kwh = ?, monthly_threshold_kwh = ?,
                demo_mode = ?, tariff_slabs_json = ?, updated_at = ?
            WHERE id = 1
            """,
            (new_tariff, new_fixed, new_daily, new_monthly, new_demo, json.dumps(new_slabs), now_iso),
        )
        scan_and_sync_alerts(conn)
        return get_settings_dict(conn)


@app.post("/api/simulate/tick")
def run_simulation_tick(_: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        return simulate_reading_tick(conn)


@app.post("/api/demo/scenario")
def apply_demo_scenario(payload: ScenarioRequest, _: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    now_iso = datetime.now().isoformat(timespec="seconds")
    if payload.scenario == "reset":
        seed_if_empty(force_reset=True)
        with db_session() as conn:
            alerts = scan_and_sync_alerts(conn)
        return {"scenario": "reset", "active_alerts": len([a for a in alerts if not a["is_resolved"]])}

    with db_session() as conn:
        if payload.scenario == "wastage_spike":
            conn.execute(
                "UPDATE devices SET status = 'ON', runtime_hours_today = max_expected_hours + 5.5, last_updated = ? WHERE is_essential = 0",
                (now_iso,),
            )
        elif payload.scenario == "eco_optimal":
            conn.execute(
                "UPDATE devices SET status = CASE WHEN is_essential = 1 THEN 'ON' ELSE 'OFF' END, runtime_hours_today = MIN(runtime_hours_today, max_expected_hours * 0.7), last_updated = ?",
                (now_iso,),
            )
        alerts = scan_and_sync_alerts(conn)
        return {"scenario": payload.scenario, "active_alerts": len([a for a in alerts if not a["is_resolved"]])}
@app.get("/")
def home():
    return {"message": "WattWise Backend is Running!"}