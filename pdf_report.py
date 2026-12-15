#!/usr/bin/env python3
"""
Generador de Reporte Ejecutivo PDF - Plastic Trade v2
=====================================================
Utiliza ReportLab para generar un PDF corporativo de alta calidad con:
  - Encabezado Plastic Trade + fecha + filtros aplicados (Sitio, Mes, Residuo)
  - Bloque A: KPIs acumulados de Entradas
  - Bloque B: KPIs acumulados de Salidas
  - Gráficas actuales en alta resolución (desde imágenes base64 de Chart.js)
  - Sección obligatoria de Metodología y Referencia Científica (RSC Sustainability 2025)
"""

import io
import re
import base64
import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    Image as RLImage,
    HRFlowable,
    KeepTogether,
)

PT_BLUE = colors.HexColor("#0088D6")
PT_BLUE_LIGHT = colors.HexColor("#E0F2FE")
PT_GREEN = colors.HexColor("#78BE20")
PT_GREEN_LIGHT = colors.HexColor("#ECFCCB")
PT_DARK = colors.HexColor("#0F172A")
PT_MUTED = colors.HexColor("#475569")
PT_BORDER = colors.HexColor("#CBD5E1")
PT_BG = colors.HexColor("#F8FAFC")

REFERENCIA_CIENTIFICA_TEXTO = (
    "Metodología de cálculo de factores de emisión (Economía Circular vs. Sin Economía Circular) basada en: "
    "RSC Sustainability, 2025, 3, 3166 (DOI: 10.1039/d5su00284b, pág. 6). Enlace: "
    "https://rscj.silverchair-cdn.com/rscj/content_public/journal/su/3/7/10.1039_d5su00284b/1/d5su00284b.pdf"
    "?Expires=1800030344&Signature=FN1wZtBzmj1AyvNVbIbjblydA0GN~f-~dCtmdunjZaSYRh3dmEbn2-FN21~54u3nLp6W-lGzV1jmxx0fsOJk2hLXxKFjvdeosZK~8DRILMA3UqjxAFJQUjLinOoPWUdJVRETgqNsQRfK7qQ9QhMS-rJuDaQ916VhHLPg8WbyJFTzJtM5U7M54aOLZ0-yx4wqmnKNB8aaLVmiLBPFVynHHugLVr11KqXYktX2hg-pdjTuQJK22waMevcK5TUcii6JE4mR8pX7LYc3PmjuTBfWyZpkoPYb3fNSPYPtega1vD0Tz3ZkOaPR2bb-UDPOvm-zScUsNIwoyMNXVJb48A9JbQ__&Key-Pair-Id=APKAIE5G5CRDK6RD3PGA#page=6"
)


def _fmt_num(val: Any, decimals: int = 2) -> str:
    try:
        num = float(val or 0)
    except (ValueError, TypeError):
        num = 0.0
    return f"{num:,.{decimals}f}"


_SUBSCRIPT_MAP = str.maketrans("\u2080\u2081\u2082\u2083\u2084\u2085\u2086\u2087\u2088\u2089", "0123456789")
_UNIDADES_EC_RE = re.compile(r"\s*/\s*unidades\s+e" + r"c", re.IGNORECASE)


def clean_pdf_text(val: Any) -> str:
    """
    Sanitizador final para todo texto dibujado en ReportLab:
      - Reemplaza subíndices Unicode (incluyendo U+2082) por dígitos ASCII estándar ('2').
      - Elimina cualquier sufijo heredado de unidad secundaria extra.
      - Sustituye viñetas fuera de WinAnsi por viñeta estándar.
    """
    text = str(val or "")
    text = text.translate(_SUBSCRIPT_MAP).replace("\u2082", "2").replace("\u25cf", "•")
    text = _UNIDADES_EC_RE.sub("", text)
    return text.strip()


def _pdf_safe(val: Any) -> str:
    return clean_pdf_text(val)


def _decode_base64_image(data_url: str, max_width: float, max_height: float) -> Optional[RLImage]:
    if not data_url or not isinstance(data_url, str):
        return None
    try:
        if "," in data_url:
            _, b64_data = data_url.split(",", 1)
        else:
            b64_data = data_url
        img_bytes = base64.b64decode(b64_data)
        buf = io.BytesIO(img_bytes)
        from PIL import Image as PILImage
        with PILImage.open(io.BytesIO(img_bytes)) as pil_im:
            w, h = pil_im.size
        if w <= 0 or h <= 0:
            return None
        ratio = min(max_width / float(w), max_height / float(h))
        return RLImage(buf, width=w * ratio, height=h * ratio)
    except Exception:
        return None


