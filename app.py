import io
import datetime
import xmlrpc.client
import streamlit as st
from zoneinfo import ZoneInfo
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from reportlab.lib.units import mm

st.set_page_config(page_title="Corte Z - Odoo POS", page_icon="🧾")

ZONA = "America/Mexico_City"  # todas las horas en hora de México


# ---------- Acceso opcional con contraseña (definida en Secrets) ----------
if "app_password" in st.secrets:
    if not st.session_state.get("autenticado"):
        st.title("🧾 Corte Z")
        clave = st.text_input("Contraseña de acceso", type="password")
        if st.button("Entrar"):
            if clave == st.secrets["app_password"]:
                st.session_state["autenticado"] = True
                st.rerun()
            else:
                st.error("Contraseña incorrecta.")
        st.stop()


# ---------- Utilidades de fecha ----------
def a_hora_mexico(valor):
    if not valor:
        return "N/D"
    try:
        if isinstance(valor, xmlrpc.client.DateTime):
            dt = datetime.datetime.strptime(valor.value, "%Y%m%dT%H:%M:%S")
        else:
            dt = datetime.datetime.strptime(str(valor), "%Y-%m-%d %H:%M:%S")
        local = dt.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONA))
        return local.strftime("%d/%m/%Y %H:%M:%S") + f" ({local.tzname()})"
    except Exception:
        return f"{valor} (UTC, no se pudo convertir)"


def ahora_mexico():
    ahora = datetime.datetime.now(ZoneInfo(ZONA))
    return ahora.strftime("%d/%m/%Y %H:%M:%S") + f" ({ahora.tzname()})"


# ---------- Conexión a Odoo (credenciales desde st.secrets) ----------
def conectar_odoo():
    cfg = st.secrets["odoo"]
    url = cfg["url"].rstrip("/")
    db, user, password = cfg["db"], cfg["usuario"], cfg["password"]
    common = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/common")
    uid = common.authenticate(db, user, password, {})
    if not uid:
        raise RuntimeError("Autenticación fallida. Revisa las credenciales en Secrets.")
    models = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/object")
    return models, db, uid, password


@st.cache_data(ttl=300, show_spinner=False)
def listar_sesiones():
    models, db, uid, password = conectar_odoo()
    sesiones = models.execute_kw(
        db, uid, password, "pos.session", "search_read", [[]],
        {"fields": ["id", "name", "state", "start_at"], "order": "start_at desc", "limit": 80},
    )
    return sesiones


