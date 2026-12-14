#!/usr/bin/env python3
"""
Módulo de Ingesta y Transformación v2 - Plastic Trade
=====================================================
Parsers estrictos y generación de llaves normalizadas anti-duplicados para:
  1. Entradas (`Datos entradas PT` -> Hoja1 -> tabla `entradas_ambientales`):
     Extrae identificación (Sitio, Año, Residuo, Mes, Cantidad) y métricas
     precalculadas directamente sin recalcular (Cols L, P, S, T, W).
  2. Salidas (`PROGRAMA_ENTREGAS` -> fila 10+ -> tabla `salidas_ambientales`):
     Extrae Fecha (Col E), Cliente/Sitio (Col G o F), OC (Col H),
     último número de Col L (ESPECIFICACIÓN), valida Col O (PZ),
     descarta excepciones estrictas y calcula:
       - total_kg = peso_L * pz_O
       - ton_co2_ec = (total_kg * 0.8) / 1000
       - ton_co2_sec = (total_kg * 1.997) / 1000
       - ton_co2_sin_emitir = ton_co2_sec - ton_co2_ec
"""

import re
import io
import datetime
import unicodedata
from typing import Any, Dict, List, Optional, Tuple, Union

import openpyxl

MESES_ORDEN = [
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"
]

MESES_MAP = {
    "1": "Enero", "01": "Enero", "ene": "Enero", "enero": "Enero", "jan": "Enero", "january": "Enero",
    "2": "Febrero", "02": "Febrero", "feb": "Febrero", "febrero": "Febrero", "february": "Febrero",
    "3": "Marzo", "03": "Marzo", "mar": "Marzo", "marzo": "Marzo", "march": "Marzo",
    "4": "Abril", "04": "Abril", "abr": "Abril", "abril": "Abril", "apr": "Abril", "april": "Abril",
    "5": "Mayo", "05": "Mayo", "may": "Mayo", "mayo": "Mayo",
    "6": "Junio", "06": "Junio", "jun": "Junio", "junio": "Junio", "june": "Junio",
    "7": "Julio", "07": "Julio", "jul": "Julio", "julio": "Julio", "july": "Julio",
    "8": "Agosto", "08": "Agosto", "ago": "Agosto", "agosto": "Agosto", "aug": "Agosto", "august": "Agosto",
    "9": "Septiembre", "09": "Septiembre", "sep": "Septiembre", "sept": "Septiembre", "septiembre": "Septiembre", "september": "Septiembre",
    "10": "Octubre", "oct": "Octubre", "octubre": "Octubre", "october": "Octubre",
    "11": "Noviembre", "nov": "Noviembre", "noviembre": "Noviembre", "november": "Noviembre",
    "12": "Diciembre", "dic": "Diciembre", "diciembre": "Diciembre", "dec": "Diciembre", "december": "Diciembre",
}

INVALID_TOKENS = {"#REF!", "#N/A", "#VALUE!", "#DIV/0!", "#NAME?", "#NUM!", "N/A", "NA", "NONE", "NULL", "-"}

# Frases descriptivas de accesorios/insumos no equivalentes a peso unitario de película (cuando no llevan KG explícito)
NON_WEIGHT_PHRASE_RE = re.compile(
    r"\b(BOLSA|CINTA|CITA|CIN|DIUREX|DYUREX|NAVE|CAL|CALIBRE|TRANSP|CARRITO|FLEJE|GRAPA|PINZA|MAQUINA|TARIMA)\b",
    re.IGNORECASE,
)


def _strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def normalizar_mes(valor: Any) -> str:
    """Convierte fecha, número o texto a nombre canónico de mes en español."""
    if valor is None:
        return "Sin Mes"
    if isinstance(valor, (datetime.datetime, datetime.date)):
        return MESES_ORDEN[valor.month - 1]
    txt = str(valor).strip()
    if not txt:
        return "Sin Mes"
    m_iso = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", txt)
    if m_iso:
        month_num = int(m_iso.group(2))
        if 1 <= month_num <= 12:
            return MESES_ORDEN[month_num - 1]
    m_dmy = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})", txt)
    if m_dmy:
        month_num = int(m_dmy.group(2))
        if 1 <= month_num <= 12:
            return MESES_ORDEN[month_num - 1]
    key = _strip_accents(txt).lower().strip(".")
    if key in MESES_MAP:
        return MESES_MAP[key]
    for prefix, canonical in MESES_MAP.items():
        if len(prefix) >= 3 and key.startswith(prefix):
            return canonical
    return txt.title()


def normalizar_texto(valor: Any) -> str:
    if valor is None:
        return ""
    s = str(valor).strip()
    s = re.sub(r"\s+", " ", s)
    return s


def normalizar_orden_compra(valor: Any) -> str:
    """Normaliza columna H (OC / Orden de Compra) a texto limpio o '' si es NA/None/inválido."""
    if valor is None or isinstance(valor, bool):
        return ""
    if isinstance(valor, float):
        if valor != valor:  # NaN
            return ""
        if valor.is_integer():
            return str(int(valor))
        return str(valor).strip()
    if isinstance(valor, int):
        return str(valor)
    s = normalizar_texto(valor)
    if not s or es_token_invalido(s):
        return ""
    return s


def es_token_invalido(valor: Any) -> bool:
    if valor is None:
        return True
    s = str(valor).strip().upper()
    if not s or s in INVALID_TOKENS:
        return True
    if "REF!" in s or "#REF" in s or "#N/A" in s or "#VALUE" in s or "#DIV/0" in s:
        return True
    return False


def to_float(valor: Any, default: float = 0.0) -> float:
    """Convierte celda Excel a float seguro, devolviendo default ante errores o vacíos."""
    if valor is None or isinstance(valor, bool):
        return default
    if isinstance(valor, (int, float)):
        if valor != valor:  # NaN
            return default
        return float(valor)
    s = str(valor).strip()
    if not s or es_token_invalido(s):
        return default
    s = s.replace(",", "").replace("$", "").replace("%", "").strip()
    try:
        val = float(s)
        return default if val != val else val
    except ValueError:
        return default


def to_int(valor: Any, default: Optional[int] = None) -> Optional[int]:
    if valor is None:
        return default
    if isinstance(valor, (datetime.datetime, datetime.date)):
        return valor.year
    f = to_float(valor, default=-999999.0)
    if f == -999999.0:
        return default
    return int(round(f))


def parse_fecha(valor: Any) -> Tuple[Optional[str], str, Optional[int]]:
    """Extrae (fecha_iso, mes_canonico, anio) de una celda de fecha."""
    if valor is None:
        return None, "Sin Mes", None
    if isinstance(valor, datetime.datetime):
        d = valor.date()
        return d.isoformat(), MESES_ORDEN[d.month - 1], d.year
    if isinstance(valor, datetime.date):
        return valor.isoformat(), MESES_ORDEN[valor.month - 1], valor.year
    txt = str(valor).strip()
    if not txt or es_token_invalido(txt):
        return None, "Sin Mes", None

    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d-%m-%y", "%m/%d/%Y"):
        try:
            dt = datetime.datetime.strptime(txt[:10], fmt)
            return dt.date().isoformat(), MESES_ORDEN[dt.month - 1], dt.year
        except ValueError:
            continue

    mes = normalizar_mes(txt)
    m_year = re.search(r"(20\d{2})", txt)
    anio = int(m_year.group(1)) if m_year else None
    return txt[:20], mes, anio


def extraer_peso_especificacion(valor_l: Any) -> Optional[float]:
    """
    Extrae el ÚLTIMO número de la columna L (ESPECIFICACIÓN), tenga o no 'KG' al final.
    Ejemplos válidos:
      - '18 60 1.5' -> 1.5
      - '18 70 1.2 KG' -> 1.2
      - '5 80 .4 KG ' -> 0.4
      - '18 40 1.3 KG (SIN REFUERZO)' -> 1.3
    Excepciones estrictas (retorna None):
      - Celda vacía o error Excel (#REF!, #N/A, etc.)
      - Sin ningún número o solo frase/texto
      - Accesorios/insumos con dimensiones/calibres sin unidad KG
    """
    if valor_l is None:
        return None
    if isinstance(valor_l, (int, float)) and not isinstance(valor_l, bool):
        val = float(valor_l)
        return val if val > 0 and val == val else None

    texto = str(valor_l).strip()
    if not texto or es_token_invalido(texto):
        return None

    has_kg = bool(re.search(r"\bKG\b|KG\b", texto, re.IGNORECASE))
    if not has_kg and NON_WEIGHT_PHRASE_RE.search(texto):
        return None

    texto_norm = re.sub(r"(\d),(\d)", r"\1.\2", texto)
    matches = re.findall(r"(?:\d+\.\d+|\.\d+|\d+)", texto_norm)
    if not matches:
        return None

    if has_kg:
        kg_matches = re.findall(r"((?:\d+\.\d+|\.\d+|\d+))\s*KG\b", texto_norm, re.IGNORECASE)
        if kg_matches:
            val = float(kg_matches[-1])
            return val if val > 0 else None

    try:
        val = float(matches[-1])
        return val if val > 0 else None
    except ValueError:
        return None


def validar_piezas_salidas(valor_o: Any) -> Optional[float]:
    """
    Valida columna O (PZ) de PROGRAMA_ENTREGAS.
    Descarta si contiene REF / #REF!, es vacía, no numérica o <= 0.
    """
    if valor_o is None or isinstance(valor_o, bool):
        return None
    if isinstance(valor_o, str):
        up = valor_o.strip().upper()
        if not up or "REF" in up or up in INVALID_TOKENS:
            return None
    val = to_float(valor_o, default=-1.0)
    if val <= 0:
        return None
    return val


# ==========================================
# LLAVES NORMALIZADAS ANTI-DUPLICADOS
# ==========================================
def build_entrada_dedup_key(rec: Dict[str, Any]) -> Tuple[str, int, str, str, float]:
    """
    Llave normalizada para `entradas_ambientales`:
    (sitio.strip().lower(), int(anio), residuo.strip().lower(), mes.strip().lower(), round(float(cantidad), 4))
    """
    return (
        str(rec.get("sitio") or "").strip().lower(),
        int(rec.get("anio") or 0),
        str(rec.get("residuo") or "").strip().lower(),
        str(rec.get("mes") or "").strip().lower(),
        round(float(rec.get("cantidad") or 0.0), 4),
    )


def build_salida_dedup_key(rec: Dict[str, Any]) -> Tuple[str, str, str, str, float]:
    """
    Llave normalizada para `salidas_ambientales`:
    (str(fecha_entrega or "").strip(), sitio_cliente.strip().lower(),
     str(orden_compra or "").strip().lower(), especificacion_raw.strip().lower(), round(float(piezas), 4))
    """
    fecha_entrega = rec.get("fecha_entrega") if rec.get("fecha_entrega") is not None else rec.get("fecha")
    sitio_cliente = rec.get("sitio_cliente") if rec.get("sitio_cliente") is not None else rec.get("cliente")
    orden_compra = rec.get("orden_compra") or ""
    especificacion_raw = (
        rec.get("especificacion_raw") if rec.get("especificacion_raw") is not None else rec.get("especificacion")
    )
    return (
        str(fecha_entrega or "").strip(),
        str(sitio_cliente or "").strip().lower(),
        str(orden_compra or "").strip().lower(),
        str(especificacion_raw or "").strip().lower(),
        round(float(rec.get("piezas") or 0.0), 4),
    )


def parse_entradas_excel(
    file_source: Union[str, bytes, io.BytesIO],
    filename: str = "Datos entradas PT.xlsx"
) -> Dict[str, Any]:
    """
    Lee archivo Excel de Entradas (`Datos entradas PT`, pestaña `Hoja1`).
    Columnas exactas (sin recalcular métricas):
      - Col A (0): Sitio -> sitio
      - Col B (1): Año -> anio
      - Col C (2): Residuo -> residuo
      - Col D (3): Mes -> mes
      - Col E (4): Cantidad -> cantidad
      - Col L (11): co2 sin emitir por EC -> co2_sin_emitir_ec
      - Col P (15): Árboles Sin talar por cono -> arboles_sin_talar_cono
      - Col S (18): Energía kW/hr No consumidos por cono -> energia_kwh_cono
      - Col T (19): L agua no consumidos por cono -> agua_litros_cono
      - Col W (22): L Combustible fósil no consumidos por cono3 -> combustible_litros_cono
    """
    if isinstance(file_source, bytes):
        stream = io.BytesIO(file_source)
    else:
        stream = file_source

    wb = openpyxl.load_workbook(stream, data_only=True, read_only=True)
    sheet_name = wb.sheetnames[0]
    for name in wb.sheetnames:
        if name.strip().lower() == "hoja1":
            sheet_name = name
            break

    ws = wb[sheet_name]
    records: List[Dict[str, Any]] = []
    descartadas = 0
    total_leidas = 0
    header_found = False

    def _cell(row_tuple, idx: int):
        return row_tuple[idx] if idx < len(row_tuple) else None

    for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if not row or all(v is None or str(v).strip() == "" for v in row):
            continue

        col_a = normalizar_texto(_cell(row, 0))
        col_c = normalizar_texto(_cell(row, 2))
        col_d = _cell(row, 3)

        if not header_found:
            a_low = _strip_accents(col_a).lower()
            c_low = _strip_accents(col_c).lower()
            if "sitio" in a_low or "residuo" in c_low or "cliente" in a_low or (row_idx == 1 and not to_int(_cell(row, 1))):
                header_found = True
                continue
            header_found = True

        total_leidas += 1

        if not col_a or col_a.upper() in {"TOTAL", "TOTAL GENERAL", "SUBTOTAL", "SITIO"}:
            descartadas += 1
            continue
        if not col_c or col_c.upper() in {"TOTAL", "RESIDUO", "TIPO DE RESIDUO"}:
            descartadas += 1
            continue

        anio = int(to_int(_cell(row, 1), default=datetime.date.today().year) or datetime.date.today().year)
        mes = normalizar_mes(col_d)
        cantidad = round(to_float(_cell(row, 4)), 4)
        co2_ec = round(to_float(_cell(row, 11)), 6)
        arboles = round(to_float(_cell(row, 15)), 4)
        energia_kw = round(to_float(_cell(row, 18)), 4)
        agua_l = round(to_float(_cell(row, 19)), 4)
        combustible_l = round(to_float(_cell(row, 22)), 4)

        if cantidad == 0 and co2_ec == 0 and arboles == 0 and energia_kw == 0 and agua_l == 0 and combustible_l == 0:
            descartadas += 1
            continue

        records.append({
            "sitio": col_a,
            "anio": anio,
            "residuo": col_c,
            "mes": mes,
            "cantidad": cantidad,
            "co2_sin_emitir_ec": co2_ec,
            "arboles_sin_talar_cono": arboles,
            "energia_kwh_cono": energia_kw,
            "agua_litros_cono": agua_l,
            "combustible_litros_cono": combustible_l,
        })

    wb.close()
    return {
        "hoja": sheet_name,
        "records": records,
        "total_leidas": total_leidas,
        "validas": len(records),
        "descartadas": descartadas,
    }


