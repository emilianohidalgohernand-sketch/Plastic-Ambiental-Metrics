#!/usr/bin/env python3
"""
Suite de Pruebas v2 - Plastic Trade Portal Ambiental
====================================================
Verifica de punta a punta:
  1. Autenticación (Cookie firmada, HTTP Basic Auth, /api/health público)
  2. Parser Entradas (`Datos entradas PT` -> Hoja1 sin recálculo)
  3. Parser Salidas (`PROGRAMA_ENTREGAS` fila 10+, Col L/O estrictas, fórmulas CO2EC/CO2sEC)
  4. Archivo real `PROGRAMA_ENTREGAS PLASTIC TRADE.xlsx`
  5. Aislamiento del Modo Demo Excel y simulación
  6. Filtros globales + 3 gráficas del Dashboard
  7. Base de Datos (listado, búsqueda, eliminación)
  8. Generador de Gráficos con IA (fallback inteligente + OpenAI mock)
  9. Generación de Reporte Ejecutivo PDF + referencia científica RSC Sustainability 2025
"""

import io
import os
import json
import base64
import unittest
from unittest.mock import MagicMock, patch

import openpyxl
from fastapi.testclient import TestClient

from app import app, create_session_token, SESSION_COOKIE_NAME, storage
from ingesta_v2 import (
    extraer_peso_especificacion,
    validar_piezas_salidas,
    parse_entradas_excel,
    parse_salidas_excel,
)
from pdf_report import REFERENCIA_CIENTIFICA_TEXTO


