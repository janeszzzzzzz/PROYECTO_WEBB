

from flask import Flask, render_template, request, jsonify, redirect, url_for, session
from werkzeug.security import generate_password_hash, check_password_hash
import subprocess
import json
import os
import pymysql

from db import get_db_connection
from import_json_to_mariadb import import_json

# tus módulos existentes
from VLAN import escanear_switch, cambiar_vlan_por_ip, crear_vlan
from IP_MAC import buscar_dispositivo

import builtins, sys, io, traceback
import logging
logging.basicConfig(level=logging.DEBUG)



app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET", "dev_secret_cambialo")
app.config["DEBUG"] = True
app.config["PROPAGATE_EXCEPTIONS"] = True


inventario = {}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
JSON_PATH = os.path.join(BASE_DIR, "dispositivos.json")
PLAYBOOK_PATH = os.path.join(BASE_DIR, "playbook.yml")
HOSTS_PATH = os.path.join(BASE_DIR, "hosts")


def run_func_with_inputs_capture(func, args=(), input_values=None):
    old_input = builtins.input
    old_stdout = sys.stdout
    buf = io.StringIO()
    inputs = list(input_values or [])

    def fake_input(prompt=""):
        print(prompt, end='', file=buf)
        return inputs.pop(0) if inputs else ""

    builtins.input = fake_input
    sys.stdout = buf

    result = None
    try:
        result = func(*args)
    except Exception:
        traceback.print_exc(file=buf)
    finally:
        builtins.input = old_input
        sys.stdout = old_stdout

    return buf.getvalue(), result

				
# =======================
#        PÁGINAS
# =======================

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/buscar")
def buscar_html():
    return render_template("buscar.html")

@app.route("/vlan")
def vlan_html():
    return render_template("vlan.html")

@app.route("/inventario")
def inventario_html():
    return render_template("inventario.html")



import traceback
from flask import jsonify



@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "").strip()

    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, username, password_hash, role FROM users WHERE username=%s",
                (username,)
            )
            user = cur.fetchone()
        conn.close()

        if not user or not check_password_hash(user["password_hash"], password):
            return render_template(
                "login.html",
                error="Usuario o contraseña incorrectos"
            )

        session["user_id"] = user["id"]
        session["username"] = user["username"]
        session["role"] = user["role"]

        return redirect(url_for("home"))

    except Exception as e:
        return render_template(
            "login.html",
            error=f"Error interno: {e}"
        )


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("register.html")

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "").strip()

    if len(username) < 3 or len(password) < 4:
        return render_template(
            "register.html",
            error="Usuario o contraseña muy cortos"
        )

    pw_hash = generate_password_hash(password)

    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (username, password_hash) VALUES (%s, %s)",
                (username, pw_hash)
            )
        conn.close()
        return redirect(url_for("login"))

    except IntegrityError:
        return render_template(
            "register.html",
            error="Ese usuario ya existe"
        )

    except Exception as e:
        return render_template(
            "register.html",
            error=f"Error interno: {e}"
        )

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))



# =======================
#    API BUSCAR MAC/IP
# =======================

@app.route("/api/buscar", methods=["POST"])
def api_buscar():
    data = request.json
    try:
        resultado = buscar_dispositivo(
            data["ip_switch"],
            data["usuario"],
            data["contrasena"],
            data["objetivo"],
            data["modo"]
        )
        if not resultado:
            return jsonify({"error": "No encontrado"}), 404
        return jsonify(resultado)
    except Exception as e:
        return jsonify({"error": f"Error interno: {e}"}), 500


# =======================
#       API VLAN
# =======================

@app.route("/api/escanear", methods=["POST"])
def api_escanear():
    global inventario
    inventario = {}

    data = request.json
    usuario = data.get("usuario", "")
    contrasena = data.get("contrasena", "")
    ip_inicio = data.get("ip", "")

    visitados = set()
    escanear_switch(ip_inicio, usuario, contrasena, visitados, inventario)
    return jsonify(inventario)