def parse_salidas_excel(
    file_source: Union[str, bytes, io.BytesIO],
    filename: str = "PROGRAMA_ENTREGAS.xlsx"
) -> Dict[str, Any]:
    """
    Lee archivo Excel de Salidas (`PROGRAMA_ENTREGAS`, encabezados fila 9, datos desde fila 10).
    Reglas estrictas:
      - Col E (4): Fecha -> fecha_entrega, mes
      - Col G (6) o Col F (5): Cliente / Sitio -> sitio_cliente
      - Col H (7): OC / Orden de Compra -> orden_compra ("" si NA/None)
      - Col L (11): ESPECIFICACIÓN -> especificacion_raw y peso_unitario_kg (último número con o sin KG)
      - Col O (14): PZ -> piezas (descarta si contiene REF/#REF!, vacía o <= 0)
      - Cálculos por fila válida:
          total_kg = peso_L * pz_O
          ton_co2_ec = (total_kg * 0.8) / 1000
          ton_co2_sec = (total_kg * 1.997) / 1000
          ton_co2_sin_emitir = ton_co2_sec - ton_co2_ec
    """
    if isinstance(file_source, bytes):
        stream = io.BytesIO(file_source)
    else:
        stream = file_source

    wb = openpyxl.load_workbook(stream, data_only=True, read_only=True)
    sheet_name = None
    for name in wb.sheetnames:
        if name.strip().upper() == "PROGRAMA_ENTREGAS":
            sheet_name = name
            break
    if sheet_name is None:
        for name in wb.sheetnames:
            if "PROGRAMA" in name.upper() or "ENTREGA" in name.upper():
                sheet_name = name
                break
    if sheet_name is None:
        sheet_name = wb.sheetnames[0]

    ws = wb[sheet_name]
    records: List[Dict[str, Any]] = []
    total_leidas = 0
    descartadas_o = 0
    descartadas_l = 0

    def _cell(row_tuple, idx: int):
        return row_tuple[idx] if idx < len(row_tuple) else None

    for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if row_idx < 10:
            continue
        if not row or all(v is None or str(v).strip() == "" for v in row):
            continue

        total_leidas += 1

        # Validar Col O (index 14) = PZ
        pz_val = validar_piezas_salidas(_cell(row, 14))
        if pz_val is None:
            descartadas_o += 1
            continue

        # Validar y extraer peso de Col L (index 11) = ESPECIFICACIÓN
        spec_raw = _cell(row, 11)
        peso_l = extraer_peso_especificacion(spec_raw)
        if peso_l is None:
            descartadas_l += 1
            continue

        # Fecha (Col E, index 4) y Mes derivado
        fecha_iso, mes, _ = parse_fecha(_cell(row, 4))

        # Cliente / Sitio (Col G index 6, fallback Col F index 5)
        col_g = normalizar_texto(_cell(row, 6))
        col_f = normalizar_texto(_cell(row, 5))
        if not es_token_invalido(col_g):
            sitio_cliente = col_g
        elif not es_token_invalido(col_f):
            sitio_cliente = col_f
        else:
            sitio_cliente = "Sin Cliente"

        # Orden de Compra (Col H, index 7)
        orden_compra = normalizar_orden_compra(_cell(row, 7))

        # Cálculos exactos
        total_kg = round(peso_l * pz_val, 4)
        ton_co2_ec = round((total_kg * 0.8) / 1000.0, 6)
        ton_co2_sec = round((total_kg * 1.997) / 1000.0, 6)
        ton_co2_sin_emitir = round(ton_co2_sec - ton_co2_ec, 6)

        especificacion_str = normalizar_texto(spec_raw)

        records.append({
            "fecha_entrega": fecha_iso or "",
            "mes": mes,
            "sitio_cliente": sitio_cliente,
            "orden_compra": orden_compra,
            "especificacion_raw": especificacion_str,
            "peso_unitario_kg": round(peso_l, 4),
            "piezas": round(pz_val, 4),
            "total_kg": total_kg,
            "ton_co2_ec": ton_co2_ec,
            "ton_co2_sec": ton_co2_sec,
            "ton_co2_sin_emitir": ton_co2_sin_emitir,
        })

    wb.close()
    return {
        "hoja": sheet_name,
        "records": records,
        "total_leidas": total_leidas,
        "validas": len(records),
        "descartadas": descartadas_o + descartadas_l,
        "descartadas_pz": descartadas_o,
        "descartadas_especificacion": descartadas_l,
    }