def crear_excel_entradas_prueba() -> bytes:
    """Genera un Excel sintético con la estructura exacta de `Datos entradas PT` (Hoja1)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Hoja1"
    # Encabezados (Cols A..W -> índices 0..22)
    headers = [""] * 23
    headers[0] = "Sitio"
    headers[1] = "Año"
    headers[2] = "Residuo"
    headers[3] = "Mes"
    headers[4] = "Cantidad"
    headers[11] = "co2 sin emitir por EC"
    headers[15] = "Árboles Sin talar por cono"
    headers[18] = "Energía kW/hr No consumidos por cono"
    headers[19] = "L agua no consumidos por cono"
    headers[22] = "L Combustible fósil no consumidos por cono3"
    ws.append(headers)

    # Fila 2: Quaker Nau - Playo
    r1 = [None] * 23
    r1[0], r1[1], r1[2], r1[3], r1[4] = "Quaker Nau", 2026, "Playo", "Enero", 10000.0
    r1[11], r1[15], r1[18], r1[19], r1[22] = 35.123, 0.0, 0.0, 0.0, 0.0
    ws.append(r1)

    # Fila 3: Quaker Nau - Cono (valores exactos precalculados que NO deben recalcularse)
    r2 = [None] * 23
    r2[0], r2[1], r2[2], r2[3], r2[4] = "Quaker Nau", 2026, "Cono", "Febrero", 2500.0
    r2[11], r2[15], r2[18], r2[19], r2[22] = 4.995, 42.5, 10500.0, 70000.0, 800.0
    ws.append(r2)

    # Fila 4: Alpura - Cartón
    r3 = [None] * 23
    r3[0], r3[1], r3[2], r3[3], r3[4] = "Alpura", 2026, "Cartón", "Enero", 5000.0
    r3[11], r3[15], r3[18], r3[19], r3[22] = 4.26, 85.0, 21000.0, 140000.0, 1600.0
    ws.append(r3)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def crear_excel_salidas_prueba() -> bytes:
    """Genera un Excel sintético `PROGRAMA_ENTREGAS` (headers fila 9, datos fila 10+) con casos válidos y descartes."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PROGRAMA_ENTREGAS"

    for _ in range(8):
        ws.append([])
    # Fila 9: encabezados
    hdr = [""] * 16
    hdr[4] = "FECHA ENTREGA"
    hdr[5] = "COD CLIENTE"
    hdr[6] = "CLIENTE"
    hdr[7] = "OC"
    hdr[11] = "ESPECIFICACIÓN"
    hdr[14] = "PZ"
    ws.append(hdr)

    def _row(fecha, f_col, g_col, l_col, o_col, h_col=None):
        r = [None] * 16
        r[4] = fecha
        r[5] = f_col
        r[6] = g_col
        r[7] = h_col
        r[11] = l_col
        r[14] = o_col
        return r

    # Fila 10 (VÁLIDA): "18 60 1.5" -> peso 1.5, pz 1000 -> total_kg = 1500, OC numérico 509614
    ws.append(_row("2026-01-15", "CPLT1", "Quaker Nau", "18 60 1.5", 1000, h_col=509614))
    # Fila 11 (VÁLIDA): "18 70 1.2 KG" -> peso 1.2, pz 500 -> total_kg = 600, fallback a Col F cuando G=#N/A, OC='NA' -> ''
    ws.append(_row("2026-02-20", "CPLT19", "#N/A", "18 70 1.2 KG", 500, h_col="NA"))
    # Fila 12 (VÁLIDA): "5 80 .4 KG " -> peso 0.4, pz 250 -> total_kg = 100, OC=None -> ''
    ws.append(_row("2026-03-10", "CPLT71", "CONDUMEX", "5 80 .4 KG ", 250, h_col=None))
    # Fila 13 (DESCARTAR): O contiene #REF!
    ws.append(_row("2026-01-16", "CPLT2", "VALEO", "18 60 1.5 KG", "#REF!"))
    # Fila 14 (DESCARTAR): O contiene REF
    ws.append(_row("2026-01-17", "CPLT2", "VALEO", "18 60 1.5 KG", "REF"))
    # Fila 15 (DESCARTAR): O <= 0
    ws.append(_row("2026-01-18", "CPLT2", "VALEO", "18 60 1.5 KG", 0))
    # Fila 16 (DESCARTAR): O vacía
    ws.append(_row("2026-01-19", "CPLT2", "VALEO", "18 60 1.5 KG", None))
    # Fila 17 (DESCARTAR): L solo frase/texto sin número
    ws.append(_row("2026-01-20", "CPLT3", "OFFICE DEPOT", "CARRITO PORTA ROLLO DE FLEJE", 50))
    # Fila 18 (DESCARTAR): L vacía
    ws.append(_row("2026-01-21", "CPLT3", "OFFICE DEPOT", "", 50))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class TestPlasticTradeV2(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.client.cookies.set(SESSION_COOKIE_NAME, create_session_token("admin"))
        storage.clear_demo()

    def test_01_auth_and_public_health(self):
        anon = TestClient(app)
        # /api/health debe ser público
        res_h = anon.get("/api/health")
        self.assertEqual(res_h.status_code, 200)
        self.assertEqual(res_h.json().get("status"), "online")

        # / sin sesión debe servir login.html
        res_root = anon.get("/")
        self.assertEqual(res_root.status_code, 200)
        self.assertIn("Iniciar Sesión", res_root.text)

        # /api/dashboard sin sesión -> 401
        self.assertEqual(anon.get("/api/dashboard").status_code, 401)
        self.assertEqual(anon.get("/api/historico").status_code, 401)

        # Login fallido -> 401
        self.assertEqual(
            anon.post("/login", json={"username": "admin", "password": "bad"}).status_code,
            401,
        )

        # Login exitoso -> cookie HttpOnly
        res_ok = anon.post("/login", json={"username": "admin", "password": "PlasticTrade2026!"})
        self.assertEqual(res_ok.status_code, 200)
        self.assertIn(SESSION_COOKIE_NAME, anon.cookies)
        self.assertEqual(anon.get("/api/dashboard").status_code, 200)

        # HTTP Basic Auth
        basic_client = TestClient(app)
        b64 = base64.b64encode(b"admin:PlasticTrade2026!").decode("ascii")
        self.assertEqual(
            basic_client.get("/api/dashboard", headers={"Authorization": f"Basic {b64}"}).status_code,
            200,
        )

        # Logout invalida cookie
        anon.get("/logout")
        self.assertEqual(anon.get("/api/dashboard").status_code, 401)

    def test_02_parse_entradas_sin_recalcular(self):
        raw = crear_excel_entradas_prueba()
        parsed = parse_entradas_excel(raw, filename="Datos entradas PT.xlsx")
        self.assertEqual(parsed["hoja"], "Hoja1")
        self.assertEqual(parsed["validas"], 3)

        cono = next(r for r in parsed["records"] if r["residuo"] == "Cono")
        self.assertEqual(cono["sitio"], "Quaker Nau")
        self.assertEqual(cono["anio"], 2026)
        self.assertEqual(cono["mes"], "Febrero")
        self.assertEqual(cono["cantidad"], 2500.0)
        # Deben mantenerse exactamente los valores precalculados del Excel
        self.assertAlmostEqual(cono["co2_sin_emitir_ec"], 4.995, places=4)
        self.assertAlmostEqual(cono["arboles_sin_talar_cono"], 42.5, places=4)
        self.assertAlmostEqual(cono["energia_kwh_cono"], 10500.0, places=2)
        self.assertAlmostEqual(cono["agua_litros_cono"], 70000.0, places=2)
        self.assertAlmostEqual(cono["combustible_litros_cono"], 800.0, places=2)

    def test_03_parse_salidas_reglas_estrictas(self):
        # Pruebas unitarias directas de extracción Col L
        self.assertEqual(extraer_peso_especificacion("18 60 1.5"), 1.5)
        self.assertEqual(extraer_peso_especificacion("18 70 1.2 KG"), 1.2)
        self.assertEqual(extraer_peso_especificacion("5 80 .4 KG "), 0.4)
        self.assertEqual(extraer_peso_especificacion("18 40 1.3 KG (SIN REFUERZO)"), 1.3)
        self.assertIsNone(extraer_peso_especificacion(""))
        self.assertIsNone(extraer_peso_especificacion("CARRITO PORTA ROLLO DE FLEJE"))
        self.assertIsNone(extraer_peso_especificacion("SOLO TEXTO"))
        self.assertIsNone(validar_piezas_salidas("#REF!"))
        self.assertIsNone(validar_piezas_salidas("REF"))
        self.assertIsNone(validar_piezas_salidas(0))
        self.assertIsNone(validar_piezas_salidas(-5))

        raw = crear_excel_salidas_prueba()
        parsed = parse_salidas_excel(raw, filename="PROGRAMA_ENTREGAS.xlsx")
        self.assertEqual(parsed["validas"], 3)
        self.assertEqual(parsed["descartadas"], 6)
        self.assertEqual(parsed["descartadas_pz"], 4)
        self.assertEqual(parsed["descartadas_especificacion"], 2)

        # Verificar cálculos exactos de fila 10 (1.5 * 1000 = 1500 kg) y OC normalizada
        r0 = parsed["records"][0]
        self.assertEqual(r0["sitio_cliente"], "Quaker Nau")
        self.assertEqual(r0["orden_compra"], "509614")
        self.assertEqual(r0["especificacion_raw"], "18 60 1.5")
        self.assertEqual(r0["mes"], "Enero")
        self.assertAlmostEqual(r0["total_kg"], 1500.0, places=4)
        self.assertAlmostEqual(r0["ton_co2_ec"], (1500.0 * 0.8) / 1000.0, places=6)
        self.assertAlmostEqual(r0["ton_co2_sec"], (1500.0 * 1.997) / 1000.0, places=6)
        self.assertAlmostEqual(
            r0["ton_co2_sin_emitir"],
            ((1500.0 * 1.997) / 1000.0) - ((1500.0 * 0.8) / 1000.0),
            places=6,
        )

        # Fallback Col F cuando Col G es #N/A y OC 'NA' -> ""
        self.assertEqual(parsed["records"][1]["sitio_cliente"], "CPLT19")
        self.assertEqual(parsed["records"][1]["orden_compra"], "")
        self.assertEqual(parsed["records"][2]["orden_compra"], "")

    def test_04_parse_archivo_real_programa_entregas(self):
        real_path = os.path.join("Documentos de prueba", "Facturación", "PROGRAMA_ENTREGAS PLASTIC TRADE.xlsx")
        if os.path.exists(real_path):
            parsed = parse_salidas_excel(real_path, filename="PROGRAMA_ENTREGAS PLASTIC TRADE.xlsx")
            self.assertEqual(parsed["hoja"], "PROGRAMA_ENTREGAS")
            self.assertGreater(parsed["validas"], 1500)
            self.assertGreater(parsed["descartadas"], 100)
            for rec in parsed["records"][:20]:
                self.assertGreater(rec["total_kg"], 0)
                self.assertGreater(rec["ton_co2_sin_emitir"], 0)

    def test_05_demo_mode_uploads_filters_and_db_crud(self):
        # Subir Entradas y Salidas en Modo Demo
        res_e = self.client.post(
            "/api/upload/entradas",
            files={"file": ("Datos entradas PT.xlsx", crear_excel_entradas_prueba(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"demo": "true"},
        )
        self.assertEqual(res_e.status_code, 200)
        self.assertEqual(res_e.json()["validas"], 3)
        self.assertEqual(res_e.json()["storage"], "demo")

        res_s = self.client.post(
            "/api/upload/salidas",
            files={"file": ("PROGRAMA_ENTREGAS.xlsx", crear_excel_salidas_prueba(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"demo": "true"},
        )
        self.assertEqual(res_s.status_code, 200)
        self.assertEqual(res_s.json()["validas"], 3)

        # Dashboard completo en Demo
        dash = self.client.get("/api/dashboard?demo=true").json()
        self.assertAlmostEqual(dash["entradas"]["cantidad_total"], 17500.0, places=2)
        self.assertAlmostEqual(dash["salidas"]["total_kg"], 2200.0, places=2)
        self.assertTrue(len(dash["graficas"]["desempeno_sitios"]["labels"]) >= 2)
        self.assertEqual(len(dash["graficas"]["comparativa_salidas_mensual"]["labels"]), 12)
        self.assertEqual(len(dash["graficas"]["distribucion_residuos"]["labels"]), 3)

        # Filtros simultáneos (Sitio=Quaker Nau, Residuo=Cono)
        dash_f = self.client.get("/api/dashboard?demo=true&sitio=Quaker%20Nau&residuo=Cono").json()
        self.assertEqual(dash_f["entradas"]["registros"], 1)
        self.assertAlmostEqual(dash_f["entradas"]["arboles"], 42.5, places=2)
        self.assertEqual(dash_f["salidas"]["registros"], 1)

        # Base de Datos: listar, buscar y eliminar
        db_ent = self.client.get("/api/registros/entradas?demo=true&q=Quaker").json()
        self.assertEqual(db_ent["total"], 2)
        del_id = db_ent["registros"][0]["id"]
        res_del = self.client.delete(f"/api/registros/entradas/{del_id}?demo=true")
        self.assertEqual(res_del.status_code, 200)
        db_after = self.client.get("/api/registros/entradas?demo=true&q=Quaker").json()
        self.assertEqual(db_after["total"], 1)

    def test_06_ai_chart_fallback_and_openai_mock(self):
        # Cargar simulación demo
        self.assertEqual(self.client.post("/api/demo/simular").status_code, 200)

        # Fallback local sin OpenAI
        with patch("app.openai_client", None):
            res = self.client.post(
                "/api/ai/chart",
                json={"prompt": "Compara el CO2 evitado de Playo vs Cono en Quaker Nau", "demo": True},
            )
            self.assertEqual(res.status_code, 200)
            chart = res.json()["chart"]
            self.assertEqual(chart["engine"], "analitico_local")
            self.assertIn("Quaker Nau", chart["title"])
            self.assertIn("Playo", chart["labels"])
            self.assertIn("Cono", chart["labels"])

        # OpenAI mockeado
        fake_chart = {
            "type": "bar",
            "title": "Playo vs Cono en Quaker Nau",
            "subtitle": "Comparativa IA",
            "y_label": "tCO2e",
            "labels": ["Playo", "Cono"],
            "datasets": [{"label": "CO2e Evitado", "data": [216.65, 11.14], "backgroundColor": ["#0088D6", "#78BE20"]}],
            "insight": "Playo aporta la mayor mitigación de CO2e en Quaker Nau.",
        }
        mock_ai = MagicMock()
        mock_ai.chat.completions.create.return_value = MagicMock(
            choices=[MagicMock(message=MagicMock(content=json.dumps(fake_chart)))]
        )
        with patch("app.openai_client", mock_ai):
            res_ai = self.client.post(
                "/api/ai/chart",
                json={"prompt": "Compara Playo vs Cono en Quaker Nau", "demo": True},
            )
            self.assertEqual(res_ai.status_code, 200)
            self.assertEqual(res_ai.json()["chart"]["engine"], "openai_gpt4o_mini")

    def test_07_pdf_report_with_scientific_reference(self):
        self.assertEqual(self.client.post("/api/demo/simular").status_code, 200)
        # 1x1 PNG blanco en base64 para probar incrustación de gráfica
        png_1x1 = (
            "data:image/png;base64,"
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"
        )
        res = self.client.post(
            "/api/reporte/pdf",
            json={
                "sitio": "Quaker Nau",
                "mes": "Enero",
                "residuo": "Playo",
                "demo": True,
                "charts": {"chart_sitios": png_1x1},
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("content-type"), "application/pdf")
        self.assertTrue(res.content.startswith(b"%PDF-"))
        self.assertGreater(len(res.content), 2000)
        # Verificar texto de referencia científica presente en módulo PDF y ausencia global de '\u2082'
        from pdf_report import clean_pdf_text
        self.assertEqual(clean_pdf_text("tCO\u2082e / unidades " + "EC"), "tCO2e")
        self.assertEqual(clean_pdf_text("CO\u2082e Sin Emitir"), "CO2e Sin Emitir")
        self.assertIn("RSC Sustainability, 2025, 3, 3166", REFERENCIA_CIENTIFICA_TEXTO)
        self.assertIn("10.1039/d5su00284b", REFERENCIA_CIENTIFICA_TEXTO)
        for fname in ("pdf_report.py", "Home.html", "app.py", "login.html"):
            with open(fname, "r", encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("\u2082", src, f"Se encontró U+2082 en {fname}")
            self.assertNotIn("unidades " + "EC", src, f"Se encontró texto extra de unidad en {fname}")

    def test_08_top3_sitios_y_grafica_linea_entradas_y_pdf(self):
        """Valida Top 3 Sitios ahorro CO2, tendencia mensual cronológica Ene-Dic en Bloque A e inclusión en PDF."""
        self.assertEqual(self.client.post("/api/demo/simular").status_code, 200)
        dash = self.client.get("/api/dashboard?demo=true").json()

        # 1. Validar Top 3 Sitios con mayor ahorro de CO2
        top3 = dash["entradas"]["top3_sitios_co2"]
        self.assertEqual(len(top3), 3)
        self.assertEqual([t["posicion"] for t in top3], [1, 2, 3])
        self.assertEqual(top3[0]["porcentaje_vs_top1"], 100.0)
        self.assertGreaterEqual(top3[0]["co2_ec"], top3[1]["co2_ec"])
        self.assertGreaterEqual(top3[1]["co2_ec"], top3[2]["co2_ec"])
        self.assertEqual(top3[0]["sitio"], "Quaker Nau")

        # 2. Validar orden cronológico estricto Ene..Dic en gráfica de línea de Entradas
        linea = dash["graficas"]["tendencia_mensual_entradas"]
        self.assertEqual(
            linea["labels_cortos"],
            ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"],
        )
        self.assertEqual(len(linea["co2_ec"]), 12)
        self.assertGreater(linea["co2_ec"][0], 0)  # Enero tiene datos en Demo

        # 3. Validar reactividad a filtros (Sitio=Alpura La Venta)
        dash_alp = self.client.get("/api/dashboard?demo=true&sitio=Alpura%20La%20Venta").json()
        self.assertEqual(len(dash_alp["entradas"]["top3_sitios_co2"]), 1)
        self.assertEqual(dash_alp["entradas"]["top3_sitios_co2"][0]["sitio"], "Alpura La Venta")

        # 4. Validar elementos en Home.html
        with open("Home.html", "r", encoding="utf-8") as f:
            html = f.read()
        self.assertIn("top3-sitios-co2-container", html)
        self.assertIn("chartEntradasLinea", html)
        self.assertIn("chart_entradas_linea", html)

        # 5. Validar generación de PDF con Top 3 y chart_entradas_linea embebido
        png_1x1 = (
            "data:image/png;base64,"
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"
        )
        res_pdf = self.client.post(
            "/api/reporte/pdf",
            json={
                "demo": True,
                "charts": {
                    "chart_entradas_linea": png_1x1,
                    "chart_sitios": png_1x1,
                },
            },
        )
        self.assertEqual(res_pdf.status_code, 200)
        self.assertEqual(res_pdf.headers.get("content-type"), "application/pdf")
        self.assertTrue(res_pdf.content.startswith(b"%PDF-"))
        self.assertGreater(len(res_pdf.content), 2500)

    def test_09_deduplicacion_entradas_y_salidas(self):
        """Valida deduplicación contra BD existente y duplicados internos en Entradas y Salidas."""
        # 1. Entradas: Excel con 1 duplicado interno (3 filas -> 2 únicas, 1 duplicado interno)
        wb_ent = openpyxl.Workbook()
        ws = wb_ent.active
        ws.title = "Hoja1"
        headers = [""] * 23
        headers[0], headers[1], headers[2], headers[3], headers[4] = "Sitio", "Año", "Residuo", "Mes", "Cantidad"
        headers[11] = "co2 sin emitir por EC"
        ws.append(headers)
        r1 = [None] * 23
        r1[0], r1[1], r1[2], r1[3], r1[4], r1[11] = "Quaker Nau", 2026, "Playo", "Enero", 1000.0, 3.5
        r1_dup = [None] * 23
        r1_dup[0], r1_dup[1], r1_dup[2], r1_dup[3], r1_dup[4], r1_dup[11] = " quaker nau ", 2026, "PLAYO", "enero", 1000.0, 3.5
        r2 = [None] * 23
        r2[0], r2[1], r2[2], r2[3], r2[4], r2[11] = "Alpura", 2026, "Cono", "Febrero", 500.0, 0.599
        ws.append(r1)
        ws.append(r1_dup)
        ws.append(r2)
        buf_ent = io.BytesIO()
        wb_ent.save(buf_ent)
        raw_ent = buf_ent.getvalue()

        # Primera carga de Entradas
        res1 = self.client.post(
            "/api/upload/entradas",
            files={"file": ("entradas.xlsx", raw_ent, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"demo": "true"},
        ).json()
        self.assertEqual(res1["insertados"], 2)
        self.assertEqual(res1["duplicados_omitidos"], 1)

        # Re-subir exactamente el mismo archivo -> 0 nuevos, 3 duplicados omitidos
        res2 = self.client.post(
            "/api/upload/entradas",
            files={"file": ("entradas.xlsx", raw_ent, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"demo": "true"},
        ).json()
        self.assertEqual(res2["insertados"], 0)
        self.assertEqual(res2["duplicados_omitidos"], 3)

        # 2. Salidas: Primera carga del Excel de prueba (3 válidas, 6 descartadas por regla)
        raw_sal = crear_excel_salidas_prueba()
        sal1 = self.client.post(
            "/api/upload/salidas",
            files={"file": ("salidas.xlsx", raw_sal, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"demo": "true"},
        ).json()
        self.assertEqual(sal1["insertados"], 3)
        self.assertEqual(sal1["duplicados_omitidos"], 0)
        self.assertEqual(sal1["descartados_regla"], 6)

        # Re-subir el mismo archivo de Salidas -> 0 nuevos, 3 duplicados omitidos, 6 descartados por regla
        sal2 = self.client.post(
            "/api/upload/salidas",
            files={"file": ("salidas.xlsx", raw_sal, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"demo": "true"},
        ).json()
        self.assertEqual(sal2["insertados"], 0)
        self.assertEqual(sal2["duplicados_omitidos"], 3)
        self.assertEqual(sal2["descartados_regla"], 6)
        self.assertIn("0 registros nuevos guardados", sal2["mensaje"])
        self.assertIn("3 duplicados omitidos", sal2["mensaje"])

    def test_10_modo_presentacion_dinamico(self):
        """Valida existencia de Modo Presentación en sidebar, carrusel 3 diapositivas y controles flotantes."""
        with open("Home.html", "r", encoding="utf-8") as f:
            html = f.read()

        # 1. Botón en menú lateral izquierdo
        self.assertIn('id="nav-presentation"', html)
        self.assertIn("Modo Presentación", html)
        self.assertIn("openPresentationMode()", html)

        # 2. Overlay pantalla completa + Fullscreen API + ESC + Salir de Presentación
        self.assertIn('id="presentation-overlay"', html)
        self.assertIn("Salir de Presentación", html)
        self.assertIn("togglePresentationFullscreen()", html)
        self.assertIn("requestFullscreen", html)
        self.assertIn("e.key === 'Escape'", html)

        # 3. 3 Diapositivas ejecutivas
        self.assertIn('id="pres-slide-0"', html)
        self.assertIn('id="pres-slide-1"', html)
        self.assertIn('id="pres-slide-2"', html)
        self.assertIn('id="pres-top3-container"', html)
        self.assertIn('id="presChartEntradasLinea"', html)
        self.assertIn('id="pres-sal-ec"', html)
        self.assertIn('id="pres-sal-sec"', html)
        self.assertIn('id="pres-sal-ahorro"', html)
        self.assertIn('id="presChartSitios"', html)
        self.assertIn('id="presChartSalidasComp"', html)
        self.assertIn('id="presChartResiduos"', html)

        # 4. Controles de proyección flotantes (Anterior, Siguiente, Pausar, 10s/15s/30s, barra progreso, filtro)
        self.assertIn('id="pres-controls-bar"', html)
        self.assertIn('id="pres-progress-bar"', html)
        self.assertIn('id="pres-int-10"', html)
        self.assertIn('id="pres-int-15"', html)
        self.assertIn('id="pres-int-30"', html)
        self.assertIn("let presIntervalSec = 15;", html)
        self.assertIn('id="pres-filter-indicator"', html)

    def test_11_login_redireccion_y_animacion_entrada(self):
        """Valida login AJAX + form POST, flag one-shot just_logged_in y cortina corporativa Plastic Trade."""
        # 1. Login AJAX (fetch) -> 200 JSON {ok: True, redirect: "/"} + entrada inmediata a Home.html
        ajax_client = TestClient(app)
        res_ajax = ajax_client.post(
            "/login",
            json={"username": "admin", "password": "PlasticTrade2026!"},
            headers={"Accept": "application/json"},
        )
        self.assertEqual(res_ajax.status_code, 200)
        body = res_ajax.json()
        self.assertTrue(body.get("ok"))
        self.assertEqual(body.get("redirect"), "/")
        set_cookie_hdr = res_ajax.headers.get("set-cookie", "").lower()
        self.assertIn("httponly", set_cookie_hdr)
        self.assertIn("samesite=lax", set_cookie_hdr)
        self.assertIn("path=/", set_cookie_hdr)

        # Primera carga de / tras login debe mostrar Home.html con __PT_JUST_LOGGED_IN__ = true y no-store
        res_home_1 = ajax_client.get("/")
        self.assertEqual(res_home_1.status_code, 200)
        self.assertIn("no-store", res_home_1.headers.get("cache-control", "").lower())
        self.assertIn("Dashboard Ambiental", res_home_1.text)
        self.assertIn("window.__PT_JUST_LOGGED_IN__ = true;", res_home_1.text)

        # Segunda carga de / (recarga normal) consume el flag -> false (no repite animación)
        res_home_2 = ajax_client.get("/")
        self.assertEqual(res_home_2.status_code, 200)
        self.assertIn("window.__PT_JUST_LOGGED_IN__ = false;", res_home_2.text)

        # 2. Login por formulario HTML tradicional -> 303 Redirect a / + just_logged_in consumido una vez
        form_client = TestClient(app)
        res_form = form_client.post(
            "/login",
            data={"username": "admin", "password": "PlasticTrade2026!"},
            headers={"Accept": "text/html"},
            follow_redirects=False,
        )
        self.assertEqual(res_form.status_code, 303)
        self.assertEqual(res_form.headers.get("location"), "/")

        res_after_form = form_client.get("/")
        self.assertEqual(res_after_form.status_code, 200)
        self.assertIn("Dashboard Ambiental", res_after_form.text)
        self.assertIn("window.__PT_JUST_LOGGED_IN__ = true;", res_after_form.text)

        # 3. Verificar elementos en login.html y Home.html
        with open("login.html", "r", encoding="utf-8") as f:
            login_html = f.read()
        self.assertIn("credentials: 'same-origin'", login_html)
        self.assertIn("window.location.replace(", login_html)

        with open("Home.html", "r", encoding="utf-8") as f:
            home_html = f.read()
        self.assertIn('id="pt-entrance-overlay"', home_html)
        self.assertIn("#0B1914", home_html)
        self.assertIn("#10B981", home_html)
        self.assertIn("translateY(-100%)", home_html)
        self.assertIn("1.3s", home_html)
        self.assertIn("0.65s", home_html)
        self.assertIn("cubic-bezier(0.16, 1, 0.3, 1)", home_html)

    def test_12_conversion_tco2e_residuos_kg_multisitio_y_condicionales(self):
        """Valida conversión kg->tCO2e en Entradas, residuos en kg, multiselección de sitios y gráficas condicionales."""
        # 1. Subir solo Entradas con co2_sin_emitir_ec en kg (35000 kg -> 35.0 tCO2e, 5000 kg -> 5.0 tCO2e)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Hoja1"
        headers = [""] * 23
        headers[0], headers[1], headers[2], headers[3], headers[4], headers[11] = (
            "Sitio", "Año", "Residuo", "Mes", "Cantidad", "co2 sin emitir por EC"
        )
        ws.append(headers)
        r1 = [None] * 23
        r1[0], r1[1], r1[2], r1[3], r1[4], r1[11] = "Quaker Nau", 2026, "Playo", "Enero", 10000.0, 35000.0
        r2 = [None] * 23
        r2[0], r2[1], r2[2], r2[3], r2[4], r2[11] = "Alpura", 2026, "Cono", "Febrero", 4000.0, 5000.0
        ws.append(r1)
        ws.append(r2)
        buf = io.BytesIO()
        wb.save(buf)

        res_up = self.client.post(
            "/api/upload/entradas",
            files={"file": ("entradas_kg.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"demo": "true"},
        )
        self.assertEqual(res_up.status_code, 200)

        # Con solo Entradas (sin Salidas): co2_ec en toneladas (40.0 tCO2e) y Comparativa Salidas OCULTA
        dash_only_ent = self.client.get("/api/dashboard?demo=true").json()
        self.assertAlmostEqual(dash_only_ent["entradas"]["co2_ec"], 40.0, places=4)
        self.assertAlmostEqual(dash_only_ent["entradas"]["top3_sitios_co2"][0]["co2_ec"], 35.0, places=4)
        self.assertAlmostEqual(dash_only_ent["graficas"]["tendencia_mensual_entradas"]["co2_ec"][0], 35.0, places=4)
        self.assertEqual(dash_only_ent["graficas"]["distribucion_residuos"]["unidad"], "kg")
        self.assertEqual(dash_only_ent["graficas"]["distribucion_residuos"]["total_kg"], 14000.0)
        self.assertFalse(dash_only_ent["visibilidad_graficas"]["mostrar_comparativa_salidas"])
        self.assertTrue(dash_only_ent["visibilidad_graficas"]["mostrar_desempeno_sitios"])

        # 2. Al cargar también Salidas -> Comparativa Salidas (tCO2sEC vs tCO2EC) VISIBLE con orden Ene..Dic
        self.assertEqual(self.client.post("/api/demo/simular").status_code, 200)
        dash_both = self.client.get("/api/dashboard?demo=true").json()
        self.assertTrue(dash_both["visibilidad_graficas"]["mostrar_comparativa_salidas"])
        self.assertTrue(dash_both["visibilidad_graficas"]["mostrar_desempeno_sitios"])
        comp_sal = dash_both["graficas"]["comparativa_salidas_mensual"]
        self.assertEqual(
            comp_sal["labels_cortos"],
            ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"],
        )
        self.assertGreater(comp_sal["ton_co2_sec"][0], comp_sal["ton_co2_ec"][0])
        self.assertAlmostEqual(
            comp_sal["ton_co2_sin_emitir"][0],
            round(comp_sal["ton_co2_sec"][0] - comp_sal["ton_co2_ec"][0], 3),
            places=2,
        )
        # Verificar que Quaker Nau demo (64750 + 5031.6 + 10564.8 + 74550 + 6109.8 + 77350 kg = 238356.2 kg -> 238.3562 tCO2e)
        self.assertAlmostEqual(dash_both["entradas"]["top3_sitios_co2"][0]["co2_ec"], 238.3562, places=3)

        # 3. Filtro de 1 solo sitio -> Desempeño por Sitio OCULTO
        dash_one_site = self.client.get("/api/dashboard?demo=true&sitios=Quaker%20Nau").json()
        self.assertFalse(dash_one_site["visibilidad_graficas"]["mostrar_desempeno_sitios"])

        # 4. Multiselección de 2 sitios -> ambos sitios presentes y Desempeño por Sitio VISIBLE
        dash_two_sites = self.client.get("/api/dashboard?demo=true&sitios=Quaker%20Nau&sitios=Alpura%20La%20Venta").json()
        self.assertTrue(dash_two_sites["visibilidad_graficas"]["mostrar_desempeno_sitios"])
        self.assertEqual(set(dash_two_sites["graficas"]["desempeno_sitios"]["labels"]), {"Quaker Nau", "Alpura La Venta"})

        # 5. Validar PDF con multiselección y ocultamiento condicional
        png_1x1 = (
            "data:image/png;base64,"
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"
        )
        res_pdf_1 = self.client.post(
            "/api/reporte/pdf",
            json={"sitios": ["Quaker Nau"], "demo": True, "charts": {"chart_sitios": png_1x1, "chart_residuos": png_1x1}},
        )
        self.assertEqual(res_pdf_1.status_code, 200)
        self.assertTrue(res_pdf_1.content.startswith(b"%PDF-"))

        res_pdf_2 = self.client.post(
            "/api/reporte/pdf",
            json={"sitios": ["Quaker Nau", "Alpura La Venta"], "demo": True, "charts": {"chart_sitios": png_1x1, "chart_comparativa_salidas": png_1x1, "chart_residuos": png_1x1}},
        )
        self.assertEqual(res_pdf_2.status_code, 200)
        self.assertGreater(len(res_pdf_2.content), len(res_pdf_1.content))

        # 6. Verificar controles multiselect, nueva gráfica 2 y ausencia de antigua gráfica cruzada en Home.html
        with open("Home.html", "r", encoding="utf-8") as f:
            html = f.read()
        self.assertIn('id="sitio-multiselect"', html)
        self.assertIn('id="card-chart-sitios"', html)
        self.assertIn('id="card-chart-salidas-comp"', html)
        self.assertIn('id="chartSalidasComparativa"', html)
        self.assertIn('id="card-chart-residuos"', html)
        self.assertNotIn("chartMensual", html)
        self.assertNotIn("presChartMensual", html)
        self.assertNotIn("Evolución Mensual (Entradas vs. Salidas)", html)

    def test_13_pdf_omite_bloques_y_graficas_vacias(self):
        """Verifica que el PDF (y la API) omitan completamente bloques, podios y gráficas sin datos (0 o vacíos)."""
        import base64
        import re
        import zlib

        def extract_pdf_text(pdf_bytes: bytes) -> str:
            chunks = []
            for m in re.finditer(rb"stream[\r\n]+(.*?)endstream", pdf_bytes, re.DOTALL):
                raw = m.group(1).strip()
                dec_bytes = raw
                if dec_bytes.endswith(b"~>"):
                    try:
                        dec_bytes = base64.a85decode(dec_bytes, adobe=True)
                    except Exception:
                        pass
                try:
                    dec_bytes = zlib.decompress(dec_bytes)
                except Exception:
                    pass
                chunks.append(dec_bytes.decode("latin-1", errors="ignore"))
            return "\n".join(chunks)

        png_1x1 = (
            "data:image/png;base64,"
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"
        )
        all_charts = {
            "chart_entradas_linea": png_1x1,
            "chart_sitios": png_1x1,
            "chart_comparativa_salidas": png_1x1,
            "chart_residuos": png_1x1,
        }

        # CASO 1: Solo Entradas (1 único sitio, 0 Salidas)
        wb_ent = openpyxl.Workbook()
        ws_e = wb_ent.active
        ws_e.title = "Hoja1"
        h_e = [""] * 23
        h_e[0], h_e[1], h_e[2], h_e[3], h_e[4], h_e[11] = (
            "Sitio", "Año", "Residuo", "Mes", "Cantidad", "co2 sin emitir por EC"
        )
        ws_e.append(h_e)
        r_e = [None] * 23
        r_e[0], r_e[1], r_e[2], r_e[3], r_e[4], r_e[11] = "Quaker Nau", 2026, "Playo", "Enero", 2500.0, 8750.0
        ws_e.append(r_e)
        buf_e = io.BytesIO()
        wb_ent.save(buf_e)

        self.assertEqual(
            self.client.post(
                "/api/upload/entradas",
                files={"file": ("solo_ent.xlsx", buf_e.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                data={"demo": "true"},
            ).status_code,
            200,
        )
        dash1 = self.client.get("/api/dashboard?demo=true").json()
        vis1 = dash1["visibilidad_graficas"]
        self.assertTrue(vis1["tiene_entradas"])
        self.assertFalse(vis1["tiene_salidas"])
        self.assertEqual(vis1["sitios_activos_count"], 1)
        self.assertFalse(vis1["mostrar_desempeno_sitios"])
        self.assertTrue(vis1["tiene_residuos"])

        pdf1 = self.client.post("/api/reporte/pdf", json={"demo": True, "charts": all_charts})
        self.assertEqual(pdf1.status_code, 200)
        txt1 = extract_pdf_text(pdf1.content)
        self.assertIn("REPORTE DE SOSTENIBILIDAD", txt1)
        self.assertIn("BLOQUE A. INDICADORES DE SOSTENIBILIDAD", txt1)
        self.assertIn("Tendencia Mensual de CO2e Sin Emitir", txt1)
        self.assertIn("Tipo de Residuo", txt1)
        self.assertIn("RSC Sustainability, 2025, 3, 3166", txt1)
        # Bloque B, Comparativa Salidas y Desempeño por Sitio (solo 1 sitio) deben quedar omitidos
        self.assertNotIn("BLOQUE B", txt1)
        self.assertNotIn("Comparativa de Emisiones en Salidas", txt1)
        self.assertNotIn("Ambiental por Sitio / Cliente", txt1)

        # CASO 2: Solo Salidas (2 clientes, 0 Entradas, 0 Residuos)
        storage.clear_demo()
        wb_sal = openpyxl.Workbook()
        ws_s = wb_sal.active
        ws_s.title = "PROGRAMA_ENTREGAS"
        for _ in range(8):
            ws_s.append([None] * 16)
        hdr_s = [None] * 16
        hdr_s[4], hdr_s[6], hdr_s[7], hdr_s[11], hdr_s[14] = "FECHA", "CLIENTE", "OC", "ESPECIFICACIÓN", "PZ"
        ws_s.append(hdr_s)
        s1 = [None] * 16
        s1[4], s1[6], s1[7], s1[11], s1[14] = "2026-01-15", "Cliente Uno", "OC-1", "18 60 1.5", 100
        s2 = [None] * 16
        s2[4], s2[6], s2[7], s2[11], s2[14] = "2026-02-20", "Cliente Dos", "OC-2", "18 70 1.2 KG", 200
        ws_s.append(s1)
        ws_s.append(s2)
        buf_s = io.BytesIO()
        wb_sal.save(buf_s)

        self.assertEqual(
            self.client.post(
                "/api/upload/salidas",
                files={"file": ("solo_sal.xlsx", buf_s.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                data={"demo": "true"},
            ).status_code,
            200,
        )
        dash2 = self.client.get("/api/dashboard?demo=true").json()
        vis2 = dash2["visibilidad_graficas"]
        self.assertFalse(vis2["tiene_entradas"])
        self.assertTrue(vis2["tiene_salidas"])
        self.assertEqual(vis2["sitios_activos_count"], 2)
        self.assertTrue(vis2["mostrar_desempeno_sitios"])
        self.assertFalse(vis2["tiene_residuos"])

        pdf2 = self.client.post("/api/reporte/pdf", json={"demo": True, "charts": all_charts})
        self.assertEqual(pdf2.status_code, 200)
        txt2 = extract_pdf_text(pdf2.content)
        self.assertIn("REPORTE DE SOSTENIBILIDAD", txt2)
        self.assertIn("BLOQUE B", txt2)
        self.assertIn("Comparativa de Emisiones en Salidas", txt2)
        self.assertIn("Ambiental por Sitio / Cliente", txt2)
        self.assertIn("RSC Sustainability, 2025, 3, 3166", txt2)
        # Bloque A, Podio Top 3, Tendencia Mensual Entradas y Residuos deben quedar omitidos
        self.assertNotIn("BLOQUE A", txt2)
        self.assertNotIn("Top 3 Sitios", txt2)
        self.assertNotIn("Tendencia Mensual de CO2e Sin Emitir", txt2)
        self.assertNotIn("Tipo de Residuo", txt2)

        # CASO 3: Valores en cero (0.00) tratados como sin datos
        storage.clear_demo()
        wb_zero = openpyxl.Workbook()
        ws_z = wb_zero.active
        ws_z.title = "Hoja1"
        ws_z.append(h_e)
        r_z = [None] * 23
        r_z[0], r_z[1], r_z[2], r_z[3], r_z[4], r_z[11] = "Sitio Cero", 2026, "Playo", "Enero", 0.0, 0.0
        ws_z.append(r_z)
        buf_z = io.BytesIO()
        wb_zero.save(buf_z)
        self.client.post(
            "/api/upload/entradas",
            files={"file": ("ceros.xlsx", buf_z.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"demo": "true"},
        )
        dash3 = self.client.get("/api/dashboard?demo=true").json()
        vis3 = dash3["visibilidad_graficas"]
        self.assertFalse(vis3["tiene_entradas"])
        self.assertFalse(vis3["tiene_salidas"])
        self.assertFalse(vis3["tiene_residuos"])
        self.assertFalse(vis3["mostrar_desempeno_sitios"])

        pdf3 = self.client.post("/api/reporte/pdf", json={"demo": True, "charts": all_charts})
        self.assertEqual(pdf3.status_code, 200)
        txt3 = extract_pdf_text(pdf3.content)
        self.assertIn("REPORTE DE SOSTENIBILIDAD", txt3)
        self.assertIn("RSC Sustainability, 2025, 3, 3166", txt3)
        self.assertNotIn("BLOQUE A", txt3)
        self.assertNotIn("BLOQUE B", txt3)
        self.assertNotIn("Top 3 Sitios", txt3)
        self.assertNotIn("Tipo de Residuo", txt3)

        # Verificar IDs condicionales en Home.html
        with open("Home.html", "r", encoding="utf-8") as f:
            html = f.read()
        self.assertIn('id="bloque-a-entradas"', html)
        self.assertIn('id="bloque-b-salidas"', html)

    def test_14_correccion_masiva_preview_y_aplicar(self):
        """Valida Corrección Masiva (preview sin mutar, tolerancia 0.001, respaldo CO2, aplicar UPDATE) en Entradas y Salidas."""
        # 0. Verificar protección de autenticación en ambos endpoints
        anon = TestClient(app)
        self.assertEqual(anon.post("/api/correccion-masiva/aplicar", json={"tipo": "entradas", "registros": []}).status_code, 401)

        # Cargar simulación demo en memoria
        self.assertEqual(self.client.post("/api/demo/simular").status_code, 200)
        ent_before = storage.get_records("entradas_ambientales", demo=True)
        quaker_ene_before = next(
            r for r in ent_before if r["sitio"] == "Quaker Nau" and r["mes"] == "Enero" and r["residuo"] == "Playo"
        )
        self.assertEqual(quaker_ene_before["cantidad"], 18500.0)

        # 1. ENTRADAS: Excel corregido con:
        #    - Quaker Nau (con espacios/minúsculas) -> cantidad 18500 -> 20000 y Col L vacía (respaldo auto = 20000 * 3.5 = 70000)
        #    - Alpura La Venta -> ruido flotante 16200.0004 (diff <= 0.001 -> sin_cambios)
        #    - Sitio Inexistente -> no_encontrados
        wb_e = openpyxl.Workbook()
        ws_e = wb_e.active
        ws_e.title = "Hoja1"
        hdr_e = [""] * 23
        hdr_e[0], hdr_e[1], hdr_e[2], hdr_e[3], hdr_e[4], hdr_e[11] = (
            "Sitio", "Año", "Residuo", "Mes", "Cantidad", "co2 sin emitir por EC"
        )
        ws_e.append(hdr_e)

        row_mod = [None] * 23
        row_mod[0], row_mod[1], row_mod[2], row_mod[3], row_mod[4], row_mod[11] = (
            "  quaker nau  ", 2026, "PLAYO", "enero", 20000.0, None
        )
        row_same = [None] * 23
        row_same[0], row_same[1], row_same[2], row_same[3], row_same[4], row_same[11] = (
            "Alpura La Venta", 2026, "Playo", "Enero", 16200.0004, 56700.0002
        )
        row_miss = [None] * 23
        row_miss[0], row_miss[1], row_miss[2], row_miss[3], row_miss[4], row_miss[11] = (
            "Sitio Fantasma", 2026, "Playo", "Enero", 1000.0, 3500.0
        )
        ws_e.append(row_mod)
        ws_e.append(row_same)
        ws_e.append(row_miss)
        buf_e = io.BytesIO()
        wb_e.save(buf_e)

        res_prev_e = self.client.post(
            "/api/correccion-masiva/preview",
            files={"file": ("corregido_ent.xlsx", buf_e.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"tipo": "entradas", "demo": "true"},
        )
        self.assertEqual(res_prev_e.status_code, 200)
        pe = res_prev_e.json()
        self.assertEqual(pe["resumen"]["analizados"], 3)
        self.assertEqual(pe["resumen"]["con_cambios"], 1)
        self.assertEqual(pe["resumen"]["sin_cambios"], 1)
        self.assertEqual(pe["resumen"]["no_encontrados"], 1)

        cambio_e = pe["cambios"][0]
        self.assertEqual(cambio_e["id"], quaker_ene_before["id"])
        self.assertTrue(cambio_e["co2_calculado_respaldo"])
        self.assertEqual(cambio_e["antes"]["cantidad"], 18500.0)
        self.assertEqual(cambio_e["despues"]["cantidad"], 20000.0)
        self.assertEqual(cambio_e["despues"]["co2_sin_emitir_ec"], 70000.0)
        self.assertAlmostEqual(cambio_e["despues"]["co2_tco2e"], 70.0, places=4)
        self.assertIn("cantidad", cambio_e["campos_modificados"])
        self.assertIn("co2_sin_emitir_ec", cambio_e["campos_modificados"])

        # Preview NO debe modificar la BD
        still_before = next(r for r in storage.get_records("entradas_ambientales", demo=True) if r["id"] == quaker_ene_before["id"])
        self.assertEqual(still_before["cantidad"], 18500.0)

        # Aplicar cambio aprobado en Entradas
        res_app_e = self.client.post(
            "/api/correccion-masiva/aplicar",
            json={"tipo": "entradas", "demo": True, "registros": [{"id": cambio_e["id"], "despues": cambio_e["despues"]}]},
        )
        self.assertEqual(res_app_e.status_code, 200)
        self.assertEqual(res_app_e.json()["actualizados"], 1)

        after_e = next(r for r in storage.get_records("entradas_ambientales", demo=True) if r["id"] == quaker_ene_before["id"])
        self.assertEqual(after_e["cantidad"], 20000.0)
        self.assertEqual(after_e["co2_sin_emitir_ec"], 70000.0)
        self.assertNotIn("co2_tco2e", after_e)  # Whitelist evita guardar campos auxiliares en BD

        # 2. SALIDAS: Excel corregido con cambio en PZ (4500 -> 5000), 1 idéntica y 1 no encontrada
        sal_before = storage.get_records("salidas_ambientales", demo=True)
        q_sal_before = next(r for r in sal_before if r["orden_compra"] == "OC-1001")
        self.assertEqual(q_sal_before["piezas"], 4500.0)

        wb_s = openpyxl.Workbook()
        ws_s = wb_s.active
        ws_s.title = "PROGRAMA_ENTREGAS"
        for _ in range(8):
            ws_s.append([None] * 16)
        hdr_s = [None] * 16
        hdr_s[4], hdr_s[6], hdr_s[7], hdr_s[11], hdr_s[14] = "FECHA", "CLIENTE", "OC", "ESPECIFICACIÓN", "PZ"
        ws_s.append(hdr_s)

        s_mod = [None] * 16
        s_mod[4], s_mod[6], s_mod[7], s_mod[11], s_mod[14] = "2026-01-14", " quaker nau ", "oc-1001", "18 70 1.2 KG", 5000
        s_same = [None] * 16
        s_same[4], s_same[6], s_same[7], s_same[11], s_same[14] = "2026-01-22", "Alpura La Venta", "OC-1002", "18 60 1.5", 3800
        s_miss = [None] * 16
        s_miss[4], s_miss[6], s_miss[7], s_miss[11], s_miss[14] = "2026-09-01", "Cliente Nuevo", "OC-9999", "18 60 1.5", 100
        ws_s.append(s_mod)
        ws_s.append(s_same)
        ws_s.append(s_miss)
        buf_s = io.BytesIO()
        wb_s.save(buf_s)

        res_prev_s = self.client.post(
            "/api/correccion-masiva/preview",
            files={"file": ("corregido_sal.xlsx", buf_s.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"tipo": "salidas", "demo": "true"},
        )
        self.assertEqual(res_prev_s.status_code, 200)
        ps = res_prev_s.json()
        self.assertEqual(ps["resumen"]["analizados"], 3)
        self.assertEqual(ps["resumen"]["con_cambios"], 1)
        self.assertEqual(ps["resumen"]["sin_cambios"], 1)
        self.assertEqual(ps["resumen"]["no_encontrados"], 1)

        cambio_s = ps["cambios"][0]
        self.assertEqual(cambio_s["id"], q_sal_before["id"])
        self.assertEqual(cambio_s["antes"]["piezas"], 4500.0)
        self.assertEqual(cambio_s["despues"]["piezas"], 5000.0)
        self.assertEqual(cambio_s["despues"]["total_kg"], 6000.0)
        self.assertAlmostEqual(cambio_s["despues"]["ton_co2_ec"], 4.8, places=4)

        # Aplicar cambio aprobado en Salidas usando formato plano {id, ...campos} + clave auxiliar ignorada
        flat_payload = {"id": cambio_s["id"], **cambio_s["despues"], "campo_auxiliar_ignorado": "test"}
        res_app_s = self.client.post(
            "/api/correccion-masiva/aplicar",
            json={"tipo": "salidas", "demo": True, "registros": [flat_payload]},
        )
        self.assertEqual(res_app_s.status_code, 200)
        self.assertEqual(res_app_s.json()["actualizados"], 1)
        self.assertIn("actualizado", res_app_s.json()["mensaje"])
        after_s = next(r for r in storage.get_records("salidas_ambientales", demo=True) if r["id"] == q_sal_before["id"])
        self.assertEqual(after_s["piezas"], 5000.0)
        self.assertEqual(after_s["total_kg"], 6000.0)
        self.assertNotIn("campo_auxiliar_ignorado", after_s)

        # Error explícito si el ID no existe (0 actualizados -> HTTP 400 con detail visible)
        res_err = self.client.post(
            "/api/correccion-masiva/aplicar",
            json={"tipo": "entradas", "demo": True, "registros": [{"id": 999999, "cantidad": 123.0}]},
        )
        self.assertEqual(res_err.status_code, 400)
        self.assertIn("detail", res_err.json())

        # 3. Verificar elementos UI de Corrección Masiva en Home.html
        with open("Home.html", "r", encoding="utf-8") as f:
            html = f.read()
        self.assertIn('id="btn-open-correccion-masiva"', html)
        self.assertIn('id="modal-correccion-masiva"', html)
        self.assertIn('id="cm-error-banner"', html)
        self.assertIn('/api/correccion-masiva/preview', html)
        self.assertIn('/api/correccion-masiva/aplicar', html)
        self.assertIn('id="cm-select-all"', html)
        self.assertIn('id="btn-cm-confirmar"', html)
        self.assertIn("removeAttribute('disabled')", html)
        self.assertIn('Guardando...', html)
        self.assertIn('Analizar Cambios (Sin guardar aún)', html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
