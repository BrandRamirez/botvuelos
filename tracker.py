import os
import csv
import html
from datetime import datetime, timezone, timedelta
import requests

# =====================================================================
# 1. PARÁMETROS DE BÚSQUEDA (Vuelos Directos + Semana Completa + I/V)
# =====================================================================
ORIGEN = "BOG"
DESTINO = "EZE,AEP"  # Ezeiza y Aeroparque en simultáneo

# Lunes 19 de abril de 2027 + 7 días = Semana completa (Lun 19 al Dom 25)
# Tip: Si prefieres evaluar 3 días antes y 3 después del 19, pon "2027-04-16"
FECHA_INICIO_IDA = "2027-04-19"
CANTIDAD_DIAS_IDA = 7

# Duración estimada del viaje en días para cotizar Ida y Vuelta sin fecha fija.
# Presupuesto API gratis (250/mes): 7 días ida * 1 estadía * 30 días = 210 llamadas/mes.
DIAS_ESTADIA = [10]

# True = Solo vuelos directos (sin escalas)
SOLO_DIRECTOS = True

MONEDA = "COP"
PAIS_POS = "co"
IDIOMA = "es"

# Umbral objetivo para Ida y Vuelta DIRECTO en COP
PRECIO_OBJETIVO_COP = 2300000

CSV_FILE = "historial_precios.csv"

SERPAPI_KEY = os.environ.get("SERPAPI_KEY")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

TZ_BOGOTA = timezone(timedelta(hours=-5))
DIAS_SEMANA = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]


def nombre_dia(fecha_str):
    dt = datetime.strptime(fecha_str, "%Y-%m-%d")
    return f"{DIAS_SEMANA[dt.weekday()]} {dt.strftime('%d/%m')}"


def generar_combinaciones():
    """Genera los pares (ida, vuelta) para toda la semana configurada."""
    base = datetime.strptime(FECHA_INICIO_IDA, "%Y-%m-%d")
    combinaciones = []
    for offset in range(CANTIDAD_DIAS_IDA):
        dt_ida = base + timedelta(days=offset)
        ida_str = dt_ida.strftime("%Y-%m-%d")
        if not DIAS_ESTADIA:
            combinaciones.append((ida_str, None))
        else:
            for estadia in DIAS_ESTADIA:
                vuelta_str = (dt_ida + timedelta(days=estadia)).strftime("%Y-%m-%d")
                combinaciones.append((ida_str, vuelta_str))
    return combinaciones