def generar_pdf_ejecutivo(
    dashboard_data: Dict[str, Any],
    filtros: Dict[str, str],
    chart_images: Optional[Dict[str, str]] = None,
    logo_path: Optional[Path] = None,
    modo_demo: bool = False,
) -> bytes:
    """Genera el reporte PDF ejecutivo en memoria y retorna sus bytes."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=0.55 * inch,
        rightMargin=0.55 * inch,
        topMargin=0.5 * inch,
        bottomMargin=0.55 * inch,
        title="PLASTIC TRADE | REPORTE DE SOSTENIBILIDAD",
        author="Plastic Trade Smart Packaging",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "PTTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=20,
        textColor=PT_DARK,
        spaceAfter=2,
    )
    subtitle_style = ParagraphStyle(
        "PTSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=PT_MUTED,
    )
    section_blue = ParagraphStyle(
        "PTSectionBlue",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=14,
        textColor=PT_BLUE,
        spaceBefore=10,
        spaceAfter=6,
    )
    section_green = ParagraphStyle(
        "PTSectionGreen",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=14,
        textColor=PT_GREEN,
        spaceBefore=10,
        spaceAfter=6,
    )
    kpi_label_style = ParagraphStyle(
        "KpiLabel",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.5,
        leading=10,
        textColor=PT_MUTED,
    )
    kpi_val_style = ParagraphStyle(
        "KpiVal",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=12.5,
        leading=15,
        textColor=PT_DARK,
    )
    kpi_unit_style = ParagraphStyle(
        "KpiUnit",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7.5,
        leading=9.5,
        textColor=PT_MUTED,
    )
    ref_title_style = ParagraphStyle(
        "RefTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=12,
        textColor=PT_DARK,
        spaceAfter=4,
    )
    ref_body_style = ParagraphStyle(
        "RefBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7.2,
        leading=10,
        textColor=PT_MUTED,
        wordWrap="CJK",
    )

    story: List[Any] = []
    usable_width = letter[0] - 1.1 * inch

    def P(text: Any, style: ParagraphStyle) -> Paragraph:
        return Paragraph(clean_pdf_text(text), style)

    # 1. ENCABEZADO CORPORATIVO
    now_str = datetime.datetime.now().strftime("%d/%m/%Y %H:%M")
    demo_tag = "  |  [MODO DEMO]" if modo_demo else ""
    header_text = [
        P("PLASTIC TRADE | REPORTE DE SOSTENIBILIDAD", title_style),
        P(f"Smart Packaging | Plataforma de Métricas de Economía Circular • Generado: {now_str}{demo_tag}", subtitle_style),
    ]

    if logo_path and logo_path.exists():
        try:
            from PIL import Image as PILImage
            with PILImage.open(logo_path) as pil_logo:
                lw, lh = pil_logo.size
            max_h = 0.65 * inch
            max_w = 1.65 * inch
            sc = min(max_w / lw, max_h / lh)
            logo_img = RLImage(str(logo_path), width=lw * sc, height=lh * sc)
            hdr_tbl = Table([[logo_img, header_text]], colWidths=[1.8 * inch, usable_width - 1.8 * inch])
            hdr_tbl.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]))
            story.append(hdr_tbl)
        except Exception:
            story.extend(header_text)
    else:
        story.extend(header_text)

    story.append(Spacer(1, 6))
    story.append(HRFlowable(width="100%", thickness=1.5, color=PT_BLUE, spaceAfter=8))

    # 2. FILTROS APLICADOS
    f_sitio = clean_pdf_text(filtros.get("sitio") or "Todos los Sitios / Clientes")
    f_mes = clean_pdf_text(filtros.get("mes") or "Todos los Meses")
    f_residuo = clean_pdf_text(filtros.get("residuo") or "Todos los Residuos")

    filtros_tbl = Table(
        [[
            P(f"<b>Sitio / Cliente:</b> {f_sitio}", subtitle_style),
            P(f"<b>Mes:</b> {f_mes}", subtitle_style),
            P(f"<b>Residuo:</b> {f_residuo}", subtitle_style),
        ]],
        colWidths=[usable_width * 0.42, usable_width * 0.28, usable_width * 0.30],
    )
    filtros_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), PT_BG),
        ("BOX", (0, 0), (-1, -1), 0.7, PT_BORDER),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(filtros_tbl)
    story.append(Spacer(1, 8))

    # EVALUACIÓN CONDICIONAL PREVIA (OMITIR BLOQUES Y GRÁFICAS SIN DATOS / TODO EN 0)
    ent = dashboard_data.get("entradas") or {}
    sal = dashboard_data.get("salidas") or {}
    vis = dashboard_data.get("visibilidad_graficas") or {}
    graficas_data = dashboard_data.get("graficas") or {}
    charts = chart_images or {}

    ent_cantidad = float(ent.get("cantidad_total") or 0)
    ent_co2 = float(ent.get("co2_ec") or 0)
    tiene_entradas = (int(ent.get("registros") or 0) > 0) and (ent_cantidad > 0 or ent_co2 > 0)
    if "tiene_entradas" in vis:
        tiene_entradas = bool(vis["tiene_entradas"]) and tiene_entradas

    sal_kg = float(sal.get("total_kg") or 0)
    sal_ahorro = float(sal.get("ton_co2_sin_emitir") or 0)
    tiene_salidas = (int(sal.get("registros") or 0) > 0) and (sal_kg > 0 or sal_ahorro > 0)
    if "tiene_salidas" in vis:
        tiene_salidas = bool(vis["tiene_salidas"]) and tiene_salidas

    sitios_labels = (graficas_data.get("desempeno_sitios") or {}).get("labels") or []
    sitios_activos_count = int(vis.get("sitios_activos_count", len(sitios_labels)))
    mostrar_sitios = bool(vis.get("mostrar_desempeno_sitios", sitios_activos_count >= 2)) and (sitios_activos_count >= 2)

    dist_res = graficas_data.get("distribucion_residuos") or {}
    res_labels_raw = dist_res.get("labels") or []
    res_kgs_raw = dist_res.get("cantidades") or []
    res_co2s_raw = dist_res.get("co2_ec") or []
    res_items_validos = [
        (
            r_name,
            float(res_kgs_raw[i] if i < len(res_kgs_raw) else 0),
            float(res_co2s_raw[i] if i < len(res_co2s_raw) else 0),
        )
        for i, r_name in enumerate(res_labels_raw)
        if float(res_kgs_raw[i] if i < len(res_kgs_raw) else 0) > 0
    ]
    tiene_residuos = len(res_items_validos) > 0

    def _kpi_cell(label: str, value: str, unit: str, accent_color=PT_BLUE):
        return [
            P(f"<font color='{accent_color.hexval()}'>•</font> {clean_pdf_text(label)}", kpi_label_style),
            Spacer(1, 2),
            P(value, kpi_val_style),
            P(unit, kpi_unit_style),
        ]

    # 3. BLOQUE A: INDICADORES DE SOSTENIBILIDAD (ENTRADAS) — SOLO SI tiene_entradas == True
    if tiene_entradas:
        story.append(P("BLOQUE A. INDICADORES DE SOSTENIBILIDAD", section_blue))

        ent_grid = [
            [
                _kpi_cell("CANTIDAD RECUPERADA", _fmt_num(ent_cantidad, 2), "Kilogramos (kg)", PT_BLUE),
                _kpi_cell("CO2e SIN EMITIR (EC)", _fmt_num(ent_co2, 2), "tCO2e", PT_BLUE),
                _kpi_cell("ÁRBOLES SIN TALAR", _fmt_num(ent.get("arboles", 0), 2), "Árboles preservados (cono)", PT_GREEN),
            ],
            [
                _kpi_cell("ENERGÍA NO CONSUMIDA", _fmt_num(ent.get("energia_kw", 0), 2), "kW/hr ahorrados", PT_BLUE),
                _kpi_cell("AGUA NO CONSUMIDA", _fmt_num(ent.get("agua_l", 0), 2), "Litros preservados", PT_BLUE),
                _kpi_cell("COMBUSTIBLE NO CONSUMIDO", _fmt_num(ent.get("combustible_l", 0), 2), "Litros fósiles evitados", PT_GREEN),
            ],
        ]
        ent_tbl = Table(ent_grid, colWidths=[usable_width / 3.0] * 3)
        ent_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.6, PT_BORDER),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story.append(ent_tbl)
        story.append(Spacer(1, 8))

        # 3.1 PODIO TOP 3 SITIOS CON MÁS AHORRO DE CO2 (BLOQUE A - ENTRADAS)
        top3_sitios = [
            item for item in (ent.get("top3_sitios_co2") or [])
            if float(item.get("co2_ec") or 0) > 0
        ]
        if top3_sitios:
            top3_rows = [[
                P("<b>Pos.</b>", kpi_label_style),
                P("<b>Sitio (Top 3 Ahorro CO2e — Entradas)</b>", kpi_label_style),
                P("<b>CO2e Sin Emitir (EC)</b>", kpi_label_style),
                P("<b>Cantidad (kg)</b>", kpi_label_style),
                P("<b>% vs #1</b>", kpi_label_style),
            ]]
            for item in top3_sitios:
                pos = item.get("posicion", "-")
                top3_rows.append([
                    P(f"<b>#{pos}</b>", subtitle_style),
                    P(f"<b>{clean_pdf_text(item.get('sitio', ''))}</b>", subtitle_style),
                    P(f"<b>{_fmt_num(item.get('co2_ec', 0), 2)} tCO2e</b>", subtitle_style),
                    P(f"{_fmt_num(item.get('cantidad', 0), 2)} kg", subtitle_style),
                    P(f"{_fmt_num(item.get('porcentaje_vs_top1', 0), 1)}%", subtitle_style),
                ])
            top3_tbl = Table(
                top3_rows,
                colWidths=[
                    usable_width * 0.09,
                    usable_width * 0.39,
                    usable_width * 0.22,
                    usable_width * 0.18,
                    usable_width * 0.12,
                ],
            )
            top3_tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), PT_BLUE_LIGHT),
                ("BACKGROUND", (0, 1), (-1, 1), PT_GREEN_LIGHT),
                ("BACKGROUND", (0, 2), (-1, -1), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.5, PT_BORDER),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]))
            story.append(KeepTogether([
                P("Top 3 Sitios con Mayor Ahorro de CO2e (Bloque A • Entradas)", ref_title_style),
                top3_tbl,
                Spacer(1, 8),
            ]))

        # 3.2 GRÁFICA DE LÍNEA DE TENDENCIA MENSUAL DE ENTRADAS (BLOQUE A)
        img_ent_linea = _decode_base64_image(
            charts.get("chart_entradas_linea", ""),
            max_width=usable_width - 0.2 * inch,
            max_height=2.25 * inch,
        )
        if img_ent_linea:
            story.append(KeepTogether([
                P("Tendencia Mensual de CO2e Sin Emitir — Entradas (Ene – Dic)", ref_title_style),
                img_ent_linea,
                Spacer(1, 8),
            ]))

    # 4. BLOQUE B: KPIs DE SALIDAS — SOLO SI tiene_salidas == True
    if tiene_salidas:
        story.append(P("BLOQUE B • DASHBOARD DE SALIDAS (Programa de Entregas — Economía Circular)", section_green))

        sal_grid = [
            [
                _kpi_cell("CO2e CON ECONOMÍA CIRCULAR (CO2EC)", _fmt_num(sal.get("ton_co2_ec", 0), 3), "Toneladas CO2e (0.8 kg/kg)", PT_BLUE),
                _kpi_cell("CO2e SIN ECONOMÍA CIRCULAR (CO2sEC)", _fmt_num(sal.get("ton_co2_sec", 0), 3), "Toneladas CO2e (1.997 kg/kg)", colors.HexColor("#64748B")),
                _kpi_cell("CO2e SIN EMITIR (AHORRO NETO)", _fmt_num(sal_ahorro, 3), "Toneladas CO2e evitadas", PT_GREEN),
            ]
        ]
        sal_tbl = Table(sal_grid, colWidths=[usable_width / 3.0] * 3)
        sal_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (1, 0), colors.white),
            ("BACKGROUND", (2, 0), (2, 0), PT_GREEN_LIGHT),
            ("GRID", (0, 0), (-1, -1), 0.6, PT_BORDER),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story.append(sal_tbl)

        sal_vol_text = (
            f"<b>Volumen de Salidas Entregado:</b> {_fmt_num(sal_kg, 2)} kg  •  "
            f"{_fmt_num(sal.get('total_piezas', 0), 0)} piezas  •  "
            f"{sal.get('registros', 0)} entregas válidas registradas."
        )
        story.append(Spacer(1, 4))
        story.append(P(sal_vol_text, subtitle_style))
        story.append(Spacer(1, 8))

    if not tiene_entradas and not tiene_salidas:
        story.append(P("<i>No se encontraron registros con datos mayores a cero para los filtros aplicados.</i>", subtitle_style))
        story.append(Spacer(1, 8))

    # 5. GRÁFICAS RENDERIZADAS (SOLO LAS QUE TIENEN DATOS REALES)
    chart_specs = []
    if mostrar_sitios:
        chart_specs.append(("chart_sitios", "Desempeño Ambiental por Sitio / Cliente (tCO2e)"))
    if tiene_salidas:
        chart_specs.append(
            (
                "chart_comparativa_salidas",
                "Comparativa de Emisiones en Salidas: Sin Economía Circular vs. Con Economía Circular (tCO2e)",
            )
        )
    if tiene_residuos:
        chart_specs.append(("chart_residuos", "Distribución por Tipo de Residuo (kg)"))
    chart_specs.append(("chart_ia", "Gráfico Analítico Generado con IA"))

    chart_num = 1
    for key, titulo in chart_specs:
        img_data = charts.get(key)
        if not img_data:
            continue
        rl_img = _decode_base64_image(img_data, max_width=usable_width - 0.2 * inch, max_height=2.45 * inch)
        if rl_img:
            block = [
                P(f"{chart_num}. {titulo}", ref_title_style),
                rl_img,
                Spacer(1, 8),
            ]
            story.append(KeepTogether(block))
            chart_num += 1

    # Resumen tabular en kilogramos (kg) de Distribución por Tipo de Residuo — SOLO SI tiene_residuos == True
    if tiene_residuos:
        res_total_kg = sum(kg_v for _, kg_v, _ in res_items_validos)
        res_total_co2 = sum(co2_v for _, _, co2_v in res_items_validos)
        res_rows = [[
            P("<b>Tipo de Residuo</b>", kpi_label_style),
            P("<b>Cantidad Recuperada (kg)</b>", kpi_label_style),
            P("<b>% Participación</b>", kpi_label_style),
            P("<b>CO2e Sin Emitir (tCO2e)</b>", kpi_label_style),
        ]]
        for r_name, kg_v, co2_v in res_items_validos:
            pct_v = (kg_v / res_total_kg * 100.0) if res_total_kg > 0 else 0.0
            res_rows.append([
                P(f"<b>{r_name}</b>", subtitle_style),
                P(f"{_fmt_num(kg_v, 2)} kg", subtitle_style),
                P(f"{_fmt_num(pct_v, 1)}%", subtitle_style),
                P(f"{_fmt_num(co2_v, 3)} tCO2e", subtitle_style),
            ])
        res_rows.append([
            P("<b>TOTAL</b>", subtitle_style),
            P(f"<b>{_fmt_num(res_total_kg, 2)} kg</b>", subtitle_style),
            P("<b>100.0%</b>", subtitle_style),
            P(f"<b>{_fmt_num(res_total_co2, 3)} tCO2e</b>", subtitle_style),
        ])
        res_tbl = Table(
            res_rows,
            colWidths=[
                usable_width * 0.34,
                usable_width * 0.25,
                usable_width * 0.16,
                usable_width * 0.25,
            ],
        )
        res_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), PT_BLUE_LIGHT),
            ("BACKGROUND", (0, -1), (-1, -1), PT_BG),
            ("GRID", (0, 0), (-1, -1), 0.5, PT_BORDER),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))
        story.append(KeepTogether([
            P("Resumen de Distribución por Tipo de Residuo (kg)", ref_title_style),
            res_tbl,
            Spacer(1, 8),
        ]))

    # 6. SECCIÓN DE METODOLOGÍA Y REFERENCIA CIENTÍFICA
    story.append(Spacer(1, 6))
    story.append(HRFlowable(width="100%", thickness=0.8, color=PT_BORDER, spaceAfter=6))
    ref_box = Table(
        [[
            P("METODOLOGÍA Y REFERENCIA CIENTÍFICA", ref_title_style),
        ], [
            P(REFERENCIA_CIENTIFICA_TEXTO, ref_body_style),
        ]],
        colWidths=[usable_width],
    )
    ref_box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), PT_BG),
        ("BOX", (0, 0), (-1, -1), 0.7, PT_BLUE),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
    ]))
    story.append(KeepTogether([ref_box]))

    doc.build(story)
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes
