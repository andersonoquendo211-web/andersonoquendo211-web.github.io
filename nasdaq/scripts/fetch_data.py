#!/usr/bin/env python3
"""Baja velas de 1 minuto del futuro del Nasdaq (NQ=F) de la API pública de
Yahoo Finance y escribe data/market.json para la página estática.

Solo librería estándar de Python. Sin claves ni cuentas.

Qué calcula:
- Velas de la sesión actual (la sesión del futuro arranca 18:00 hora de
  Nueva York del día anterior; si la sesión actual tiene pocas velas, se
  incluye también la anterior para dar contexto).
- Cierre, máximo y mínimo de la sesión anterior.
- Perfil de volumen estimado de la sesión anterior: POC, VAH y VAL
  repartiendo el volumen de cada vela dentro de su rango y acumulando
  bandas desde el POC hasta juntar el 70% del volumen.
- Estructura: giros (máximos/mínimos locales) y un texto resumen.

Si Yahoo falla o cambia el formato, el script termina con error y NO toca
el market.json anterior: la página seguirá mostrando el último dato bueno
con su aviso de antigüedad.
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SYMBOL = "NQ=F"
def chart_url(interval, range_):
    return ("https://query1.finance.yahoo.com/v8/finance/chart/NQ%3DF"
            f"?interval={interval}&range={range_}&includePrePost=true")
NY = ZoneInfo("America/New_York")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "..", "data", "market.json")


def fetch_candles(interval="1m", range_="5d"):
    req = urllib.request.Request(chart_url(interval, range_), headers={
        "User-Agent": "Mozilla/5.0 (compatible; NasdaqADR/1.0)"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    result = payload["chart"]["result"][0]
    stamps = result["timestamp"]
    quote = result["indicators"]["quote"][0]
    candles = []
    for i, ts in enumerate(stamps):
        o, h, l, c = (quote["open"][i], quote["high"][i],
                      quote["low"][i], quote["close"][i])
        if None in (o, h, l, c):
            continue
        v = quote["volume"][i] or 0
        candles.append({"time": int(ts), "open": round(o, 2),
                        "high": round(h, 2), "low": round(l, 2),
                        "close": round(c, 2), "volume": int(v)})
    # Quitar la vela fantasma final de volumen 0 si repite el cierre.
    while len(candles) > 1 and candles[-1]["volume"] == 0 \
            and candles[-1]["open"] == candles[-1]["close"]:
        candles.pop()
    if len(candles) < 50:
        raise ValueError(f"muy pocas velas recibidas: {len(candles)}")
    return candles


def session_date(ts):
    """Fecha de sesión CME: desde las 18:00 NY ya es la sesión siguiente."""
    dt = datetime.fromtimestamp(ts, NY)
    if dt.hour >= 18:
        dt += timedelta(days=1)
    return dt.date()


def volume_profile(candles):
    """POC/VAH/VAL estimados repartiendo el volumen en el rango de cada vela."""
    lo = min(c["low"] for c in candles)
    hi = max(c["high"] for c in candles)
    span = max(hi - lo, 1.0)
    band = max(1.0, round(span / 60))          # ~60 bandas
    n = int(span // band) + 1
    vol = [0.0] * n
    for c in candles:
        rng = max(c["high"] - c["low"], 0.25)
        first = int((c["low"] - lo) // band)
        last = int((c["high"] - lo) // band)
        for b in range(max(first, 0), min(last, n - 1) + 1):
            band_lo, band_hi = lo + b * band, lo + (b + 1) * band
            overlap = min(c["high"], band_hi) - max(c["low"], band_lo)
            if overlap > 0:
                vol[b] += c["volume"] * overlap / rng
    total = sum(vol)
    if total <= 0:
        return None
    poc = max(range(n), key=lambda i: vol[i])
    up = down = poc
    acc = vol[poc]
    while acc < 0.70 * total and (up < n - 1 or down > 0):
        next_up = vol[up + 1] if up < n - 1 else -1
        next_down = vol[down - 1] if down > 0 else -1
        if next_up >= next_down:
            up += 1
            acc += vol[up]
        else:
            down -= 1
            acc += vol[down]
    return {"poc": round(lo + (poc + 0.5) * band, 2),
            "vah": round(lo + (up + 1) * band, 2),
            "val": round(lo + down * band, 2)}



def volume_nodes(candles, max_nodes=8):
    """Nodos históricos: bandas de precio con concentración alta de volumen.

    Reparte el volumen de cada vela en su rango (estimación), busca máximos
    locales de banda y se queda con los más fuertes separados entre sí.
    strength = % del volumen total histórico que cayó en esa banda.
    """
    if not candles:
        return []
    lo = min(c["low"] for c in candles); hi = max(c["high"] for c in candles)
    span = max(hi - lo, 1.0); n = 120; band = span / n
    vol = [0.0] * n
    for c in candles:
        rng = max(c["high"] - c["low"], 0.25)
        first = max(0, int((c["low"] - lo) // band))
        last = min(n - 1, int((c["high"] - lo) // band))
        for b in range(first, last + 1):
            overlap = min(c["high"], lo + (b + 1) * band) - max(c["low"], lo + b * band)
            if overlap > 0:
                vol[b] += c["volume"] * overlap / rng
    total = sum(vol)
    if total <= 0:
        return []
    # suavizar con vecinos para nodos estables
    smooth = [vol[i] + 0.5 * ((vol[i-1] if i else 0) + (vol[i+1] if i < n-1 else 0))
              for i in range(n)]
    peaks = [i for i in range(n)
             if smooth[i] >= (smooth[i-1] if i else 0)
             and smooth[i] >= (smooth[i+1] if i < n-1 else 0)]
    peaks.sort(key=lambda i: smooth[i], reverse=True)
    chosen = []
    for i in peaks:
        if any(abs(i - j) < 4 for j in chosen):
            continue
        chosen.append(i)
        if len(chosen) >= max_nodes:
            break
    return [{"price": round(lo + (i + 0.5) * band, 2),
             "strength": round(100.0 * vol[i] / total, 2)}
            for i in sorted(chosen)]

def structure(candles):
    """Giros locales (fractal de 2 velas por lado) y texto resumen."""
    swings = []
    for i in range(2, len(candles) - 2):
        h = candles[i]["high"]
        l = candles[i]["low"]
        if h > max(candles[j]["high"] for j in (i - 2, i - 1, i + 1, i + 2)):
            swings.append({"time": candles[i]["time"], "price": h,
                           "kind": "maximo"})
        elif l < min(candles[j]["low"] for j in (i - 2, i - 1, i + 1, i + 2)):
            swings.append({"time": candles[i]["time"], "price": l,
                           "kind": "minimo"})
    swings = swings[-6:]
    highs = [s["price"] for s in swings if s["kind"] == "maximo"]
    lows = [s["price"] for s in swings if s["kind"] == "minimo"]
    if len(highs) >= 2 and len(lows) >= 2:
        if highs[-1] > highs[-2] and lows[-1] > lows[-2]:
            text = "Estructura alcista: máximos y mínimos cada vez más altos."
        elif highs[-1] < highs[-2] and lows[-1] < lows[-2]:
            text = "Estructura bajista: máximos y mínimos cada vez más bajos."
        else:
            text = "Estructura en rango: giros sin dirección clara."
    else:
        text = "Estructura: aún no hay giros suficientes en la sesión."
    return {"text": text, "swings": swings}


def regroup(candles, minutes):
    """Reagrupa velas de 1 minuto a la temporalidad pedida (para estructura)."""
    step = minutes * 60
    out = []
    for c in candles:
        bucket = c["time"] - (c["time"] % step)
        if out and out[-1]["time"] == bucket:
            g = out[-1]
            g["high"] = max(g["high"], c["high"])
            g["low"] = min(g["low"], c["low"])
            g["close"] = c["close"]
            g["volume"] += c["volume"]
        else:
            out.append({"time": bucket, "open": c["open"], "high": c["high"],
                        "low": c["low"], "close": c["close"],
                        "volume": c["volume"]})
    return out


def main():
    candles = fetch_candles()
    by_session = {}
    for c in candles:
        by_session.setdefault(session_date(c["time"]), []).append(c)
    dates = sorted(by_session)
    current = by_session[dates[-1]]
    previous = by_session[dates[-2]] if len(dates) > 1 else current
    shown = candles  # histórico intradía completo (5 días en 1 min)
    hourly = fetch_candles("60m", "3mo")   # para 4 horas y nodos
    daily = fetch_candles("1d", "2y")      # para 1 día y 1 semana

    data = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "symbol": SYMBOL,
        "candles": shown,
        "previous_day": {
            "close": previous[-1]["close"],
            "high": max(c["high"] for c in previous),
            "low": min(c["low"] for c in previous),
        },
        "profile": volume_profile(previous),
        "structure": structure(regroup(shown, 5)),
        "session_start": current[0]["time"],
        "base_interval_minutes": 1,
        "hourly": hourly,
        "daily": daily,
        "nodes": volume_nodes(hourly),
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, OUT)
    print(f"OK {SYMBOL}: {len(shown)} velas 1m, {len(hourly)} horarias, {len(daily)} diarias, {len(data['nodes'])} nodos, último cierre "
          f"{shown[-1]['close']}, POC {data['profile']['poc'] if data['profile'] else '-'}"
          f" -> {os.path.normpath(OUT)}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # no tocar el JSON bueno anterior
        print(f"ERROR bajando datos de Yahoo: {exc}", file=sys.stderr)
        sys.exit(1)
