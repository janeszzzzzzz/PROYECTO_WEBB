import json
from db import get_db_connection


def import_json(json_path):
    """
    Lee el JSON generado por Ansible y lo inserta en MariaDB:
    - devices
    - device_interfaces
    - device_errors
    """

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    conn = get_db_connection()
    cur = conn.cursor()

    for d in data:
        hostname = d.get("hostname")
        mgmt_ip = d.get("mgmt_ip")
        device_type = d.get("device_type", "unknown")
        model = d.get("modelo", "UNKNOWN")
        serial = d.get("serial", "UNKNOWN")
        ios_version = d.get("version", "UNKNOWN")
        interfaces = d.get("interfaces", {}) or {}
        error_text = d.get("error")

        # 🔒 mgmt_ip SIEMPRE válido y único
        if not mgmt_ip or mgmt_ip in ("", "0.0.0.0"):
            mgmt_ip = hostname

        # =========================
        # INSERT / UPDATE devices
        # =========================
        cur.execute("""
            INSERT INTO devices (
                hostname, mgmt_ip, device_type, model, serial, ios_version
            )
            VALUES (%s,%s,%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE
                hostname=VALUES(hostname),
                device_type=VALUES(device_type),
                model=VALUES(model),
                serial=VALUES(serial),
                ios_version=VALUES(ios_version),
                last_seen=CURRENT_TIMESTAMP
        """, (
            hostname,
            mgmt_ip,
            device_type,
            model,
            serial,
            ios_version
        ))

        # =========================
        # Obtener device_id
        # =========================
        cur.execute(
            "SELECT id FROM devices WHERE mgmt_ip=%s",
            (mgmt_ip,)
        )
        row = cur.fetchone()
        if not row:
            continue

        device_id = row["id"]

        # =========================
        # Limpiar interfaces previas
        # =========================
        cur.execute(
            "DELETE FROM device_interfaces WHERE device_id=%s",
            (device_id,)
        )

        # =========================
        # Insertar interfaces con IP
        # =========================
        for ifname, ip in interfaces.items():
            if not ip or ip == "NO_IP":
                continue

            cur.execute("""
                INSERT INTO device_interfaces (
                    device_id, interface_name, ip_address
                )
                VALUES (%s,%s,%s)
                ON DUPLICATE KEY UPDATE
                    ip_address=VALUES(ip_address),
                    updated_at=CURRENT_TIMESTAMP
            """, (device_id, ifname, ip))

        # =========================
        # Guardar errores (si hay)
        # =========================
        cur.execute(
            "DELETE FROM device_errors WHERE mgmt_ip=%s",
            (mgmt_ip,)
        )

        if error_text:
            cur.execute("""
                INSERT INTO device_errors (mgmt_ip, error_text)
                VALUES (%s,%s)
            """, (mgmt_ip, error_text))

    conn.commit()
    conn.close()
    return True
