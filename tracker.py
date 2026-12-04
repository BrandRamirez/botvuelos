import os
import csv
from datetime import datetime, timezone, timedelta
import requests

# =====================================================================
# 1. PARÁMETROS DE BÚSQUEDA (Ajustables según tu flexibilidad)
# =====================================================================
ORIGEN = "BOG"
# Consultamos Ezeiza y Aeroparque simultáneamente separados por coma
DESTINO = "EZE,AEP"

# Agrega aquí las fechas de ida que quieras evaluar (YYYY-MM-DD)
# Ejemplo: 19 de abril +/- 1 día para detectar días más baratos (martes 20 suele bajar)
FECHAS_IDA = [
    "2027-04-18",
    "2027-04-19",
    "2027-04-20",
]

# Si es SOLO IDA, deja DIAS_ESTADIA = None.
# Si quieres IDA Y VUELTA, pon una lista de duraciones en días, ej: [7, 10]
DIAS_ESTADIA = None  # Ejemplo ida y vuelta: [8, 10]

MONEDA = "COP"
PAIS_POS = "co"      # Punto de venta Colombia (precios comprables desde CO)
IDIOMA = "es"

# Umbral objetivo en COP (alerta prioritaria si baja de este monto)
PRECIO_OBJETIVO_COP = 980000

CSV_FILE = "historial_precios.csv"

# Credenciales inyectadas por variables de entorno (GitHub Secrets)
SERPAPI_KEY = os.environ.get("SERPAPI_KEY")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

TZ_BOGOTA = timezone(timedelta(hours=-5))


def generar_combinaciones():
    """Genera las tuplas (fecha_ida, fecha_vuelta o None) a consultar."""
    combinaciones = []
    for ida in FECHAS_IDA:
        if not DIAS_ESTADIA:
            combinaciones.append((ida, None))
        else:
            dt_ida = datetime.strptime(ida, "%Y-%m-%d")
            for dias in DIAS_ESTADIA:
                vuelta = (dt_ida + timedelta(days=dias)).strftime("%Y-%m-%d")
                combinaciones.append((ida, vuelta))
    return combinaciones


def consultar_vuelos(fecha_ida, fecha_vuelta=None):
    """Consulta SerpApi Google Flights y extrae la tarifa más económica."""
    params = {
        "engine": "google_flights",
        "departure_id": ORIGEN,
        "arrival_id": DESTINO,
        "outbound_date": fecha_ida,
        "currency": MONEDA,
        "gl": PAIS_POS,
        "hl": IDIOMA,
        "type": "1" if fecha_vuelta else "2",  # 1 = Ida y vuelta, 2 = Solo ida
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

    # Ordenar estrictamente por precio ascendente
    candidatos_validos = [v for v in candidatos if isinstance(v.get("price"), (int, float))]
    if not candidatos_validos:
        return None

    mejor = min(candidatos_validos, key=lambda x: x["price"])
    tramos = mejor.get("flights", [])

    aerolineas = sorted({t.get("airline", "N/A") for t in tramos})
    escalas = max(0, len(tramos) - 1)
    aeropuerto_llegada = tramos[-1].get("arrival_airport", {}).get("id", "BUE") if tramos else "BUE"
    duracion_horas = round(mejor.get("total_duration", 0) / 60, 1)

    insights = data.get("price_insights", {})
    nivel_precio = insights.get("price_level", "sin_referencia")  # low, typical, high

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
    """Lee el CSV histórico para comparar contra el último precio y el mínimo global."""
    if not os.path.exists(CSV_FILE):
        return []
    with open(CSV_FILE, mode="r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def guardar_registros(nuevos_registros):
    """Agrega las lecturas del día al CSV de trazabilidad."""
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
    """Envía el reporte o alerta directamente al chat de Telegram."""
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": mensaje,
        "parse_mode": "Markdown",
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
    lineas_reporte = [f"✈️ *Monitor BOG → BUE* ({ahora_str} COL)\n"]
    hubo_alerta_fuerte = False

    for ida, vuelta in combinaciones:
        clave_vuelta = vuelta or "SOLO_IDA"
        resultado = consultar_vuelos(ida, vuelta)
        if not resultado:
            continue

        # Filtrar historial previo para esta misma combinación de fechas
        previos = [
            int(r["precio_cop"])
            for r in historico
            if r["fecha_ida"] == ida and r["fecha_vuelta"] == clave_vuelta
        ]

        precio_actual = resultado["precio"]
        ultimo_precio = previos[-1] if previos else None
        minimo_historico = min(previos) if previos else None
        variacion = (precio_actual - ultimo_precio) if ultimo_precio is not None else 0

        # Clasificación del evento
        etiqueta = "➖ Sin cambio"
        if ultimo_precio is None:
            etiqueta = "🆕 Primera lectura (Línea base)"
        elif precio_actual < minimo_historico:
            etiqueta = f"🔥 *NUEVO MÍNIMO HISTÓRICO* ({variacion:+,} COP)"
            hubo_alerta_fuerte = True
        elif variacion < 0:
            etiqueta = f"📉 Bajó {variacion:,} COP"
            hubo_alerta_fuerte = True
        elif variacion > 0:
            etiqueta = f"📈 Subió +{variacion:,} COP"

        if precio_actual <= PRECIO_OBJETIVO_COP:
            etiqueta += " | 🎯 *BAJO UMBRAL OBJETIVO*"
            hubo_alerta_fuerte = True

        rango_txt = f"{ida}" if not vuelta else f"{ida} ➔ {vuelta}"
        escala_txt = "Directo" if resultado["escalas"] == 0 else f"{resultado['escalas']} escala(s)"

        lineas_reporte.append(
            f"📅 *{rango_txt}* (llega a `{resultado['destino_final']}`)\n"
            f"💰 *${precio_actual:,} COP* — {resultado['aerolineas']} ({escala_txt}, {resultado['duracion_h']}h)\n"
            f"📊 Estado: {etiqueta} | Google: `{resultado['nivel_google']}`\n"
            f"🔗 [Ver en Google Flights]({resultado['url']})\n"
        )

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

    if nuevos_registros:
        guardar_registros(nuevos_registros)
        encabezado = "🚨 *¡ALERTA DE BAJADA DE PRECIO!* 🚨\n" if hubo_alerta_fuerte else ""
        enviar_telegram(encabezado + "\n".join(lineas_reporte))


if __name__ == "__main__":
    main()