# ---------- Generar el reporte (misma lógica que el notebook) ----------
def construir_reporte(session_id):
    models, db, uid, password = conectar_odoo()

    sesion = models.execute_kw(
        db, uid, password, "pos.session", "read", [[session_id]],
        {"fields": ["name", "state", "user_id", "start_at", "stop_at", "config_id"]},
    )[0]

    config, company_name = None, "N/D"
    if sesion.get("config_id"):
        config = models.execute_kw(
            db, uid, password, "pos.config", "read", [[sesion["config_id"][0]]],
            {"fields": ["name", "company_id"]},
        )[0]
        if config.get("company_id"):
            company_name = models.execute_kw(
                db, uid, password, "res.company", "read", [[config["company_id"][0]]],
                {"fields": ["name"]},
            )[0]["name"]

    ordenes = models.execute_kw(
        db, uid, password, "pos.order", "search_read",
        [[("session_id", "=", session_id)]],
        {"fields": ["amount_total", "amount_tax", "state"]},
    )
    validas = [o for o in ordenes if o["state"] not in ("cancel", "draft")]
    total_ventas = sum(o["amount_total"] for o in validas)
    total_impuestos = sum(o["amount_tax"] for o in validas)
    canceladas = len([o for o in ordenes if o["state"] == "cancel"])

    ids_validas = [o["id"] for o in validas]
    pagos = []
    if ids_validas:
        pagos = models.execute_kw(
            db, uid, password, "pos.payment", "search_read",
            [[("session_id", "=", session_id), ("pos_order_id", "in", ids_validas)]],
            {"fields": ["payment_method_id", "amount"]},
        )
    resumen = {}
    for p in pagos:
        metodo = p["payment_method_id"][1] if p.get("payment_method_id") else "Desconocido"
        resumen[metodo] = resumen.get(metodo, 0) + p["amount"]
    total_pagos = sum(resumen.values())

    L = []
    L.append("=" * 54)
    L.append("          REPORTE DE VENTAS POR SESIÓN")
    L.append("=" * 54)
    L.append(f"Empresa:            {company_name}")
    L.append(f"Punto de venta:     {config['name'] if config else 'N/D'}")
    L.append(f"Sesión:             {sesion.get('name', 'N/D')}")
    L.append(f"Cajero:             {sesion['user_id'][1] if sesion.get('user_id') else 'N/D'}")
    L.append(f"Estado sesión:      {sesion.get('state', 'N/D')}")
    L.append(f"Apertura:           {a_hora_mexico(sesion.get('start_at'))}")
    L.append(f"Cierre:             {a_hora_mexico(sesion.get('stop_at'))}")
    L.append("-" * 54)
    L.append("¿CUÁNTO SE VENDIÓ?")
    L.append("-" * 54)
    L.append(f"Órdenes que sí cuentan:  {len(validas)}")
    L.append(f"Órdenes canceladas:      {canceladas}  (no se incluyen en el total)")
    L.append(f"Total vendido (con imp): ${total_ventas:,.2f}")
    L.append(f"Impuestos incluidos:     ${total_impuestos:,.2f}")
    L.append(f"Total neto (sin imp):    ${(total_ventas - total_impuestos):,.2f}")
    L.append("-" * 54)
    L.append("¿CON QUÉ SE PAGÓ?")
    L.append("-" * 54)
    if resumen:
        for metodo, monto in sorted(resumen.items(), key=lambda kv: -kv[1]):
            pct = (monto / total_pagos * 100) if total_pagos else 0
            L.append(f"{metodo:<22} ${monto:>12,.2f}   ({pct:5.1f}%)")
        L.append("-" * 54)
        L.append(f"{'Total pagado':<22} ${total_pagos:>12,.2f}")
        if abs(total_pagos - total_ventas) > 0.01:
            L.append(f"  ! Diferencia vs. total vendido: ${(total_pagos - total_ventas):,.2f}")
    else:
        L.append("Sin pagos registrados.")
    L.append("=" * 54)
    L.append(f"Reporte generado el:     {ahora_mexico()}")
    L.append("=" * 54)

    return sesion.get("name", str(session_id)), L


def lineas_a_pdf(lineas):
    buffer = io.BytesIO()
    ancho, alto = letter
    c = canvas.Canvas(buffer, pagesize=letter)
    c.setFont("Courier", 10)
    y = alto - 20 * mm
    for linea in lineas:
        if y < 20 * mm:
            c.showPage()
            c.setFont("Courier", 10)
            y = alto - 20 * mm
        c.drawString(20 * mm, y, linea)
        y -= 5 * mm
    c.save()
    return buffer.getvalue()


# ---------- Interfaz ----------
st.title("🧾 Corte Z")
st.caption("Elige la sesión y descarga el reporte en PDF.")

try:
    sesiones = listar_sesiones()
except Exception as e:
    st.error(f"No se pudo conectar a Odoo: {e}")
    st.stop()

if not sesiones:
    st.info("No se encontraron sesiones de punto de venta.")
    st.stop()

opciones = {
    s["id"]: f'{s["name"]}  |  {s.get("state")}  |  {a_hora_mexico(s.get("start_at"))}'
    for s in sesiones
}
session_id = st.selectbox("Sesión POS", options=list(opciones.keys()),
                          format_func=lambda i: opciones[i])

if st.button("Generar reporte", type="primary", use_container_width=True):
    with st.spinner("Generando reporte..."):
        try:
            nombre, lineas = construir_reporte(session_id)
            st.session_state["pdf"] = lineas_a_pdf(lineas)
            st.session_state["pdf_nombre"] = (
                f"reporte_ventas_{nombre.replace('/', '_').replace(' ', '_')}.pdf"
            )
            st.session_state["texto"] = "\n".join(lineas)
        except Exception as e:
            st.error(f"Error generando el reporte: {e}")

if "pdf" in st.session_state:
    st.code(st.session_state["texto"], language=None)
    st.download_button(
        "💾 Descargar PDF",
        data=st.session_state["pdf"],
        file_name=st.session_state["pdf_nombre"],
        mime="application/pdf",
        use_container_width=True,
    )