def consultar_vuelos(fecha_ida, fecha_vuelta=None):
    """Consulta Google Flights vía SerpApi filtrando estrictamente vuelos directos."""
    params = {
        "engine": "google_flights",
        "departure_id": ORIGEN,
        "arrival_id": DESTINO,
        "outbound_date": fecha_ida,
        "currency": MONEDA,
        "gl": PAIS_POS,
        "hl": IDIOMA,
        "type": "1" if fecha_vuelta else "2",  # 1 = Ida y vuelta, 2 = Solo ida
        "stops": "1" if SOLO_DIRECTOS else "0",  # En SerpApi: "1" = Solo vuelos directos
        "api_key": SERPAPI_KEY,
    }
    if fecha_vuelta:
        params["return_date"] = fecha_vuelta

    resp = requests.get("https://serpapi.com/search", params=params, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    candidatos = data.get("best_flights", []) + data.get("other_flights", [])
    if not candidatos:
        return None

    # Doble validación: precio numérico y 0 escalas reales en el tramo
    candidatos_validos = [
        v for v in candidatos
        if isinstance(v.get("price"), (int, float))
        and (not SOLO_DIRECTOS or (len(v.get("flights", [])) == 1 and not v.get("layovers")))
    ]
    if not candidatos_validos:
        return None

    mejor = min(candidatos_validos, key=lambda x: x["price"])
    tramos = mejor.get("flights", [])

    aerolineas = sorted({t.get("airline", "N/A") for t in tramos})
    escalas = max(0, len(tramos) - 1)
    aeropuerto_llegada = tramos[-1].get("arrival_airport", {}).get("id", "BUE") if tramos else "BUE"
    duracion_horas = round(mejor.get("total_duration", 0) / 60, 1)

    insights = data.get("price_insights", {})
    nivel_precio = insights.get("price_level", "sin_referencia")

    enlace_google = data.get("search_metadata", {}).get(
        "google_flights_url", "https://www.google.com/travel/flights?gl=CO&hl=es"
    )

    return {
        "precio": int(mejor["price"]),
        "aerolineas": " + ".join(aerolineas),
        "escalas": escalas,
        "destino_final": aeropuerto_llegada,
        "duracion_h": duracion_horas,
        "nivel_google": nivel_precio,
        "url": enlace_google,
    }


def cargar_historico():
    if not os.path.exists(CSV_FILE):
        return []
    with open(CSV_FILE, mode="r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def guardar_registros(nuevos_registros):
    existe = os.path.exists(CSV_FILE)
    campos = [
        "timestamp_bogota",
        "fecha_ida",
        "fecha_vuelta",
        "precio_cop",
        "aerolineas",
        "destino_final",
        "escalas",
        "duracion_h",
        "nivel_google",
        "variacion_cop",
    ]
    with open(CSV_FILE, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=campos)
        if not existe:
            writer.writeheader()
        writer.writerows(nuevos_registros)


def enviar_telegram(mensaje):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": mensaje,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    r = requests.post(url, json=payload, timeout=20)
    r.raise_for_status()


def main():
    if not all([SERPAPI_KEY, TELEGRAM_TOKEN, TELEGRAM_CHAT_ID]):
        raise RuntimeError("Faltan variables de entorno: SERPAPI_KEY, TELEGRAM_TOKEN o TELEGRAM_CHAT_ID.")

    historico = cargar_historico()
    ahora_str = datetime.now(TZ_BOGOTA).strftime("%Y-%m-%d %H:%M")
    combinaciones = generar_combinaciones()

    nuevos_registros = []
    resultados_dia = []
    hubo_alerta_fuerte = False

    for ida, vuelta in combinaciones:
        clave_vuelta = vuelta or "SOLO_IDA"
        resultado = consultar_vuelos(ida, vuelta)
        if not resultado:
            continue

        previos = [
            int(r["precio_cop"])
            for r in historico
            if r["fecha_ida"] == ida and r["fecha_vuelta"] == clave_vuelta
        ]

        precio_actual = resultado["precio"]
        ultimo_precio = previos[-1] if previos else None
        minimo_historico = min(previos) if previos else None
        variacion = (precio_actual - ultimo_precio) if ultimo_precio is not None else 0

        etiqueta = "➖ Igual"
        if ultimo_precio is None:
            etiqueta = "🆕 Base"
        elif precio_actual < minimo_historico:
            etiqueta = f"🔥 <b>MÍNIMO ({variacion:+,})</b>"
            hubo_alerta_fuerte = True
        elif variacion < 0:
            etiqueta = f"📉 {variacion:,}"
            hubo_alerta_fuerte = True
        elif variacion > 0:
            etiqueta = f"📈 +{variacion:,}"

        if precio_actual <= PRECIO_OBJETIVO_COP:
            etiqueta += " 🎯"
            hubo_alerta_fuerte = True

        resultados_dia.append({
            "ida": ida,
            "vuelta": vuelta,
            "etiqueta": etiqueta,
            **resultado,
        })

        nuevos_registros.append({
            "timestamp_bogota": ahora_str,
            "fecha_ida": ida,
            "fecha_vuelta": clave_vuelta,
            "precio_cop": precio_actual,
            "aerolineas": resultado["aerolineas"],
            "destino_final": resultado["destino_final"],
            "escalas": resultado["escalas"],
            "duracion_h": resultado["duracion_h"],
            "nivel_google": resultado["nivel_google"],
            "variacion_cop": variacion,
        })

    if not nuevos_registros:
        enviar_telegram(f"⚠️ <b>Monitor BOG ⇄ BUE ({ahora_str})</b>\nNo se encontraron vuelos directos disponibles para las fechas consultadas.")
        return

    guardar_registros(nuevos_registros)

    # Identificar la mejor oportunidad de toda la semana
    mejor_semana = min(resultados_dia, key=lambda x: x["precio"])
    encabezado = "🚨 <b>¡BAJADA DE PRECIO DETECTADA!</b> 🚨\n" if hubo_alerta_fuerte else ""

    lineas = [
        f"{encabezado}✈️ <b>BOG ⇄ BUE (Directos I/V)</b> — {ahora_str}\n",
        f"🏆 <b>Mejor día de la semana:</b>",
        f"<b>{nombre_dia(mejor_semana['ida'])} ➔ {nombre_dia(mejor_semana['vuelta'])}</b> (a <code>{mejor_semana['destino_final']}</code>)",
        f"💰 <b>${mejor_semana['precio']:,} COP</b> — {html.escape(mejor_semana['aerolineas'])} ({mejor_semana['duracion_h']}h)",
        f"📊 Google: <code>{mejor_semana['nivel_google']}</code> | <a href=\"{html.escape(mejor_semana['url'])}\">Abrir mejor vuelo</a>\n",
        "📅 <b>Comparativa semanal (Ida ➔ Vuelta):</b>",
    ]

    for item in resultados_dia:
        rango_corto = f"{nombre_dia(item['ida'])} ➔ {nombre_dia(item['vuelta'])}" if item["vuelta"] else nombre_dia(item["ida"])
        aero = html.escape(item["aerolineas"])
        url_segura = html.escape(item["url"])
        lineas.append(
            f"• <b>{rango_corto}</b>: <b>${item['precio']:,}</b> ({aero} a <code>{item['destino_final']}</code>) "
            f"[{item['etiqueta']}] <a href=\"{url_segura}\">Ver</a>"
        )

    enviar_telegram("\n".join(lineas))


if __name__ == "__main__":
    main()
