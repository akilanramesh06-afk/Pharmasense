"""
PharmaSense — Flask Backend
Run: python app.py
Requires: pip install flask flask-cors pymysql python-dotenv
"""

from flask import Flask, jsonify, request
from flask_cors import CORS
import pymysql
import os
from datetime import datetime, date, timedelta
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
CORS(app, origins="*")

# ─────────────────────────────────────────────
#  DB CONFIG  (override via .env or env vars)
# ─────────────────────────────────────────────
DB_CONFIG = {
    "host":     os.getenv("DB_HOST",   "localhost"),
    "port":     int(os.getenv("DB_PORT", 3306)),
    "user":     os.getenv("DB_USER",   "root"),
    "password": os.getenv("DB_PASS",   "Mysql@1234"),
    "database": os.getenv("DB_NAME",   "pharmasense"),
    "cursorclass": pymysql.cursors.DictCursor,
    "autocommit": False,
}

def get_db():
    return pymysql.connect(**DB_CONFIG)

def db_query(sql, args=(), fetchone=False):
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchone() if fetchone else cur.fetchall()
    finally:
        conn.close()

def db_execute(sql, args=()):
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            last_id = cur.lastrowid
        conn.commit()
        return last_id
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def err(msg, code=400):
    return jsonify({"error": msg}), code

def serialize(obj):
    """Convert dates/decimals to JSON-safe types."""
    if isinstance(obj, (date, datetime)):
        return str(obj)
    return obj

def row_clean(row):
    if not row:
        return row
    return {k: serialize(v) for k, v in row.items()}

def rows_clean(rows):
    return [row_clean(r) for r in rows]


# ═══════════════════════════════════════════════════════
#  HEALTH
# ═══════════════════════════════════════════════════════
@app.route("/api/health")
def health():
    try:
        db_query("SELECT 1")
        return jsonify({"status": "ok", "db": "connected"})
    except Exception as e:
        return jsonify({"status": "error", "db": str(e)}), 503


# ═══════════════════════════════════════════════════════
#  DASHBOARD
# ═══════════════════════════════════════════════════════
@app.route("/api/dashboard")
def dashboard():
    try:
        today = date.today().isoformat()
        in30  = (date.today() + timedelta(days=30)).isoformat()

        total_meds   = db_query("SELECT COUNT(*) AS n FROM medicines", fetchone=True)["n"]
        low_stock    = db_query("SELECT COUNT(*) AS n FROM batches WHERE stock < 60 AND stock > 0", fetchone=True)["n"]
        exp_soon     = db_query("SELECT COUNT(*) AS n FROM batches WHERE expiry_date <= %s AND expiry_date >= %s", (in30, today), fetchone=True)["n"]
        active_alerts= db_query("SELECT COUNT(*) AS n FROM alerts WHERE resolved = 0", fetchone=True)["n"]

        sales_row    = db_query(
            "SELECT COALESCE(SUM(total_amount),0) AS s FROM sales WHERE DATE(created_at) = %s",
            (today,), fetchone=True
        )
        today_sales  = float(sales_row["s"]) if sales_row else 0.0

        return jsonify({
            "totalMedicines": total_meds,
            "lowStock":        low_stock,
            "expiringSoon":    exp_soon,
            "activeAlerts":    active_alerts,
            "todaySales":      today_sales,
        })
    except Exception as e:
        return err(str(e), 500)


# ═══════════════════════════════════════════════════════
#  MEDICINES
# ═══════════════════════════════════════════════════════
@app.route("/api/medicines", methods=["GET"])
def get_medicines():
    rows = db_query("""
        SELECT medicine_id, name, brand, salt_composition,
               dosage_form, strength, schedule_type, category
        FROM medicines ORDER BY name
    """)
    return jsonify(rows_clean(rows))

@app.route("/api/medicines/<int:mid>", methods=["GET"])
def get_medicine(mid):
    row = db_query("SELECT * FROM medicines WHERE medicine_id = %s", (mid,), fetchone=True)
    if not row:
        return err("Not found", 404)
    return jsonify(row_clean(row))

