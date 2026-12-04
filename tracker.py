import os
import csv
import html
from datetime import datetime, timezone, timedelta
import requests

# =====================================================================
# 1. FECHAS CONFIRMADAS (Semana Santa: Vie 19 Mar al Dom 28 Mar 2027)
# =====================================================================
ORIGEN = "BOG"
DESTINO = "EZE,AEP"  # Evalúa Ezeiza y Aeroparque en una sola llamada

FECHA_IDA = "2027-03-19"
FECHA_VUELTA = "2027-03-28"

SOLO_DIRECTOS = True
MONEDA = "COP"
PAIS_POS = "co"
IDIOMA = "es"

# Umbral de buen precio para Semana Santa (Ida y Vuelta Directo)
PRECIO_OBJETIVO_COP = 2550000

CSV_FILE = "historial_precios.csv"

# .strip() evita fallos por espacios accidentales al pegar en GitHub Secrets
SERPAPI_KEY = (os.environ.get("SERPAPI_KEY") or "").strip()
TELEGRAM_TOKEN = (os.environ.get("TELEGRAM_TOKEN") or "").strip()
TELEGRAM_CHAT_ID = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()

TZ_BOGOTA = timezone(timedelta(hours=-5))


def consultar_vuelos_directos():
    """Consulta Google Flights vía SerpApi (1 crédito) y retorna las opciones directas."""
    params = {
        "engine": "google_flights",
        "departure_id": ORIGEN,
        "arrival_id": DESTINO,
        "outbound_date": FECHA_IDA,
        "return_date": FECHA_VUELTA,
        "currency": MONEDA,
        "gl": PAIS_POS,
        "hl": IDIOMA,
        "type": "1",  # 1 = Ida y vuelta
        "stops": "1" if SOLO_DIRECTOS else "0",  # "1" = Solo vuelos directos
        "api_key": SERPAPI_KEY,
    }

    resp = requests.get("https://serpapi.com/search", params=params, timeout=30)
    if not resp.ok:
        raise RuntimeError(f"Error SerpApi ({resp.status_code}): {resp.text}")
    data = resp.json()

    candidatos = data.get("best_flights", []) + data.get("other_flights", [])
    candidatos_validos = [
        v for v in candidatos
        if isinstance(v.get("price"), (int, float))
        and (not SOLO_DIRECTOS or (len(v.get("flights", [])) == 1 and not v.get("layovers")))
    ]
    if not candidatos_validos:
        return None

    candidatos_ordenados = sorted(candidatos_validos, key=lambda x: x["price"])
    insights = data.get("price_insights", {})
    nivel_precio = insights.get("price_level", "sin_referencia")
    enlace_google = data.get("search_metadata", {}).get(
        "google_flights_url", "https://www.google.com/travel/flights?gl=CO&hl=es"
    )

    opciones = []
    for item in candidatos_ordenados[:3]:
        tramo = item.get("flights", [{}])[0]
        hora_salida = tramo.get("departure_airport", {}).get("time", "")[-5:]
        hora_llegada = tramo.get("arrival_airport", {}).get("time", "")[-5:]
        opciones.append({
            "precio": int(item["price"]),
            "aerolineas": tramo.get("airline", "N/A"),
            "destino_final": tramo.get("arrival_airport", {}).get("id", "BUE"),
            "escalas": 0,
            "duracion_h": round(item.get("total_duration", 0) / 60, 1),
            "horario_ida": f"{hora_salida}➔{hora_llegada}" if hora_salida else "",
        })

    return {
        "mejor": opciones[0],
        "top_opciones": opciones,
        "nivel_google": nivel_precio,
        "url": enlace_google,
    }