@app.route("/api/cambiar_vlan", methods=["POST"])
def api_cambiar_vlan():
    data = request.json
    usuario = data.get("usuario", "").strip()
    contrasena = data.get("contrasena", "").strip()
    ip_host = data.get("ip", "").strip()
    nueva_vlan = data.get("vlan", "").strip()

    stdout_text, func_result = run_func_with_inputs_capture(
        cambiar_vlan_por_ip,
        args=(inventario, usuario, contrasena),
        input_values=[ip_host, nueva_vlan]
    )
    return jsonify({"stdout": stdout_text, "result": str(func_result)})

@app.route("/api/crear_vlan", methods=["POST"])
def api_crear_vlan():
    data = request.json
    usuario = data.get("usuario", "").strip()
    contrasena = data.get("contrasena", "").strip()
    ip_switch = data.get("ip", "").strip()
    vlan = data.get("vlan", "").strip()
    nombre = data.get("nombre", "").strip()

    stdout_text, func_result = run_func_with_inputs_capture(
        crear_vlan,
        args=(usuario, contrasena),
        input_values=[ip_switch, vlan, nombre]
    )
    return jsonify({"stdout": stdout_text, "result": str(func_result)})


# =======================
#  INVENTARIO (ANSIBLE)
# =======================

@app.route("/api/inventario/generar", methods=["POST"])
def api_generar_inventario():
    """
    1) ejecuta ansible-playbook
    2) lee dispositivos.json
    3) inserta en MariaDB
    4) responde con data para la tabla
    """
    try:
        cmd = ["ansible-playbook", "-i", HOSTS_PATH, PLAYBOOK_PATH]
        run = subprocess.run(cmd, capture_output=True, text=True)

        # 🔴 SI ANSIBLE FALLA
        if run.returncode != 0:
            return jsonify({
                "ok": False,
                "returncode": run.returncode,
                "stdout": run.stdout,
                "stderr": run.stderr
            }), 500

        # 🟢 SI ANSIBLE OK
        if not os.path.exists(JSON_PATH):
            return jsonify({
                "ok": False,
                "error": "No se generó dispositivos.json"
            }), 500

        # insertar en DB
        import_json(JSON_PATH)

        # leer json para frontend
        with open(JSON_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)

        cleaned = []
        for d in data:
            interfaces = d.get("interfaces", {}) or {}
            only_ip = {k: v for k, v in interfaces.items() if v != "NO_IP"}

            cleaned.append({
                "hostname": d.get("hostname"),
                "modelo": d.get("modelo"),
                "serial": d.get("serial"),
                "version": d.get("version"),
                "interfaces_ip": only_ip,
                "error": d.get("error")
            })

        return jsonify({
            "ok": True,
            "data": cleaned
        })

    except Exception as e:
        traceback.print_exc()
        return jsonify({
            "ok": False,
            "error": str(e)
        }), 500

			
@app.route("/api/inventario/listar", methods=["GET"])
def api_listar_inventario_db():
    """
    Saca datos ya guardados en DB (para que el HTML no dependa del JSON)
    """
    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute("SELECT id, hostname, mgmt_ip, model, serial, ios_version FROM devices ORDER BY hostname")
        devices = cur.fetchall()

        for d in devices:
            cur.execute("""
                SELECT interface_name, ip_address
                FROM device_interfaces
                WHERE device_id=%s
                ORDER BY interface_name
            """, (d["id"],))
            d["interfaces_ip"] = cur.fetchall()

    conn.close()
    return jsonify({"ok": True, "data": devices})


##CONSULTAS
# @app.route("/api/inventario/devices")
# def get_devices():
#     conn = get_db_connection()
#     cur = conn.cursor(dictionary=True)

#     cur.execute("""
#         SELECT id, hostname, mgmt_ip, device_type, model, serial, ios_version, last_seen
#         FROM devices
#         ORDER BY hostname
#     """)

#     data = cur.fetchall()
#     conn.close()
#     return jsonify(data)


# ##INTERFAZ CON IP
# @app.route("/api/inventario/interfaces")
# def get_interfaces():
#     conn = get_db_connection()
#     cur = conn.cursor(dictionary=True)

#     cur.execute("""
#         SELECT d.hostname, d.mgmt_ip, i.interface_name, i.ip_address
#         FROM device_interfaces i
#         JOIN devices d ON d.id = i.device_id
#         ORDER BY d.hostname, i.interface_name
#     """)