@app.route("/api/medicines", methods=["POST"])
def add_medicine():
    d = request.get_json() or {}
    required = ["name", "dosage_form", "strength", "category"]
    if any(not d.get(f) for f in required):
        return err(f"Missing required fields: {required}")
    mid = db_execute("""
        INSERT INTO medicines (name, brand, salt_composition, dosage_form, strength, schedule_type, category)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
    """, (
        d["name"], d.get("brand",""), d.get("salt_composition",""),
        d["dosage_form"], d["strength"],
        d.get("schedule_type","OTC"), d["category"]
    ))
    return jsonify({"medicine_id": mid, "message": "Created"}), 201

@app.route("/api/medicines/<int:mid>", methods=["PUT"])
def update_medicine(mid):
    d = request.get_json() or {}
    db_execute("""
        UPDATE medicines
        SET name=%s, brand=%s, salt_composition=%s,
            dosage_form=%s, strength=%s, schedule_type=%s, category=%s
        WHERE medicine_id=%s
    """, (
        d.get("name"), d.get("brand",""), d.get("salt_composition",""),
        d.get("dosage_form"), d.get("strength"),
        d.get("schedule_type","OTC"), d.get("category"), mid
    ))
    return jsonify({"message": "Updated"})

@app.route("/api/medicines/<int:mid>", methods=["DELETE"])
def delete_medicine(mid):
    db_execute("DELETE FROM medicines WHERE medicine_id=%s", (mid,))
    return jsonify({"message": "Deleted"})


# ═══════════════════════════════════════════════════════
#  BATCHES / INVENTORY
# ═══════════════════════════════════════════════════════
@app.route("/api/batches", methods=["GET"])
def get_batches():
    today = date.today().isoformat()
    in30  = (date.today() + timedelta(days=30)).isoformat()
    rows  = db_query("""
        SELECT b.batch_id, b.batch_number AS batchNo, m.name AS medicineName,
               b.mfg_date AS mfg, b.expiry_date AS expiry,
               b.stock, b.buy_price AS buyPrice, b.sell_price AS sellPrice,
               CASE
                 WHEN b.expiry_date <= %s THEN 'expiring'
                 WHEN b.stock < 60       THEN 'low'
                 ELSE 'ok'
               END AS status
        FROM batches b
        JOIN medicines m ON b.medicine_id = m.medicine_id
        ORDER BY b.expiry_date
    """, (in30,))
    return jsonify(rows_clean(rows))

@app.route("/api/batches", methods=["POST"])
def add_batch():
    d = request.get_json() or {}
    required = ["batchNo", "medicineId", "expiry", "stock", "buyPrice", "sellPrice"]
    if any(d.get(f) is None for f in required):
        return err(f"Missing required fields: {required}")
    bid = db_execute("""
        INSERT INTO batches (batch_number, medicine_id, mfg_date, expiry_date,
                             stock, buy_price, sell_price)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
    """, (
        d["batchNo"], d["medicineId"], d.get("mfg"), d["expiry"],
        d["stock"], d["buyPrice"], d["sellPrice"]
    ))
    # auto-generate alerts for new batch
    _auto_alerts(bid, d["stock"], d["expiry"])
    return jsonify({"batch_id": bid, "message": "Created"}), 201

def _auto_alerts(batch_id, stock, expiry_str):
    """Create LOW STOCK or EXPIRY alert if thresholds are breached."""
    try:
        in30 = (date.today() + timedelta(days=30)).isoformat()
        row  = db_query("""
            SELECT m.name, b.batch_number FROM batches b
            JOIN medicines m ON b.medicine_id = m.medicine_id
            WHERE b.batch_id = %s
        """, (batch_id,), fetchone=True)
        if not row:
            return
        if int(stock) < 60:
            db_execute("""
                INSERT IGNORE INTO alerts (batch_id, type, severity, medicine, batch_no, resolved)
                VALUES (%s,'LOW STOCK','amber',%s,%s,0)
            """, (batch_id, row["name"], row["batch_number"]))
        if expiry_str and expiry_str <= in30:
            db_execute("""
                INSERT IGNORE INTO alerts (batch_id, type, severity, medicine, batch_no, resolved)
                VALUES (%s,'EXPIRY','rose',%s,%s,0)
            """, (batch_id, row["name"], row["batch_number"]))
    except Exception:
        pass