def cargar_historico():
    if not os.path.exists(CSV_FILE):
        return []
    with open(CSV_FILE, mode="r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def guardar_registro(registro):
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
        writer.writerow(registro)


def enviar_telegram(mensaje):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": mensaje,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    r = requests.post(url, json=payload, timeout=20)
    if not r.ok:
        raise RuntimeError(f"Error Telegram ({r.status_code}): {r.text}")


def main():
    if not all([SERPAPI_KEY, TELEGRAM_TOKEN, TELEGRAM_CHAT_ID]):
        raise RuntimeError("Faltan Secrets en GitHub: verifica SERPAPI_KEY, TELEGRAM_TOKEN y TELEGRAM_CHAT_ID.")

    ahora_str = datetime.now(TZ_BOGOTA).strftime("%Y-%m-%d %H:%M")
    datos = consultar_vuelos_directos()

    if not datos:
        enviar_telegram(
            f"⚠️ <b>Monitor BOG ⇄ BUE ({ahora_str})</b>\n"
            f"Sin vuelos directos disponibles para {FECHA_IDA} ➔ {FECHA_VUELTA}."
        )
        return

    mejor = datos["mejor"]
    historico = cargar_historico()
    previos = [
        int(r["precio_cop"])
        for r in historico
        if r["fecha_ida"] == FECHA_IDA and r["fecha_vuelta"] == FECHA_VUELTA
    ]

    precio_actual = mejor["precio"]
    ultimo_precio = previos[-1] if previos else None
    minimo_historico = min(previos) if previos else None
    maximo_historico = max(previos) if previos else None
    variacion = (precio_actual - ultimo_precio) if ultimo_precio is not None else 0

    hubo_alerta_fuerte = False
    if ultimo_precio is None:
        estado = "🆕 Primera lectura (Línea base)"
    elif precio_actual < minimo_historico:
        estado = f"🔥 <b>¡NUEVO MÍNIMO HISTÓRICO! ({variacion:+,} COP)</b>"
        hubo_alerta_fuerte = True
    elif variacion < 0:
        estado = f"📉 <b>Bajó {variacion:,} COP vs. lectura anterior</b>"
        hubo_alerta_fuerte = True
    elif variacion > 0:
        estado = f"📈 Subió +{variacion:,} COP"
    else:
        estado = "➖ Sin cambio frente al corte anterior"

    if precio_actual <= PRECIO_OBJETIVO_COP:
        estado += " | 🎯 <b>¡EN ZONA DE COMPRA!</b>"
        hubo_alerta_fuerte = True

    guardar_registro({
        "timestamp_bogota": ahora_str,
        "fecha_ida": FECHA_IDA,
        "fecha_vuelta": FECHA_VUELTA,
        "precio_cop": precio_actual,
        "aerolineas": mejor["aerolineas"],
        "destino_final": mejor["destino_final"],
        "escalas": 0,
        "duracion_h": mejor["duracion_h"],
        "nivel_google": datos["nivel_google"],
        "variacion_cop": variacion,
    })

    min_global = min(minimo_historico, precio_actual) if minimo_historico else precio_actual
    max_global = max(maximo_historico, precio_actual) if maximo_historico else precio_actual

    encabezado = "🚨 <b>¡ALERTA DE PRECIO EN SEMANA SANTA!</b> 🚨\n" if hubo_alerta_fuerte else ""
    lineas = [
        f"{encabezado}✈️ <b>BOG ⇄ BUE Directo (Vie 19 Mar ➔ Dom 28 Mar 2027)</b>",
        f"🕒 Corte: {ahora_str} COL\n",
        f"💰 <b>Mejor tarifa hoy: ${precio_actual:,} COP</b>",
        f"🛫 {html.escape(mejor['aerolineas'])} hacia <code>{mejor['destino_final']}</code> ({mejor['duracion_h']}h | {mejor['horario_ida']})",
        f"📊 Estado: {estado}",
        f"📉 Rango histórico visto: ${min_global:,} – ${max_global:,} COP | Google: <code>{datos['nivel_google']}</code>",
        f"🔗 <a href=\"{html.escape(datos['url'])}\">Ver y reservar en Google Flights</a>\n",
    ]

    if len(datos["top_opciones"]) > 1:
        lineas.append("📋 <b>Otras opciones directas en estas fechas:</b>")
        for op in datos["top_opciones"][1:]:
            lineas.append(
                f"• <b>${op['precio']:,} COP</b> — {html.escape(op['aerolineas'])} "
                f"a <code>{op['destino_final']}</code> ({op['horario_ida']}, {op['duracion_h']}h)"
            )

    enviar_telegram("\n".join(lineas))


if __name__ == "__main__":
    main()