#     data = cur.fetchall()
#     conn.close()
#     return jsonify(data)

# #### BUSCAR POR IP


@app.route("/api/inventario/buscar/ip/<ip>")
def buscar_por_ip(ip):
    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)

    cur.execute("""
        SELECT d.hostname, d.model, d.serial, d.ios_version,
               i.interface_name, i.ip_address
        FROM device_interfaces i
        JOIN devices d ON d.id = i.device_id
        WHERE i.ip_address = %s
    """, (ip,))

    data = cur.fetchall()
    conn.close()
    

    resultado = []
    for r in rows:
        resultado.append({
            "hostname": r["hostname"],
            "modelo": r["model"],
            "serial": r["serial"],
            "version": r["ios_version"],
            "interfaces_ip": {r["interface_name"]: r["ip_address"]},
            "error": ""
        })

    return jsonify(resultado)


@app.route("/api/inventario/buscar/hostname/<hostname>")
def api_buscar_por_hostname(hostname):
    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)

    cur.execute("""
        SELECT d.id, d.hostname, d.model, d.serial, d.ios_version, e.error_text
        FROM devices d
        LEFT JOIN device_errors e ON d.mgmt_ip = e.mgmt_ip
        WHERE d.hostname LIKE %s
        ORDER BY d.hostname
    """, (f"%{hostname}%",))

    devices = cur.fetchall()
    resultado = []

    for d in devices:
        cur.execute("""
            SELECT interface_name, ip_address
            FROM device_interfaces
            WHERE device_id = %s
        """, (d["id"],))

        interfaces = {
            r["interface_name"]: r["ip_address"]
            for r in cur.fetchall()
        }

        resultado.append({
            "hostname": d["hostname"],
            "modelo": d["model"],
            "serial": d["serial"],
            "version": d["ios_version"],
            "interfaces_ip": interfaces,
            "error": d["error_text"]
        })

    conn.close()
    return jsonify(resultado)


# @app.route("/api/inventario/buscar/ip/<ip>")
# def buscar_por_ip(ip):
#     conn = get_db_connection()
#     cur = conn.cursor(dictionary=True)

#     cur.execute("""
#         SELECT d.hostname, d.model, d.serial, i.interface_name, i.ip_address
#         FROM device_interfaces i
#         JOIN devices d ON d.id = i.device_id
#         WHERE i.ip_address = %s
#     """, (ip,))

#     data = cur.fetchall()
#     conn.close()
#     return jsonify(data)

# ##por hostame
# @app.route("/api/inventario/buscar/hostname/<hostname>")
# def buscar_por_hostname(hostname):
#     conn = get_db_connection()
#     cur = conn.cursor(dictionary=True)

#     cur.execute("""
#         SELECT d.hostname, d.mgmt_ip, d.model, d.serial, d.ios_version,
#                i.interface_name, i.ip_address
#         FROM devices d
#         LEFT JOIN device_interfaces i ON d.id = i.device_id
#         WHERE d.hostname LIKE %s
#     """, (f"%{hostname}%",))

#     data = cur.fetchall()
#     conn.close()
#     return jsonify(data)

			

@app.route("/api/inventario/devices")
def api_inventario_devices():
    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)



    cur.execute("""SELECT
    d.id,
    d.hostname,
    d.model,
    d.serial,
    d.ios_version,
    e.error_text
FROM devices d
LEFT JOIN device_errors e ON d.mgmt_ip = e.mgmt_ip
ORDER BY d.hostname
""")
    devices = cur.fetchall()

    resultado = []

    for d in devices:
        cur.execute("""
            SELECT interface_name, ip_address
            FROM device_interfaces
            WHERE device_id = %s
        """, (d["id"],))

        interfaces = {
            r["interface_name"]: r["ip_address"]
            for r in cur.fetchall()
        }

        resultado.append({
            "hostname": d["hostname"],
            "modelo": d["model"],
            "serial": d["serial"],
            "version": d["ios_version"],
            "interfaces_ip": interfaces,
            "error": d["error_text"]
        })

    conn.close()
    return jsonify(resultado)



if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)


    # app.run(host="0.0.0.0", port=5000, debug=True)