# ═══════════════════════════════════════════════════════
#  SUPPLIERS
# ═══════════════════════════════════════════════════════
@app.route("/api/suppliers", methods=["GET"])
def get_suppliers():
    rows = db_query("""
        SELECT supplier_id AS id, name, contact_person, phone, email,
               location, status, rating
        FROM suppliers ORDER BY name
    """)
    return jsonify(rows_clean(rows))

@app.route("/api/suppliers", methods=["POST"])
def add_supplier():
    d = request.get_json() or {}
    if not d.get("name"):
        return err("name is required")
    sid = db_execute("""
        INSERT INTO suppliers (name, contact_person, phone, email, location, status, rating)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
    """, (
        d["name"], d.get("contact_person",""), d.get("phone",""),
        d.get("email",""), d.get("location",""),
        d.get("status","Active"), d.get("rating", 3.0)
    ))
    return jsonify({"supplier_id": sid, "message": "Created"}), 201

@app.route("/api/suppliers/<int:sid>", methods=["DELETE"])
def delete_supplier(sid):
    db_execute("DELETE FROM suppliers WHERE supplier_id=%s", (sid,))
    return jsonify({"message": "Deleted"})

@app.route("/api/suppliers/<int:sid>/rate", methods=["PATCH"])
def rate_supplier(sid):
    d = request.get_json() or {}
    rating = float(d.get("rating", 3))
    if not (1 <= rating <= 5):
        return err("Rating must be between 1 and 5")
    db_execute("UPDATE suppliers SET rating=%s WHERE supplier_id=%s", (rating, sid))
    return jsonify({"message": "Rating updated", "rating": rating})


# ═══════════════════════════════════════════════════════
#  PURCHASE ORDERS
# ═══════════════════════════════════════════════════════
@app.route("/api/purchases", methods=["GET"])
def get_purchases():
    rows = db_query("""
        SELECT p.purchase_id AS id, s.name AS supplierName,
               DATE(p.created_at) AS date,
               (p.qty * p.unit_cost) AS amount, p.status
        FROM purchase_orders p
        JOIN suppliers s ON p.supplier_id = s.supplier_id
        ORDER BY p.created_at DESC
    """)
    return jsonify(rows_clean(rows))

@app.route("/api/purchases", methods=["POST"])
def add_purchase():
    d = request.get_json() or {}
    required = ["supplierId", "medicineId", "qty", "unitCost"]
    if any(d.get(f) is None for f in required):
        return err(f"Missing required fields: {required}")
    pid = db_execute("""
        INSERT INTO purchase_orders
            (supplier_id, medicine_id, batch_no, qty, unit_cost, status, created_at)
        VALUES (%s,%s,%s,%s,%s,'Processing', NOW())
    """, (
        d["supplierId"], d["medicineId"],
        d.get("batchNo",""), d["qty"], d["unitCost"]
    ))
    return jsonify({"purchase_id": pid, "message": "Created"}), 201


# ═══════════════════════════════════════════════════════
#  SALES
# ═══════════════════════════════════════════════════════
@app.route("/api/sales", methods=["GET"])
def get_sales():
    rows = db_query("""
        SELECT s.sale_id AS id,
               DATE_FORMAT(s.created_at,'%%Y-%%m-%%d %%H:%%i') AS datetime,
               m.name AS medicine,
               s.qty, s.sale_type AS type,
               s.total_amount AS amount,
               s.prescription_id AS rxId
        FROM sales s
        JOIN batches b  ON s.batch_id    = b.batch_id
        JOIN medicines m ON b.medicine_id = m.medicine_id
        ORDER BY s.created_at DESC
    """)
    return jsonify(rows_clean(rows))