def generar_datos_demo() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Genera un conjunto realista y balanceado para el Modo Demo Excel sin alterar Supabase."""
    # co2_sin_emitir_ec almacenado en kg (igual que Datos entradas PT 2026.xlsx);
    # el dashboard divide entre 1000 para mostrar toneladas (tCO2e).
    demo_entradas_raw = [
        ("Quaker Nau", 2026, "Playo", "Enero", 18500, 64750.0, 0, 0, 0, 0),
        ("Quaker Nau", 2026, "Cono", "Enero", 4200, 5031.6, 71.4, 17640, 117600, 1344),
        ("Quaker Nau", 2026, "Cartón", "Febrero", 12400, 10564.8, 210.8, 52080, 347200, 3968),
        ("Quaker Nau", 2026, "Playo", "Febrero", 21300, 74550.0, 0, 0, 0, 0),
        ("Quaker Nau", 2026, "Cono", "Marzo", 5100, 6109.8, 86.7, 21420, 142800, 1632),
        ("Alpura La Venta", 2026, "Playo", "Enero", 16200, 56700.0, 0, 0, 0, 0),
        ("Alpura La Venta", 2026, "Cono", "Febrero", 3600, 4312.8, 61.2, 15120, 100800, 1152),
        ("Alpura La Venta", 2026, "Tarima", "Marzo", 8750, 1750.0, 0, 0, 0, 0),
        ("Alpura La Venta", 2026, "Playo", "Abril", 19800, 69300.0, 0, 0, 0, 0),
        ("Pernod SMO", 2026, "Cartón", "Enero", 9500, 8094.0, 161.5, 39900, 266000, 3040),
        ("Pernod SMO", 2026, "Playo", "Marzo", 14900, 52150.0, 0, 0, 0, 0),
        ("Pernod SMO", 2026, "Chatarra", "Abril", 6200, 16492.0, 0, 0, 0, 0),
        ("MXCD05", 2026, "Playo", "Mayo", 24600, 86100.0, 0, 0, 0, 0),
        ("MXCD05", 2026, "Cono", "Mayo", 6400, 7667.2, 108.8, 26880, 179200, 2048),
        ("MXCD05", 2026, "Cartón", "Junio", 15200, 12950.4, 258.4, 63840, 425600, 4864),
        ("Quaker Nau", 2026, "Playo", "Junio", 22100, 77350.0, 0, 0, 0, 0),
    ]
    entradas = []
    for idx, row in enumerate(demo_entradas_raw, start=1):
        sitio, anio, residuo, mes, cant, co2, arb, ener, agua, comb = row
        entradas.append({
            "id": idx,
            "sitio": sitio,
            "anio": anio,
            "residuo": residuo,
            "mes": mes,
            "cantidad": float(cant),
            "co2_sin_emitir_ec": float(co2),
            "arboles_sin_talar_cono": float(arb),
            "energia_kwh_cono": float(ener),
            "agua_litros_cono": float(agua),
            "combustible_litros_cono": float(comb),
        })

    demo_salidas_raw = [
        ("2026-01-14", "Enero", "Quaker Nau", "OC-1001", "18 70 1.2 KG", 1.2, 4500),
        ("2026-01-22", "Enero", "Alpura La Venta", "OC-1002", "18 60 1.5", 1.5, 3800),
        ("2026-02-11", "Febrero", "VALEO", "OC-1003", "18 70 1.2 KG", 1.2, 5200),
        ("2026-02-19", "Febrero", "COPAMEX", "OC-1004", "17.5 45 1.5 KG", 1.5, 4100),
        ("2026-03-08", "Marzo", "Quaker Nau", "OC-1005", "18 60 1.5", 1.5, 6200),
        ("2026-03-21", "Marzo", "CONDUMEX, S.A. de C.V.", "OC-1006", "12 70 1.2 KG", 1.2, 3400),
        ("2026-04-12", "Abril", "Alpura La Venta", "OC-1007", "18 60 1.45 KG", 1.45, 5900),
        ("2026-04-25", "Abril", "Pernod SMO", "OC-1008", "18 70 1.9 KG", 1.9, 3100),
        ("2026-05-15", "Mayo", "MXCD05", "OC-1009", "18 60 1.5", 1.5, 7400),
        ("2026-06-10", "Junio", "Quaker Nau", "OC-1010", "18 70 1.2 KG", 1.2, 6800),
        ("2026-06-24", "Junio", "VALEO", "OC-1011", "18 60 1.76 KG", 1.76, 4200),
    ]
    salidas = []
    for idx, row in enumerate(demo_salidas_raw, start=1):
        fecha, mes, cliente, oc, spec, peso, pz = row
        total_kg = round(peso * pz, 4)
        ton_ec = round((total_kg * 0.8) / 1000.0, 6)
        ton_sec = round((total_kg * 1.997) / 1000.0, 6)
        ton_sin = round(ton_sec - ton_ec, 6)
        salidas.append({
            "id": idx,
            "fecha_entrega": fecha,
            "mes": mes,
            "sitio_cliente": cliente,
            "orden_compra": oc,
            "especificacion_raw": spec,
            "peso_unitario_kg": peso,
            "piezas": float(pz),
            "total_kg": total_kg,
            "ton_co2_ec": ton_ec,
            "ton_co2_sec": ton_sec,
            "ton_co2_sin_emitir": ton_sin,
        })

    return entradas, salidas
