import json
import random
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional


def get_settings_dict(conn: sqlite3.Connection) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM settings WHERE id = 1").fetchone()
    if not row:
        raise ValueError("Settings row missing")
    slabs = json.loads(row["tariff_slabs_json"])
    return {
        "tariff_per_kwh": float(row["tariff_per_kwh"]),
        "fixed_monthly_charge": float(row["fixed_monthly_charge"]),
        "daily_threshold_kwh": float(row["daily_threshold_kwh"]),
        "monthly_threshold_kwh": float(row["monthly_threshold_kwh"]),
        "demo_mode": bool(row["demo_mode"]),
        "tariff_slabs": slabs,
        "updated_at": row["updated_at"],
    }


def calculate_bill(
    units_kwh: float,
    tariff_per_kwh: float,
    fixed_charge: float = 150.0,
    mode: str = "flat",
    slabs: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    units_kwh = max(0.0, float(units_kwh))
    tariff_per_kwh = max(0.0, float(tariff_per_kwh))
    fixed_charge = max(0.0, float(fixed_charge))

    breakdown: List[Dict[str, Any]] = []
    if mode == "slab" and slabs:
        remaining = units_kwh
        prev_limit = 0.0
        energy_cost = 0.0
        for slab in slabs:
            upto = slab.get("upto")
            rate = float(slab.get("rate", tariff_per_kwh))
            label = slab.get("label", "Slab")
            if remaining <= 0:
                breakdown.append({"label": label, "units": 0.0, "rate": rate, "cost": 0.0})
                continue
            if upto is None:
                slab_units = remaining
            else:
                cap = max(0.0, float(upto) - prev_limit)
                slab_units = min(remaining, cap)
                prev_limit = float(upto)
            cost = round(slab_units * rate, 2)
            energy_cost += cost
            remaining -= slab_units
            breakdown.append(
                {
                    "label": label,
                    "units": round(slab_units, 2),
                    "rate": round(rate, 2),
                    "cost": cost,
                }
            )
        energy_cost = round(energy_cost, 2)
    else:
        energy_cost = round(units_kwh * tariff_per_kwh, 2)
        breakdown.append(
            {
                "label": f"Standard Flat Tariff (₹{tariff_per_kwh:.2f}/kWh)",
                "units": round(units_kwh, 2),
                "rate": round(tariff_per_kwh, 2),
                "cost": energy_cost,
            }
        )

    total_bill = round(energy_cost + fixed_charge, 2)
    effective_rate = round(total_bill / units_kwh, 2) if units_kwh > 0 else round(tariff_per_kwh, 2)

    return {
        "units_kwh": round(units_kwh, 2),
        "mode": mode,
        "tariff_per_kwh": round(tariff_per_kwh, 2),
        "fixed_charge": round(fixed_charge, 2),
        "energy_cost": energy_cost,
        "total_estimated_bill": total_bill,
        "effective_rate_per_kwh": effective_rate,
        "breakdown": breakdown,
    }


def compute_device_metrics(row: sqlite3.Row, tariff: float) -> Dict[str, Any]:
    watts = float(row["rated_watts"])
    standby_watts = float(row["standby_watts"])
    status = row["status"]
    hours = float(row["runtime_hours_today"])
    max_h = float(row["max_expected_hours"])
    is_essential = bool(row["is_essential"])

    active_watts = watts if status == "ON" else standby_watts
    active_kwh = (watts / 1000.0) * hours
    standby_kwh = (
        (standby_watts / 1000.0) * max(0.0, 24.0 - hours)
        if standby_watts > 0 and status == "OFF"
        else 0.0
    )
    estimated_kwh_today = round(active_kwh + standby_kwh, 3)

    excess_hours = max(0.0, hours - max_h) if not is_essential else 0.0
    wasted_kwh_today = round((watts / 1000.0) * excess_hours + standby_kwh, 3)

    wastage_reasons: List[str] = []
    if excess_hours > 0.25:
        wastage_reasons.append(
            f"Running {excess_hours:.1f}h beyond expected {max_h:.1f}h daily target"
        )
    if standby_kwh > 0.05:
        wastage_reasons.append(
            f"Drawing {standby_watts:.0f}W phantom standby power while OFF"
        )
    if status == "ON" and watts >= 1000 and hours >= max_h:
        wastage_reasons.append("High-wattage appliance active past optimal runtime")

    return {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "room": row["room"],
        "rated_watts": round(watts, 1),
        "current_watts": round(active_watts, 1),
        "standby_watts": round(standby_watts, 1),
        "status": status,
        "runtime_hours_today": round(hours, 2),
        "max_expected_hours": round(max_h, 2),
        "is_essential": is_essential,
        "energy_rating_stars": int(row["energy_rating_stars"]),
        "iot_node_id": row["iot_node_id"],
        "estimated_kwh_today": estimated_kwh_today,
        "estimated_cost_today": round(estimated_kwh_today * tariff, 2),
        "wasted_kwh_today": wasted_kwh_today,
        "wasted_cost_today": round(wasted_kwh_today * tariff, 2),
        "is_wasting": len(wastage_reasons) > 0,
        "wastage_reasons": wastage_reasons,
        "last_updated": row["last_updated"],
    }


def analyze_wastage(conn: sqlite3.Connection) -> Dict[str, Any]:
    settings = get_settings_dict(conn)
    tariff = settings["tariff_per_kwh"]
    rows = conn.execute("SELECT * FROM devices ORDER BY id").fetchall()
    devices = [compute_device_metrics(r, tariff) for r in rows]

    today_kwh = round(sum(d["estimated_kwh_today"] for d in devices), 3)
    wasted_kwh = round(sum(d["wasted_kwh_today"] for d in devices), 3)
    wastage_pct = round((wasted_kwh / today_kwh) * 100.0, 1) if today_kwh > 0 else 0.0

    threshold_ratio = today_kwh / max(1.0, settings["daily_threshold_kwh"])
    score_penalty = (wastage_pct * 1.45) + max(0.0, (threshold_ratio - 0.85) * 20.0)
    energy_score = int(max(15, min(98, round(100.0 - score_penalty))))

    wasting_devices = [d for d in devices if d["is_wasting"]]
    high_consumption_devices = [
        d for d in devices if d["estimated_kwh_today"] >= max(2.5, today_kwh * 0.25)
    ]

    daily_savings_inr = round(wasted_kwh * tariff, 2)
    monthly_savings_kwh = round(wasted_kwh * 30.0, 2)
    monthly_savings_inr = round(daily_savings_inr * 30.0, 2)

    return {
        "today_kwh": today_kwh,
        "wasted_kwh_today": wasted_kwh,
        "efficient_kwh_today": round(max(0.0, today_kwh - wasted_kwh), 3),
        "wastage_percentage": wastage_pct,
        "energy_saving_score": energy_score,
        "possible_daily_savings_kwh": wasted_kwh,
        "possible_daily_savings_inr": daily_savings_inr,
        "possible_monthly_savings_kwh": monthly_savings_kwh,
        "possible_monthly_savings_inr": monthly_savings_inr,
        "wasting_devices": wasting_devices,
        "high_consumption_devices": high_consumption_devices,
        "all_devices": devices,
    }


def scan_and_sync_alerts(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    now_iso = datetime.now().isoformat(timespec="seconds")
    settings = get_settings_dict(conn)
    tariff = settings["tariff_per_kwh"]
    wastage = analyze_wastage(conn)

    month_row = conn.execute(
        "SELECT COALESCE(SUM(kwh), 0) as total_kwh FROM consumption_records"
    ).fetchone()
    monthly_kwh = float(month_row["total_kwh"])

    desired_alerts: List[Dict[str, Any]] = []

    if wastage["today_kwh"] > settings["daily_threshold_kwh"]:
        excess = wastage["today_kwh"] - settings["daily_threshold_kwh"]
        desired_alerts.append(
            {
                "device_id": None,
                "alert_type": "high_consumption",
                "severity": "critical",
                "title": "Daily Electricity Threshold Exceeded",
                "message": (
                    f"Today's usage ({wastage['today_kwh']:.2f} kWh) exceeded your "
                    f"{settings['daily_threshold_kwh']:.1f} kWh daily limit by {excess:.2f} kWh "
                    f"(₹{excess * tariff:.2f} extra)."
                ),
                "wasted_kwh": round(excess, 3),
            }
        )

    if monthly_kwh > settings["monthly_threshold_kwh"]:
        over = monthly_kwh - settings["monthly_threshold_kwh"]
        desired_alerts.append(
            {
                "device_id": None,
                "alert_type": "monthly_projection",
                "severity": "warning",
                "title": "Monthly Consumption Above Target",
                "message": (
                    f"30-day consumption reached {monthly_kwh:.1f} kWh against your "
                    f"{settings['monthly_threshold_kwh']:.0f} kWh budget (+{over:.1f} kWh). "
                    f"Estimated bill is ₹{monthly_kwh * tariff + settings['fixed_monthly_charge']:.0f}."
                ),
                "wasted_kwh": round(over, 2),
            }
        )

    for dev in wastage["all_devices"]:
        if dev["is_essential"]:
            continue
        excess_h = dev["runtime_hours_today"] - dev["max_expected_hours"]
        if excess_h > 0.25:
            sev = "critical" if (dev["rated_watts"] >= 1000 or excess_h >= 4.0) else "warning"
            state_note = "currently ON" if dev["status"] == "ON" else "already ran overtime today"
            desired_alerts.append(
                {
                    "device_id": dev["id"],
                    "alert_type": "long_runtime",
                    "severity": sev,
                    "title": f"Extended Runtime: {dev['name']}",
                    "message": (
                        f"{dev['name']} ({dev['room']}) has run {dev['runtime_hours_today']:.1f}h today "
                        f"(expected ≤ {dev['max_expected_hours']:.1f}h) and is {state_note}. "
                        f"Wasting ~{dev['wasted_kwh_today']:.2f} kWh (₹{dev['wasted_cost_today']:.2f})."
                    ),
                    "wasted_kwh": dev["wasted_kwh_today"],
                }
            )
        if dev["status"] == "OFF" and dev["standby_watts"] >= 10:
            standby_kwh = round((dev["standby_watts"] / 1000.0) * max(0.0, 24.0 - dev["runtime_hours_today"]), 3)
            desired_alerts.append(
                {
                    "device_id": dev["id"],
                    "alert_type": "standby_waste",
                    "severity": "info",
                    "title": f"Standby Power Drain: {dev['name']}",
                    "message": (
                        f"{dev['name']} is OFF but drawing {dev['standby_watts']:.0f}W phantom standby load "
                        f"(~{standby_kwh:.2f} kWh/day). Switch off the wall socket to save ₹{standby_kwh * tariff * 30:.0f}/month."
                    ),
                    "wasted_kwh": standby_kwh,
                }
            )

    active_keys = set()
    for item in desired_alerts:
        key = (item["device_id"], item["alert_type"])
        active_keys.add(key)

        if item["device_id"] is None:
            existing = conn.execute(
                "SELECT id FROM alerts WHERE device_id IS NULL AND alert_type = ? AND is_resolved = 0",
                (item["alert_type"],),
            ).fetchone()
        else:
            existing = conn.execute(
                "SELECT id FROM alerts WHERE device_id = ? AND alert_type = ? AND is_resolved = 0",
                (item["device_id"], item["alert_type"]),
            ).fetchone()

        if existing:
            conn.execute(
                "UPDATE alerts SET severity = ?, title = ?, message = ?, wasted_kwh = ? WHERE id = ?",
                (item["severity"], item["title"], item["message"], item["wasted_kwh"], existing["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO alerts (device_id, alert_type, severity, title, message, wasted_kwh, is_resolved, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (item["device_id"], item["alert_type"], item["severity"], item["title"], item["message"], item["wasted_kwh"], now_iso),
            )

    unresolved = conn.execute("SELECT id, device_id, alert_type FROM alerts WHERE is_resolved = 0").fetchall()
    for row in unresolved:
        if (row["device_id"], row["alert_type"]) not in active_keys:
            conn.execute("UPDATE alerts SET is_resolved = 1 WHERE id = ?", (row["id"],))

    rows = conn.execute(
        """
        SELECT a.*, d.name AS device_name, d.category AS device_category
        FROM alerts a
        LEFT JOIN devices d ON a.device_id = d.id
        ORDER BY a.is_resolved ASC,
                 CASE a.severity WHEN 'critical' THEN 1 WHEN 'warning' THEN 2 ELSE 3 END,
                 a.id DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def generate_recommendations(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    settings = get_settings_dict(conn)
    tariff = settings["tariff_per_kwh"]
    wastage = analyze_wastage(conn)
    devices = wastage["all_devices"]

    recs: List[Dict[str, Any]] = []

    lights_wasting = [
        d for d in devices if d["category"] == "Lights" and d["status"] == "ON" and d["runtime_hours_today"] > d["max_expected_hours"]
    ]
    if lights_wasting:
        total_w = sum(d["rated_watts"] for d in lights_wasting)
        saved_kwh_mo = round((total_w / 1000.0) * 4.0 * 30.0, 1)
        recs.append(
            {
                "id": "rec-lights",
                "priority": "high",
                "category": "Lighting Optimization",
                "title": "Switch Off Idle Lights & Enable Motion Timers",
                "description": (
                    f"{len(lights_wasting)} lighting circuit(s) ({', '.join(d['name'] for d in lights_wasting)}) "
                    "are exceeding daily schedules. Turn off unoccupied room lights and add daylight/motion sensors."
                ),
                "estimated_monthly_savings_kwh": saved_kwh_mo,
                "estimated_monthly_savings_inr": round(saved_kwh_mo * tariff, 0),
                "action_device_id": lights_wasting[0]["id"],
            }
        )

    ac_heavy = [
        d for d in devices if d["category"] == "Air Conditioners" and d["runtime_hours_today"] > d["max_expected_hours"]
    ]
    if ac_heavy:
        ac = ac_heavy[0]
        excess_h = max(1.0, ac["runtime_hours_today"] - ac["max_expected_hours"])
        saved_kwh_mo = round((ac["rated_watts"] / 1000.0) * min(excess_h, 3.0) * 30.0, 1)
        recs.append(
            {
                "id": "rec-ac-hours",
                "priority": "high",
                "category": "HVAC & Cooling",
                "title": "Reduce Air Conditioner Operating Hours & Set 24°C",
                "description": (
                    f"{ac['name']} has run {ac['runtime_hours_today']:.1f}h today (target ≤ {ac['max_expected_hours']:.1f}h). "
                    "Raising setpoint from 20°C to 24°C and using sleep timer + ceiling fan cuts AC load by up to 25%."
                ),
                "estimated_monthly_savings_kwh": saved_kwh_mo,
                "estimated_monthly_savings_inr": round(saved_kwh_mo * tariff, 0),
                "action_device_id": ac["id"],
            }
        )

    standby_devs = [d for d in devices if d["standby_watts"] >= 10]
    if standby_devs:
        total_standby_w = sum(d["standby_watts"] for d in standby_devs)
        saved_kwh_mo = round((total_standby_w / 1000.0) * 14.0 * 30.0, 1)
        recs.append(
            {
                "id": "rec-standby",
                "priority": "medium",
                "category": "Standby Power",
                "title": "Eliminate Vampire Standby Power Consumption",
                "description": (
                    f"{len(standby_devs)} appliances ({', '.join(d['name'] for d in standby_devs)}) draw "
                    f"{total_standby_w:.0f}W combined even when OFF. Use a smart power strip to cut mains power overnight."
                ),
                "estimated_monthly_savings_kwh": saved_kwh_mo,
                "estimated_monthly_savings_inr": round(saved_kwh_mo * tariff, 0),
                "action_device_id": standby_devs[0]["id"],
            }
        )

    low_star = [d for d in devices if d["energy_rating_stars"] <= 3]
    if low_star:
        dev = low_star[0]
        saved_kwh_mo = round((dev["rated_watts"] * 0.22 / 1000.0) * 6.0 * 30.0, 1)
        recs.append(
            {
                "id": "rec-efficiency",
                "priority": "medium",
                "category": "Appliance Efficiency",
                "title": f"Upgrade {dev['name']} to 5-Star BEE Inverter Model",
                "description": (
                    f"{dev['name']} is currently {dev['energy_rating_stars']}-Star rated at {dev['rated_watts']:.0f}W. "
                    "Upgrading to a 5-Star inverter unit or cleaning condenser coils lowers power draw by ~22%."
                ),
                "estimated_monthly_savings_kwh": saved_kwh_mo,
                "estimated_monthly_savings_inr": round(saved_kwh_mo * tariff, 0),
                "action_device_id": dev["id"],
            }
        )

    if wastage["high_consumption_devices"]:
        top_dev = max(wastage["high_consumption_devices"], key=lambda x: x["estimated_kwh_today"])
        saved_kwh_mo = round(top_dev["estimated_kwh_today"] * 0.15 * 30.0, 1)
        recs.append(
            {
                "id": "rec-monitor-top",
                "priority": "low" if wastage["wastage_percentage"] < 15 else "high",
                "category": "Peak Load Management",
                "title": f"Schedule Off-Peak Usage for {top_dev['name']}",
                "description": (
                    f"{top_dev['name']} accounts for {top_dev['estimated_kwh_today']:.2f} kWh today. "
                    "Enable automated scheduling rules to prevent simultaneous peak loads."
                ),
                "estimated_monthly_savings_kwh": saved_kwh_mo,
                "estimated_monthly_savings_inr": round(saved_kwh_mo * tariff, 0),
                "action_device_id": top_dev["id"],
            }
        )

    return recs


def simulate_reading_tick(conn: sqlite3.Connection) -> Dict[str, Any]:
    now = datetime.now()
    now_iso = now.isoformat(timespec="seconds")
    today_str = now.strftime("%Y-%m-%d")

    devices = conn.execute("SELECT * FROM devices ORDER BY id").fetchall()
    total_added_kwh = 0.0

    for dev in devices:
        dev_id = dev["id"]
        status = dev["status"]
        rated = float(dev["rated_watts"])
        standby = float(dev["standby_watts"])
        hours = float(dev["runtime_hours_today"])
        max_h = float(dev["max_expected_hours"])

        if status == "ON":
            delta_hours = 0.15
            new_hours = min(24.0, round(hours + delta_hours, 2))
            jitter_watts = round(rated * random.uniform(0.95, 1.06), 1)
            delta_kwh = round((jitter_watts / 1000.0) * delta_hours, 3)
            wasted_delta = delta_kwh if (new_hours > max_h and dev["is_essential"] == 0) else 0.0

            conn.execute(
                "UPDATE devices SET runtime_hours_today = ?, last_updated = ? WHERE id = ?",
                (new_hours, now_iso, dev_id),
            )
        else:
            delta_hours = 0.15
            jitter_watts = round(standby * random.uniform(0.92, 1.08), 1) if standby > 0 else 0.0
            delta_kwh = round((jitter_watts / 1000.0) * delta_hours, 4)
            wasted_delta = delta_kwh

        total_added_kwh += delta_kwh

        today_rec = conn.execute(
            "SELECT id, kwh, wasted_kwh FROM consumption_records WHERE device_id = ? AND date_str = ? ORDER BY id DESC LIMIT 1",
            (dev_id, today_str),
        ).fetchone()
        if today_rec:
            conn.execute(
                "UPDATE consumption_records SET kwh = ?, wasted_kwh = ?, power_watts = ?, timestamp = ? WHERE id = ?",
                (
                    round(float(today_rec["kwh"]) + delta_kwh, 3),
                    round(float(today_rec["wasted_kwh"]) + wasted_delta, 3),
                    jitter_watts,
                    now_iso,
                    today_rec["id"],
                ),
            )
        else:
            conn.execute(
                "INSERT INTO consumption_records (device_id, timestamp, date_str, kwh, wasted_kwh, power_watts, source) VALUES (?, ?, ?, ?, ?, ?, 'simulator')",
                (dev_id, now_iso, today_str, round(delta_kwh, 3), round(wasted_delta, 3), jitter_watts),
            )

    alerts = scan_and_sync_alerts(conn)
    return {
        "simulated_at": now_iso,
        "added_kwh": round(total_added_kwh, 3),
        "active_alerts": len([a for a in alerts if not a["is_resolved"]]),
    }


def get_analytics_payload(conn: sqlite3.Connection) -> Dict[str, Any]:
    settings = get_settings_dict(conn)
    tariff = settings["tariff_per_kwh"]
    now = datetime.now()

    rows_daily = conn.execute(
        """
        SELECT date_str,
               ROUND(SUM(kwh), 2) AS total_kwh,
               ROUND(SUM(wasted_kwh), 2) AS wasted_kwh
        FROM consumption_records
        GROUP BY date_str
        ORDER BY date_str ASC
        """
    ).fetchall()

    daily_series = []
    for r in rows_daily[-14:]:
        total = float(r["total_kwh"])
        wasted = float(r["wasted_kwh"])
        efficient = round(max(0.0, total - wasted), 2)
        score = int(max(20, min(98, round(100 - ((wasted / total) * 100 * 1.4 if total > 0 else 0)))))
        dt_label = datetime.strptime(r["date_str"], "%Y-%m-%d").strftime("%b %d")
        daily_series.append(
            {
                "label": dt_label,
                "date": r["date_str"],
                "total_kwh": total,
                "wasted_kwh": wasted,
                "efficient_kwh": efficient,
                "cost_inr": round(total * tariff, 2),
                "saving_score": score,
            }
        )

    weekly_buckets: Dict[str, Dict[str, float]] = {}
    for r in rows_daily:
        dt = datetime.strptime(r["date_str"], "%Y-%m-%d")
        days_diff = (now.date() - dt.date()).days
        week_idx = max(0, min(3, 3 - (days_diff // 7)))
        w_label = f"Week {week_idx + 1}" if week_idx < 3 else "This Week"
        bucket = weekly_buckets.setdefault(w_label, {"total_kwh": 0.0, "wasted_kwh": 0.0})
        bucket["total_kwh"] += float(r["total_kwh"])
        bucket["wasted_kwh"] += float(r["wasted_kwh"])

    weekly_series = []
    for label, vals in weekly_buckets.items():
        tot = round(vals["total_kwh"], 2)
        wst = round(vals["wasted_kwh"], 2)
        weekly_series.append(
            {
                "label": label,
                "total_kwh": tot,
                "wasted_kwh": wst,
                "efficient_kwh": round(max(0.0, tot - wst), 2),
                "cost_inr": round(tot * tariff, 2),
            }
        )

    current_month_kwh = round(sum(float(r["total_kwh"]) for r in rows_daily), 1)
    current_month_wasted = round(sum(float(r["wasted_kwh"]) for r in rows_daily), 1)
    month_factors = [(-5, 1.08, 0.24), (-4, 1.14, 0.22), (-3, 1.04, 0.19), (-2, 0.96, 0.16), (-1, 0.93, 0.14)]
    monthly_series = []
    for offset, factor, waste_ratio in month_factors:
        m_dt = now.replace(day=1) + timedelta(days=offset * 30)
        tot = round(current_month_kwh * factor, 1)
        wst = round(tot * waste_ratio, 1)
        monthly_series.append(
            {
                "label": m_dt.strftime("%b %Y"),
                "total_kwh": tot,
                "wasted_kwh": wst,
                "efficient_kwh": round(tot - wst, 1),
                "cost_inr": round(tot * tariff, 0),
                "saving_score": int(round(100 - waste_ratio * 140)),
            }
        )
    monthly_series.append(
        {
            "label": now.strftime("%b %Y") + " (Live)",
            "total_kwh": current_month_kwh,
            "wasted_kwh": current_month_wasted,
            "efficient_kwh": round(max(0.0, current_month_kwh - current_month_wasted), 1),
            "cost_inr": round(current_month_kwh * tariff, 0),
            "saving_score": int(
                max(20, min(98, round(100 - ((current_month_wasted / current_month_kwh) * 140 if current_month_kwh > 0 else 0))))
            ),
        }
    )

    wastage = analyze_wastage(conn)
    device_usage = [
        {
            "name": d["name"],
            "short_name": d["name"].split(" ")[0] + " " + d["category"][:5],
            "category": d["category"],
            "kwh": d["estimated_kwh_today"],
            "wasted_kwh": d["wasted_kwh_today"],
            "cost_inr": d["estimated_cost_today"],
            "watts": d["current_watts"],
            "status": d["status"],
        }
        for d in wastage["all_devices"]
    ]

    cat_map: Dict[str, Dict[str, float]] = {}
    for d in wastage["all_devices"]:
        c = cat_map.setdefault(d["category"], {"kwh": 0.0, "wasted_kwh": 0.0, "cost_inr": 0.0})
        c["kwh"] += d["estimated_kwh_today"]
        c["wasted_kwh"] += d["wasted_kwh_today"]
        c["cost_inr"] += d["estimated_cost_today"]

    category_breakdown = [
        {
            "category": k,
            "kwh": round(v["kwh"], 2),
            "wasted_kwh": round(v["wasted_kwh"], 2),
            "cost_inr": round(v["cost_inr"], 2),
        }
        for k, v in cat_map.items()
    ]

    return {
        "daily": daily_series,
        "weekly": weekly_series,
        "monthly": monthly_series,
        "device_usage": device_usage,
        "category_breakdown": category_breakdown,
    }