@app.route("/api/sales", methods=["POST"])
def add_sale():
    d = request.get_json() or {}
    required = ["batchId", "qty", "saleType", "totalAmount"]
    if any(d.get(f) is None for f in required):
        return err(f"Missing required fields: {required}")

    # Check stock
    batch = db_query("SELECT stock FROM batches WHERE batch_id=%s", (d["batchId"],), fetchone=True)
    if not batch:
        return err("Batch not found", 404)
    if batch["stock"] < int(d["qty"]):
        return err(f"Insufficient stock. Available: {batch['stock']}")

    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO sales (batch_id, qty, sale_type, total_amount, prescription_id, created_at)
                VALUES (%s,%s,%s,%s,%s,NOW())
            """, (d["batchId"], d["qty"], d["saleType"], d["totalAmount"], d.get("rxId")))
            sale_id = cur.lastrowid
            cur.execute("UPDATE batches SET stock = stock - %s WHERE batch_id = %s",
                        (d["qty"], d["batchId"]))
        conn.commit()
    except Exception as e:
        conn.rollback()
        return err(str(e), 500)
    finally:
        conn.close()

    # Check if stock now low and create alert
    updated = db_query("SELECT stock, batch_number FROM batches WHERE batch_id=%s",
                       (d["batchId"],), fetchone=True)
    if updated and updated["stock"] < 60:
        _auto_alerts(d["batchId"], updated["stock"],
                     db_query("SELECT expiry_date FROM batches WHERE batch_id=%s",
                              (d["batchId"],), fetchone=True)["expiry_date"])
    return jsonify({"sale_id": sale_id, "message": "Sale recorded"}), 201


# ═══════════════════════════════════════════════════════
#  PRESCRIPTIONS
# ═══════════════════════════════════════════════════════
@app.route("/api/prescriptions", methods=["GET"])
def get_prescriptions():
    rows = db_query("""
        SELECT prescription_id, rx_number, patient_name, doctor_name,
               hospital, DATE(issue_date) AS issue_date, total_uses,
               used_count, status
        FROM prescriptions ORDER BY issue_date DESC
    """)
    return jsonify(rows_clean(rows))

@app.route("/api/prescriptions", methods=["POST"])
def add_prescription():
    d = request.get_json() or {}
    required = ["rxNumber", "patientName", "doctorName"]
    if any(not d.get(f) for f in required):
        return err(f"Missing required fields: {required}")
    pid = db_execute("""
        INSERT INTO prescriptions
            (rx_number, patient_name, doctor_name, hospital, issue_date, total_uses, used_count, status)
        VALUES (%s,%s,%s,%s,%s,%s,0,'Active')
    """, (
        d["rxNumber"], d["patientName"], d["doctorName"],
        d.get("hospital",""), d.get("issueDate", date.today().isoformat()),
        d.get("totalUses", 3)
    ))
    return jsonify({"prescription_id": pid, "message": "Created"}), 201

@app.route("/api/prescriptions/<rx_number>/verify", methods=["GET"])
def verify_prescription(rx_number):
    row = db_query(
        "SELECT * FROM prescriptions WHERE rx_number=%s",
        (rx_number,), fetchone=True
    )
    if not row:
        return err("Prescription not found", 404)
    return jsonify(row_clean(row))


# ═══════════════════════════════════════════════════════
#  ALERTS
# ═══════════════════════════════════════════════════════
@app.route("/api/alerts", methods=["GET"])
def get_alerts():
    rows = db_query("""
        SELECT alert_id AS id, type, severity, medicine,
               batch_no AS batchNo, resolved, created_at
        FROM alerts ORDER BY resolved, created_at DESC
    """)
    return jsonify(rows_clean(rows))

@app.route("/api/alerts/<int:aid>/resolve", methods=["PATCH"])
def resolve_alert(aid):
    db_execute("UPDATE alerts SET resolved=1 WHERE alert_id=%s", (aid,))
    return jsonify({"message": "Resolved"})

@app.route("/api/alerts/resolve-all", methods=["PATCH"])
def resolve_all_alerts():
    db_execute("UPDATE alerts SET resolved=1 WHERE resolved=0")
    return jsonify({"message": "All resolved"})


# ═══════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
