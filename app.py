#!/usr/bin/env python3
"""
Servidor Backend v2 - PLASTIC TRADE • Smart Packaging
Portal Ambiental: Entradas, Salidas, Base de Datos, Modo Demo, IA y Reporte PDF
===============================================================================
"""

import os
import io
import re
import hmac
import json
import time
import base64
import hashlib
import tempfile
import datetime
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.middleware.sessions import SessionMiddleware
from pydantic import BaseModel
from supabase import Client, ClientOptions, create_client
import openai

from ingesta_v2 import (
    MESES_ORDEN,
    build_entrada_dedup_key,
    build_salida_dedup_key,
    generar_datos_demo,
    normalizar_mes,
    parse_entradas_excel,
    parse_salidas_excel,
)
from pdf_report import generar_pdf_ejecutivo

load_dotenv()

BASE_DIR = Path(os.path.dirname(os.path.abspath(__file__)))

app = FastAPI(
    title="Plastic Trade • Portal Ambiental v2",
    description="Dashboard Corporativo de Entradas, Salidas, Economía Circular, IA y Reportes PDF",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    allow_origin_regex=r"https?://.*",
    expose_headers=["*"],
)


# ==========================================
# CONEXIÓN SANITIZADA A SUPABASE
# ==========================================
def get_sanitized_supabase_credentials() -> Tuple[str, str]:
    url = (os.getenv("SUPABASE_URL") or "").strip().strip('"').strip("'")
    key = (
        os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or os.getenv("SUPABASE_KEY")
        or os.getenv("SUPABASE_PUBLISHABLE_KEY")
        or ""
    ).strip().strip('"').strip("'")
    return url, key


def get_sanitized_supabase_admin_key() -> str:
    return (
        os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or os.getenv("SUPABASE_KEY")
        or os.getenv("SUPABASE_PUBLISHABLE_KEY")
        or ""
    ).strip().strip('"').strip("'")


supabase_url, supabase_key = get_sanitized_supabase_credentials()
supabase_admin_key = get_sanitized_supabase_admin_key()
supabase_client: Optional[Client] = None
supabase_admin_client: Optional[Client] = None
if supabase_url and supabase_key:
    try:
        supabase_client = create_client(
            supabase_url,
            supabase_key,
            options=ClientOptions(postgrest_client_timeout=10),
        )
        if supabase_admin_key and supabase_admin_key != supabase_key:
            supabase_admin_client = create_client(
                supabase_url,
                supabase_admin_key,
                options=ClientOptions(postgrest_client_timeout=10),
            )
        else:
            supabase_admin_client = supabase_client
        print(f"[SUPABASE] Cliente inicializado con éxito: {supabase_url}")
    except Exception as e:
        print(f"[AVISO] No se pudo inicializar cliente Supabase: {e}")
else:
    print("[AVISO] Variables de entorno de Supabase no detectadas (SUPABASE_URL / SUPABASE_KEY).")

# Cliente OpenAI opcional
openai_client = None
try:
    openai_api_key = (os.getenv("OPENAI_API_KEY") or "").strip().strip('"').strip("'")
    if openai_api_key:
        openai_client = openai.OpenAI(api_key=openai_api_key, timeout=15.0)
        print("[OPENAI] Cliente OpenAI inicializado con éxito.")
    else:
        print("[AVISO] OPENAI_API_KEY no configurada; el generador IA usará el motor analítico local.")
except Exception as e:
    print(f"[AVISO] Error al inicializar OpenAI: {e}")


# ==========================================
# AUTENTICACIÓN Y SEGURIDAD (PLASTIC TRADE)
# ==========================================
APP_USER = (os.getenv("APP_USER") or "admin").strip()
APP_PASSWORD = os.getenv("APP_PASSWORD") or "PlasticTrade2026!"
SECRET_KEY = os.getenv("SECRET_KEY") or "plastic-trade-secret-key-2026-ambiental-secure"
SESSION_COOKIE_NAME = "session_token"


def create_session_token(username: str, max_age_days: int = 7) -> str:
    """Genera un token de sesión firmado criptográficamente con HMAC-SHA256."""
    secret = os.getenv("SECRET_KEY") or SECRET_KEY
    expires_at = int(time.time()) + (max_age_days * 86400)
    payload = f"{username}:{expires_at}"
    signature = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    raw_token = f"{payload}:{signature}"
    return base64.urlsafe_b64encode(raw_token.encode("utf-8")).decode("utf-8")


def verify_session_token(token: str) -> Optional[str]:
    """Verifica firma y vigencia del token de sesión."""
    try:
        secret = os.getenv("SECRET_KEY") or SECRET_KEY
        raw = base64.urlsafe_b64decode(token.encode("utf-8")).decode("utf-8")
        parts = raw.split(":")
        if len(parts) != 3:
            return None
        user, expires_at_str, signature = parts
        expires_at = int(expires_at_str)
        if time.time() > expires_at:
            return None
        payload = f"{user}:{expires_at}"
        expected_sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if hmac.compare_digest(signature, expected_sig):
            return user
        return None
    except Exception:
        return None


def verify_basic_auth(auth_header: str) -> bool:
    """Valida cabecera HTTP Basic Auth si no existe cookie de sesión."""
    try:
        if not auth_header or not auth_header.startswith("Basic "):
            return False
        encoded = auth_header.split(" ", 1)[1].strip()
        decoded = base64.b64decode(encoded).decode("utf-8")
        if ":" not in decoded:
            return False
        user, pwd = decoded.split(":", 1)
        valid_user = (os.getenv("APP_USER") or "admin").strip()
        valid_pass = os.getenv("APP_PASSWORD") or "PlasticTrade2026!"
        return hmac.compare_digest(user.strip(), valid_user) and hmac.compare_digest(pwd, valid_pass)
    except Exception:
        return False


def is_request_authenticated(request: Request) -> bool:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token and verify_session_token(token):
        return True
    auth = request.headers.get("Authorization")
    if auth and verify_basic_auth(auth):
        return True
    return False


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    """Protege el dashboard y todos los endpoints de datos dejando libre /api/health y /login."""
    path = request.url.path
    public_paths = {
        "/api/health",
        "/health",
        "/api/status",
        "/login",
        "/api/login",
        "/logout",
        "/api/logout",
        "/Logo.png",
        "/favicon.ico",
    }

    if path in public_paths or path.startswith("/static"):
        return await call_next(request)

    if is_request_authenticated(request):
        return await call_next(request)

    if path == "/":
        login_path = BASE_DIR / "login.html"
        if login_path.exists():
            resp = FileResponse(login_path, media_type="text/html")
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            resp.headers["Pragma"] = "no-cache"
            return resp
        return RedirectResponse(url="/login", status_code=303)

    accept = request.headers.get("accept", "")
    if "text/html" in accept and not path.startswith("/api/"):
        return RedirectResponse(url="/login", status_code=303)

    return JSONResponse(
        status_code=401,
        content={"detail": "Acceso no autorizado. Inicie sesión en Plastic Trade.", "authenticated": False},
        headers={"WWW-Authenticate": 'Basic realm="Plastic Trade"'},
    )


# SessionMiddleware registrado después para envolver security_middleware y exponer request.session
app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    same_site="lax",
    path="/",
    max_age=86400 * 7,
)


# ==========================================
# GESTOR DE ALMACENAMIENTO (SUPABASE + FALLBACK + DEMO)
# ==========================================
class StorageManager:
    """
    Administra persistencia en Supabase (`entradas_ambientales` y `salidas_ambientales`),
    con fallback local automático si las tablas aún no se han creado en Supabase,
    y almacén 100% aislado en memoria para Modo Demo Excel.
    """

    def __init__(self, client: Optional[Client], admin_client: Optional[Client] = None):
        self.client = client
        self.admin_client = admin_client or client
        self.local_file = Path(tempfile.gettempdir()) / "plastic_trade_v2_local_store.json"
        self.supabase_tables_ready: Dict[str, bool] = {
            "entradas_ambientales": False,
            "salidas_ambientales": False,
        }
        self._local_data: Dict[str, List[Dict[str, Any]]] = {
            "entradas_ambientales": [],
            "salidas_ambientales": [],
        }
        self._next_local_id = 1
        self.demo_data: Dict[str, List[Dict[str, Any]]] = {
            "entradas_ambientales": [],
            "salidas_ambientales": [],
        }
        self._next_demo_id = 1
        self._load_local()
        self.check_supabase_tables()

    def _load_local(self):
        if self.local_file.exists():
            try:
                raw = json.loads(self.local_file.read_text(encoding="utf-8"))
                self._local_data["entradas_ambientales"] = raw.get("entradas_ambientales", [])
                self._local_data["salidas_ambientales"] = raw.get("salidas_ambientales", [])
                max_id = 0
                for rows in self._local_data.values():
                    for r in rows:
                        max_id = max(max_id, int(r.get("id") or 0))
                self._next_local_id = max_id + 1
            except Exception:
                pass

    def _save_local(self):
        try:
            self.local_file.write_text(
                json.dumps(self._local_data, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as e:
            print(f"[AVISO] No se pudo persistir caché local: {e}")

    def check_supabase_tables(self) -> Dict[str, bool]:
        if not self.client:
            self.supabase_tables_ready = {"entradas_ambientales": False, "salidas_ambientales": False}
            return self.supabase_tables_ready
        for tbl in ("entradas_ambientales", "salidas_ambientales"):
            try:
                self.client.table(tbl).select("id").limit(1).execute()
                self.supabase_tables_ready[tbl] = True
            except Exception as e:
                self.supabase_tables_ready[tbl] = False
                if "PGRST205" not in str(e):
                    print(f"[AVISO] Error consultando {tbl} en Supabase: {e}")
        return self.supabase_tables_ready

    def _fetch_all_supabase(self, table_name: str) -> List[Dict[str, Any]]:
        all_rows: List[Dict[str, Any]] = []
        page_size = 1000
        offset = 0
        while True:
            res = (
                self.client.table(table_name)
                .select("*")
                .order("id", desc=False)
                .range(offset, offset + page_size - 1)
                .execute()
            )
            batch = res.data or []
            all_rows.extend(batch)
            if len(batch) < page_size:
                break
            offset += page_size
        return all_rows

    def get_records(self, table_name: str, demo: bool = False) -> List[Dict[str, Any]]:
        if demo:
            return list(self.demo_data.get(table_name, []))
        if self.client and self.supabase_tables_ready.get(table_name):
            try:
                return self._fetch_all_supabase(table_name)
            except Exception as e:
                print(f"[AVISO] Fallo lectura Supabase ({table_name}), usando caché local: {e}")
                if "PGRST205" in str(e):
                    self.supabase_tables_ready[table_name] = False
        return list(self._local_data.get(table_name, []))

    def insert_deduplicated(
        self,
        table_name: str,
        records: List[Dict[str, Any]],
        demo: bool = False,
    ) -> Dict[str, Any]:
        """
        Deduplica registros contra la BD existente (Supabase / Demo / Local) y contra
        repeticiones internas del mismo archivo antes de insertar únicamente los nuevos.
        Usa `upsert(..., ignore_duplicates=True)` como respaldo adicional en Supabase.
        """
        if not records:
            return {
                "insertados": 0,
                "duplicados_omitidos": 0,
                "storage": "demo" if demo else ("supabase" if (self.client and self.supabase_tables_ready.get(table_name)) else "local_fallback"),
            }

        if table_name == "entradas_ambientales":
            key_fn = build_entrada_dedup_key
            conflict_cols = "sitio,anio,residuo,mes,cantidad"
        elif table_name == "salidas_ambientales":
            key_fn = build_salida_dedup_key
            conflict_cols = "fecha_entrega,sitio_cliente,orden_compra,especificacion_raw,piezas"
        else:
            raise ValueError(f"Tabla no soportada: {table_name}")

        # 1. Consultar registros existentes en el almacén activo
        if not demo and self.client and not self.supabase_tables_ready.get(table_name):
            self.check_supabase_tables()

        existing_rows = self.get_records(table_name, demo=demo)
        existing_keys = {key_fn(r) for r in existing_rows}

        # 2. Filtrar duplicados (contra BD existente y dentro del mismo archivo Excel)
        nuevos_registros: List[Dict[str, Any]] = []
        duplicados_omitidos = 0
        for rec in records:
            k = key_fn(rec)
            if k in existing_keys:
                duplicados_omitidos += 1
                continue
            existing_keys.add(k)
            nuevos_registros.append(dict(rec))

        # 3. Si no hay registros nuevos, terminar sin error
        if not nuevos_registros:
            storage_used = "demo" if demo else (
                "supabase" if (self.client and self.supabase_tables_ready.get(table_name)) else "local_fallback"
            )
            return {
                "insertados": 0,
                "duplicados_omitidos": duplicados_omitidos,
                "storage": storage_used,
            }

        # 4. Guardar únicamente los nuevos registros
        if demo:
            for rec in nuevos_registros:
                rec["id"] = self._next_demo_id
                self._next_demo_id += 1
                self.demo_data[table_name].append(rec)
            return {
                "insertados": len(nuevos_registros),
                "duplicados_omitidos": duplicados_omitidos,
                "storage": "demo",
            }

        if self.client and self.supabase_tables_ready.get(table_name):
            try:
                batch_size = 200
                total_inserted = 0
                for i in range(0, len(nuevos_registros), batch_size):
                    batch = nuevos_registros[i: i + batch_size]
                    try:
                        res = (
                            self.client.table(table_name)
                            .upsert(batch, on_conflict=conflict_cols, ignore_duplicates=True)
                            .execute()
                        )
                        total_inserted += len(res.data) if res.data is not None else len(batch)
                    except Exception as e_upsert:
                        # Si la tabla en Postgres aún no tiene el índice UNIQUE compuesto (42P10),
                        # insertar directamente ya que las llaves fueron deduplicadas contra Supabase
                        if "42P10" in str(e_upsert) or "no unique or exclusion constraint" in str(e_upsert).lower():
                            res = self.client.table(table_name).insert(batch).execute()
                            total_inserted += len(res.data) if res.data is not None else len(batch)
                        else:
                            raise
                return {
                    "insertados": total_inserted,
                    "duplicados_omitidos": duplicados_omitidos,
                    "storage": "supabase",
                }
            except Exception as e:
                print(f"[AVISO] Error insertando en Supabase ({table_name}): {e}")
                if "PGRST205" in str(e):
                    self.supabase_tables_ready[table_name] = False

        # Fallback local persistente
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        for rec in nuevos_registros:
            rec["id"] = self._next_local_id
            self._next_local_id += 1
            rec.setdefault("created_at", now_iso)
            self._local_data[table_name].append(rec)
        self._save_local()
        return {
            "insertados": len(nuevos_registros),
            "duplicados_omitidos": duplicados_omitidos,
            "storage": "local_fallback",
        }

    def upsert_records(
        self,
        table_name: str,
        records: List[Dict[str, Any]],
        demo: bool = False,
    ) -> Dict[str, Any]:
        res = self.insert_deduplicated(table_name, records, demo=demo)
        res["inserted"] = res["insertados"]
        return res

    def delete_record(self, table_name: str, record_id: int, demo: bool = False) -> bool:
        if demo:
            before = len(self.demo_data[table_name])
            self.demo_data[table_name] = [r for r in self.demo_data[table_name] if int(r.get("id", -1)) != record_id]
            return len(self.demo_data[table_name]) < before

        if self.client and self.supabase_tables_ready.get(table_name):
            try:
                self.client.table(table_name).delete().eq("id", record_id).execute()
                return True
            except Exception as e:
                print(f"[AVISO] Error eliminando id={record_id} en Supabase ({table_name}): {e}")

        before = len(self._local_data[table_name])
        self._local_data[table_name] = [r for r in self._local_data[table_name] if int(r.get("id", -1)) != record_id]
        if len(self._local_data[table_name]) < before:
            self._save_local()
            return True
        return False

    def clear_table(self, table_name: str, demo: bool = False) -> bool:
        if demo:
            self.demo_data[table_name] = []
            return True

        if self.client and self.supabase_tables_ready.get(table_name):
            try:
                self.client.table(table_name).delete().neq("id", -1).execute()
                return True
            except Exception as e:
                print(f"[AVISO] Error limpiando {table_name} en Supabase: {e}")

        self._local_data[table_name] = []
        self._save_local()
        return True

    def load_demo_simulation(self) -> Dict[str, int]:
        ent, sal = generar_datos_demo()
        self.demo_data["entradas_ambientales"] = ent
        self.demo_data["salidas_ambientales"] = sal
        self._next_demo_id = max(len(ent), len(sal)) + 10
        return {"entradas": len(ent), "salidas": len(sal)}

    def clear_demo(self):
        self.demo_data["entradas_ambientales"] = []
        self.demo_data["salidas_ambientales"] = []

    def update_records(
        self,
        table_name: str,
        updates: List[Dict[str, Any]],
        demo: bool = False,
    ) -> Dict[str, Any]:
        """
        Ejecuta UPDATE por `id` sobre la tabla indicada (Supabase, Demo o respaldo local)
        restringiendo estrictamente los campos permitidos por tabla.
        """
        allowed_cols = {
            "entradas_ambientales": {
                "cantidad",
                "co2_sin_emitir_ec",
                "arboles_sin_talar_cono",
                "energia_kwh_cono",
                "agua_litros_cono",
                "combustible_litros_cono",
            },
            "salidas_ambientales": {
                "fecha_entrega",
                "mes",
                "orden_compra",
                "especificacion_raw",
                "peso_unitario_kg",
                "piezas",
                "total_kg",
                "ton_co2_ec",
                "ton_co2_sec",
                "ton_co2_sin_emitir",
            },
        }
        if table_name not in allowed_cols:
            raise ValueError(f"Tabla no soportada para actualización: {table_name}")

        whitelist = allowed_cols[table_name]
        numeric_cols = {
            "cantidad",
            "co2_sin_emitir_ec",
            "arboles_sin_talar_cono",
            "energia_kwh_cono",
            "agua_litros_cono",
            "combustible_litros_cono",
            "peso_unitario_kg",
            "piezas",
            "total_kg",
            "ton_co2_ec",
            "ton_co2_sec",
            "ton_co2_sin_emitir",
        }
        sanitized: List[Tuple[int, Dict[str, Any]]] = []
        for item in updates:
            if "id" not in item or item["id"] is None:
                continue
            rec_id = int(item["id"])
            # Soporta tanto {id, despues: {...}} como {id, cantidad: ..., ...}
            source_dict = item.get("despues") if isinstance(item.get("despues"), dict) else item
            payload: Dict[str, Any] = {}
            for k, v in source_dict.items():
                if k not in whitelist or v is None:
                    continue
                if k in numeric_cols:
                    payload[k] = float(v)
                else:
                    payload[k] = str(v)
            if payload:
                sanitized.append((rec_id, payload))

        if not sanitized:
            storage_used = "demo" if demo else (
                "supabase" if (self.client and self.supabase_tables_ready.get(table_name)) else "local_fallback"
            )
            return {"actualizados": 0, "errores": ["No se encontraron columnas válidas para actualizar."], "storage": storage_used}

        if demo:
            by_id = {int(r.get("id", -1)): r for r in self.demo_data.get(table_name, [])}
            updated = 0
            errores: List[str] = []
            for rec_id, payload in sanitized:
                target = by_id.get(rec_id)
                if target is None:
                    errores.append(f"ID {rec_id} no encontrado en Demo")
                    continue
                target.update(payload)
                updated += 1
            return {"actualizados": updated, "errores": errores, "storage": "demo"}

        if self.client and not self.supabase_tables_ready.get(table_name):
            self.check_supabase_tables()

        write_client = self.admin_client or self.client
        if write_client and self.supabase_tables_ready.get(table_name):
            updated = 0
            errores = []
            for rec_id, payload in sanitized:
                try:
                    res = write_client.table(table_name).update(payload).eq("id", rec_id).execute()
                    if res.data is not None and len(res.data) == 0:
                        errores.append(
                            f"ID {rec_id}: 0 filas afectadas en Supabase (verifique políticas RLS o SUPABASE_SERVICE_ROLE_KEY)."
                        )
                    else:
                        updated += 1
                except Exception as e:
                    errores.append(f"ID {rec_id}: {str(e)}")
            return {"actualizados": updated, "errores": errores, "storage": "supabase"}

        # Fallback local persistente
        by_id = {int(r.get("id", -1)): r for r in self._local_data.get(table_name, [])}
        updated = 0
        errores = []
        for rec_id, payload in sanitized:
            target = by_id.get(rec_id)
            if target is None:
                errores.append(f"ID {rec_id} no encontrado en caché local")
                continue
            target.update(payload)
            updated += 1
        if updated:
            self._save_local()
        return {"actualizados": updated, "errores": errores, "storage": "local_fallback"}


storage = StorageManager(supabase_client, supabase_admin_client)


# ==========================================
# AGREGACIÓN ANALÍTICA PARA DASHBOARD Y PDF
# ==========================================
def _norm_cmp(val: Optional[str]) -> str:
    if not val:
        return ""
    s = "".join(c for c in unicodedata.normalize("NFKD", str(val).strip()) if not unicodedata.combining(c))
    return s.lower()


def _ent_co2_kg(r: Dict[str, Any]) -> float:
    return float(r.get("co2_sin_emitir_ec") if r.get("co2_sin_emitir_ec") is not None else (r.get("co2_ec") or 0))


def _ent_co2(r: Dict[str, Any]) -> float:
    """Convierte co2_sin_emitir_ec (en kg desde Datos entradas PT) a toneladas (tCO2e)."""
    return _ent_co2_kg(r) / 1000.0


def _parse_sitios_filter(
    sitio: Optional[str] = None,
    sitios: Optional[List[str]] = None,
) -> List[str]:
    """Normaliza selección simple o múltiple de sitios/clientes (lista o cadena separada por comas)."""
    raw_items: List[str] = []
    if sitios:
        for item in sitios:
            if item:
                raw_items.extend(str(item).split(","))
    if sitio:
        raw_items.extend(str(sitio).split(","))

    result: List[str] = []
    seen = set()
    for item in raw_items:
        clean = item.strip()
        cmp_val = _norm_cmp(clean)
        if not cmp_val or cmp_val == "todos":
            continue
        if cmp_val not in seen:
            seen.add(cmp_val)
            result.append(clean)
    return result


def _ent_arboles(r: Dict[str, Any]) -> float:
    return float(r.get("arboles_sin_talar_cono") if r.get("arboles_sin_talar_cono") is not None else (r.get("arboles") or 0))


def _ent_energia(r: Dict[str, Any]) -> float:
    return float(r.get("energia_kwh_cono") if r.get("energia_kwh_cono") is not None else (r.get("energia_kw") or 0))


def _ent_agua(r: Dict[str, Any]) -> float:
    return float(r.get("agua_litros_cono") if r.get("agua_litros_cono") is not None else (r.get("agua_l") or 0))


def _ent_combustible(r: Dict[str, Any]) -> float:
    return float(r.get("combustible_litros_cono") if r.get("combustible_litros_cono") is not None else (r.get("combustible_l") or 0))


def _sal_cliente(r: Dict[str, Any]) -> str:
    return str(r.get("sitio_cliente") or r.get("cliente") or "Sin Cliente").strip()


def _sal_fecha(r: Dict[str, Any]) -> str:
    return str(r.get("fecha_entrega") or r.get("fecha") or "").strip()


def _sal_spec(r: Dict[str, Any]) -> str:
    return str(r.get("especificacion_raw") or r.get("especificacion") or "").strip()


def filtrar_registros(
    entradas: List[Dict[str, Any]],
    salidas: List[Dict[str, Any]],
    sitio: Optional[str] = None,
    mes: Optional[str] = None,
    residuo: Optional[str] = None,
    sitios: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    sitios_list = _parse_sitios_filter(sitio=sitio, sitios=sitios)
    sitios_norm_set = {_norm_cmp(s) for s in sitios_list}
    f_mes = _norm_cmp(mes)
    f_residuo = _norm_cmp(residuo)

    ent_f = []
    for r in entradas:
        if sitios_norm_set and _norm_cmp(r.get("sitio")) not in sitios_norm_set:
            continue
        if f_mes and f_mes != "todos" and _norm_cmp(r.get("mes")) != f_mes:
            continue
        if f_residuo and f_residuo != "todos" and _norm_cmp(r.get("residuo")) != f_residuo:
            continue
        ent_f.append(r)

    sal_f = []
    for r in salidas:
        if sitios_norm_set and _norm_cmp(_sal_cliente(r)) not in sitios_norm_set:
            continue
        if f_mes and f_mes != "todos" and _norm_cmp(r.get("mes")) != f_mes:
            continue
        sal_f.append(r)

    return ent_f, sal_f


def build_dashboard_payload(
    sitio: Optional[str] = None,
    mes: Optional[str] = None,
    residuo: Optional[str] = None,
    demo: bool = False,
    sitios: Optional[List[str]] = None,
) -> Dict[str, Any]:
    all_ent = storage.get_records("entradas_ambientales", demo=demo)
    all_sal = storage.get_records("salidas_ambientales", demo=demo)

    # Opciones de filtros (sobre el universo completo cargado)
    sitios_set = set()
    meses_set = set()
    residuos_set = set()
    for r in all_ent:
        if r.get("sitio"):
            sitios_set.add(str(r["sitio"]).strip())
        if r.get("mes"):
            meses_set.add(str(r["mes"]).strip())
        if r.get("residuo"):
            residuos_set.add(str(r["residuo"]).strip())
    for r in all_sal:
        cli = _sal_cliente(r)
        if cli and cli != "Sin Cliente":
            sitios_set.add(cli)
        if r.get("mes"):
            meses_set.add(str(r["mes"]).strip())

    meses_ordenados = [m for m in MESES_ORDEN if m in meses_set] + sorted(
        m for m in meses_set if m not in MESES_ORDEN
    )

    sitios_seleccionados = _parse_sitios_filter(sitio=sitio, sitios=sitios)
    ent_f, sal_f = filtrar_registros(
        all_ent, all_sal, sitio=sitio, sitios=sitios, mes=mes, residuo=residuo
    )

    # Bloque A: KPIs de Entradas (sin recalcular; suma directa de columnas del Excel)
    ent_sitio_agg: Dict[str, Dict[str, float]] = {}
    for r in ent_f:
        s_name = str(r.get("sitio") or "Sin Sitio").strip()
        slot = ent_sitio_agg.setdefault(s_name, {"co2_ec": 0.0, "cantidad": 0.0})
        slot["co2_ec"] += _ent_co2(r)
        slot["cantidad"] += float(r.get("cantidad") or 0)

    top3_raw = sorted(
        [(k, v) for k, v in ent_sitio_agg.items() if v["co2_ec"] > 0],
        key=lambda kv: kv[1]["co2_ec"],
        reverse=True,
    )[:3]
    top1_co2 = top3_raw[0][1]["co2_ec"] if top3_raw else 0.0
    top3_sitios_co2 = [
        {
            "posicion": idx,
            "sitio": s_name,
            "co2_ec": round(vals["co2_ec"], 4),
            "cantidad": round(vals["cantidad"], 2),
            "porcentaje_vs_top1": round((vals["co2_ec"] / top1_co2) * 100.0, 1) if top1_co2 > 0 else 0.0,
        }
        for idx, (s_name, vals) in enumerate(top3_raw, start=1)
    ]

    kpi_ent = {
        "cantidad_total": round(sum(float(r.get("cantidad") or 0) for r in ent_f), 2),
        "co2_ec": round(sum(_ent_co2(r) for r in ent_f), 4),
        "arboles": round(sum(_ent_arboles(r) for r in ent_f), 2),
        "energia_kw": round(sum(_ent_energia(r) for r in ent_f), 2),
        "agua_l": round(sum(_ent_agua(r) for r in ent_f), 2),
        "combustible_l": round(sum(_ent_combustible(r) for r in ent_f), 2),
        "registros": len(ent_f),
        "top3_sitios_co2": top3_sitios_co2,
    }

    # Bloque B: KPIs de Salidas
    kpi_sal = {
        "total_kg": round(sum(float(r.get("total_kg") or 0) for r in sal_f), 2),
        "total_piezas": round(sum(float(r.get("piezas") or 0) for r in sal_f), 2),
        "ton_co2_ec": round(sum(float(r.get("ton_co2_ec") or 0) for r in sal_f), 4),
        "ton_co2_sec": round(sum(float(r.get("ton_co2_sec") or 0) for r in sal_f), 4),
        "ton_co2_sin_emitir": round(sum(float(r.get("ton_co2_sin_emitir") or 0) for r in sal_f), 4),
        "registros": len(sal_f),
    }

    # Gráfica 1: Desempeño por Sitio / Cliente
    sitio_agg: Dict[str, Dict[str, float]] = {}
    for r in ent_f:
        s = str(r.get("sitio") or "Sin Sitio").strip()
        slot = sitio_agg.setdefault(s, {"co2_entradas": 0.0, "co2_salidas": 0.0, "kg_entradas": 0.0, "kg_salidas": 0.0})
        slot["co2_entradas"] += _ent_co2(r)
        slot["kg_entradas"] += float(r.get("cantidad") or 0)
    for r in sal_f:
        c = _sal_cliente(r)
        slot = sitio_agg.setdefault(c, {"co2_entradas": 0.0, "co2_salidas": 0.0, "kg_entradas": 0.0, "kg_salidas": 0.0})
        slot["co2_salidas"] += float(r.get("ton_co2_sin_emitir") or 0)
        slot["kg_salidas"] += float(r.get("total_kg") or 0)

    top_sitios = sorted(
        sitio_agg.items(),
        key=lambda kv: (kv[1]["co2_entradas"] + kv[1]["co2_salidas"], kv[1]["kg_entradas"] + kv[1]["kg_salidas"]),
        reverse=True,
    )[:12]

    grafica_sitios = {
        "labels": [k for k, _ in top_sitios],
        "co2_entradas": [round(v["co2_entradas"], 3) for _, v in top_sitios],
        "co2_salidas": [round(v["co2_salidas"], 3) for _, v in top_sitios],
        "kg_entradas": [round(v["kg_entradas"], 2) for _, v in top_sitios],
        "kg_salidas": [round(v["kg_salidas"], 2) for _, v in top_sitios],
    }

    # Agregación mensual cronológica (Enero a Diciembre) separando Entradas y Salidas
    mes_ent_agg = {
        m: {"co2_entradas": 0.0, "kg_entradas": 0.0}
        for m in MESES_ORDEN
    }
    for r in ent_f:
        m = str(r.get("mes") or "")
        if m in mes_ent_agg:
            mes_ent_agg[m]["co2_entradas"] += _ent_co2(r)
            mes_ent_agg[m]["kg_entradas"] += float(r.get("cantidad") or 0)

    # Gráfica 2: Comparativa de Emisiones en Salidas: Sin Economía Circular (tCO2sEC) vs. Con Economía Circular (tCO2EC)
    mes_sal_agg = {
        m: {"ton_co2_sec": 0.0, "ton_co2_ec": 0.0, "ton_co2_sin_emitir": 0.0, "total_kg": 0.0}
        for m in MESES_ORDEN
    }
    for r in sal_f:
        m = str(r.get("mes") or "")
        if m in mes_sal_agg:
            sec_v = float(r.get("ton_co2_sec") or 0)
            ec_v = float(r.get("ton_co2_ec") or 0)
            ahorro_v = float(r.get("ton_co2_sin_emitir") if r.get("ton_co2_sin_emitir") is not None else (sec_v - ec_v))
            mes_sal_agg[m]["ton_co2_sec"] += sec_v
            mes_sal_agg[m]["ton_co2_ec"] += ec_v
            mes_sal_agg[m]["ton_co2_sin_emitir"] += ahorro_v
            mes_sal_agg[m]["total_kg"] += float(r.get("total_kg") or 0)

    comparativa_salidas_mensual = {
        "labels": MESES_ORDEN,
        "labels_cortos": [m[:3] for m in MESES_ORDEN],
        "ton_co2_sec": [round(mes_sal_agg[m]["ton_co2_sec"], 3) for m in MESES_ORDEN],
        "ton_co2_ec": [round(mes_sal_agg[m]["ton_co2_ec"], 3) for m in MESES_ORDEN],
        "ton_co2_sin_emitir": [round(mes_sal_agg[m]["ton_co2_sin_emitir"], 3) for m in MESES_ORDEN],
        "total_kg": [round(mes_sal_agg[m]["total_kg"], 2) for m in MESES_ORDEN],
    }

    tendencia_mensual_entradas = {
        "labels": MESES_ORDEN,
        "labels_cortos": [m[:3] for m in MESES_ORDEN],
        "co2_ec": [round(mes_ent_agg[m]["co2_entradas"], 4) for m in MESES_ORDEN],
        "cantidad": [round(mes_ent_agg[m]["kg_entradas"], 2) for m in MESES_ORDEN],
    }

    # Gráfica 3: Distribución por Tipo de Residuo (en kilogramos)
    res_agg: Dict[str, Dict[str, float]] = {}
    for r in ent_f:
        res_name = str(r.get("residuo") or "Otro").strip()
        slot = res_agg.setdefault(res_name, {"cantidad": 0.0, "co2_ec": 0.0})
        slot["cantidad"] += float(r.get("cantidad") or 0)
        slot["co2_ec"] += _ent_co2(r)

    top_res = sorted(res_agg.items(), key=lambda kv: kv[1]["cantidad"], reverse=True)
    total_res_kg = sum(v["cantidad"] for _, v in top_res)
    grafica_residuos = {
        "labels": [k for k, _ in top_res],
        "cantidades": [round(v["cantidad"], 2) for _, v in top_res],
        "porcentajes": [
            round((v["cantidad"] / total_res_kg) * 100.0, 1) if total_res_kg > 0 else 0.0
            for _, v in top_res
        ],
        "co2_ec": [round(v["co2_ec"], 3) for _, v in top_res],
        "total_kg": round(total_res_kg, 2),
        "unidad": "kg",
    }

    # Visibilidad condicional estricta de bloques y gráficas (nunca mostrar bloques/gráficas en 0)
    tiene_entradas = (len(ent_f) > 0) and (
        kpi_ent["cantidad_total"] > 0 or kpi_ent["co2_ec"] > 0
    )
    tiene_salidas = (len(sal_f) > 0) and (
        kpi_sal["total_kg"] > 0 or kpi_sal["ton_co2_sin_emitir"] > 0
    )
    sitios_con_datos = [
        k for k, v in sitio_agg.items()
        if (v["co2_entradas"] + v["co2_salidas"] + v["kg_entradas"] + v["kg_salidas"]) > 0
    ]
    sitios_activos_count = len(sitios_con_datos)
    tiene_residuos = any(float(kg or 0) > 0 for kg in grafica_residuos["cantidades"])

    mostrar_comparativa_salidas = tiene_salidas
    mostrar_desempeno_sitios = (len(sitios_seleccionados) != 1) and (sitios_activos_count >= 2)
    mostrar_distribucion_residuos = tiene_residuos

    return {
        "demo": demo,
        "supabase_tables_ready": storage.supabase_tables_ready,
        "supabase_connected": supabase_client is not None,
        "entradas": kpi_ent,
        "salidas": kpi_sal,
        "filtros_disponibles": {
            "sitios": sorted(sitios_set),
            "meses": meses_ordenados,
            "residuos": sorted(residuos_set),
        },
        "visibilidad_graficas": {
            "mostrar_bloque_a": tiene_entradas,
            "mostrar_bloque_b": tiene_salidas,
            "mostrar_desempeno_sitios": mostrar_desempeno_sitios,
            "mostrar_comparativa_salidas": mostrar_comparativa_salidas,
            "mostrar_distribucion_residuos": mostrar_distribucion_residuos,
            "sitios_activos_count": sitios_activos_count,
            "sitios_seleccionados": sitios_seleccionados,
            "tiene_entradas": tiene_entradas,
            "tiene_salidas": tiene_salidas,
            "tiene_residuos": tiene_residuos,
        },
        "graficas": {
            "desempeno_sitios": grafica_sitios,
            "comparativa_salidas_mensual": comparativa_salidas_mensual,
            "tendencia_mensual_entradas": tendencia_mensual_entradas,
            "distribucion_residuos": grafica_residuos,
        },
    }


# ==========================================
# MOTOR DE GRÁFICOS CON IA (OPENAI + FALLBACK)
# ==========================================
PT_PALETTE = [
    "#0088D6", "#78BE20", "#0EA5E9", "#10B981",
    "#F59E0B", "#6366F1", "#14B8A6", "#EC4899",
]


def _generar_grafico_ia_fallback(
    prompt: str,
    ent_f: List[Dict[str, Any]],
    sal_f: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Motor analítico determinista en Python para consultas en lenguaje natural sin API key."""
    p_norm = _norm_cmp(prompt)

    # 1. Detectar si el prompt nombra explícitamente uno o más sitios/clientes
    sitios_all = list({str(r.get("sitio", "")).strip() for r in ent_f if r.get("sitio")} |
                      {_sal_cliente(r) for r in sal_f if _sal_cliente(r) != "Sin Cliente"})
    sitios_mencionados = [s for s in sitios_all if len(_norm_cmp(s)) >= 3 and _norm_cmp(s) in p_norm]
    if sitios_mencionados:
        m_set = {_norm_cmp(s) for s in sitios_mencionados}
        ent_sub = [r for r in ent_f if _norm_cmp(r.get("sitio")) in m_set]
        sal_sub = [r for r in sal_f if _norm_cmp(_sal_cliente(r)) in m_set]
        scope_label = ", ".join(sitios_mencionados)
    else:
        ent_sub, sal_sub = ent_f, sal_f
        scope_label = "Todos los Sitios"

    # 2. Detectar si el prompt menciona residuos específicos (ej. Playo vs Cono)
    residuos_all = list({str(r.get("residuo", "")).strip() for r in ent_sub if r.get("residuo")})
    res_mencionados = [res for res in residuos_all if len(_norm_cmp(res)) >= 3 and _norm_cmp(res) in p_norm]

    # 3. Detectar tipo de gráfico sugerido
    chart_type = "bar"
    if any(w in p_norm for w in ("pastel", "pie", "circular")):
        chart_type = "pie"
    elif any(w in p_norm for w in ("dona", "doughnut", "anillo")):
        chart_type = "doughnut"
    elif any(w in p_norm for w in ("linea", "tendencia", "evolucion", "mensual", "meses")):
        chart_type = "line"

    # 4. Detectar métrica objetivo
    metric_fn = _ent_co2
    metric_is_co2 = True
    metric_label = "CO2e Sin Emitir por EC"
    if any(w in p_norm for w in ("arbol", "arboles")):
        metric_fn = _ent_arboles
        metric_is_co2 = False
        metric_label = "Árboles Sin Talar"
    elif any(w in p_norm for w in ("energia", "kw")):
        metric_fn = _ent_energia
        metric_is_co2 = False
        metric_label = "Energía No Consumida (kW/hr)"
    elif "agua" in p_norm:
        metric_fn = _ent_agua
        metric_is_co2 = False
        metric_label = "Agua No Consumida (Litros)"
    elif any(w in p_norm for w in ("combustible", "diesel", "fosil")):
        metric_fn = _ent_combustible
        metric_is_co2 = False
        metric_label = "Combustible Fósil No Consumido (Litros)"
    elif any(w in p_norm for w in ("cantidad", "kilo", "kg", "volumen", "peso")) and "co2" not in p_norm:
        metric_fn = lambda r: float(r.get("cantidad") or 0)
        metric_is_co2 = False
        metric_label = "Cantidad Recuperada (kg)"

    # Caso A: Consulta sobre Salidas (CO2EC vs CO2sEC vs Ahorro)
    if any(w in p_norm for w in ("salida", "salidas", "entrega", "entregas", "co2sec", "sin economia")) and not res_mencionados:
        if any(w in p_norm for w in ("mes", "mensual", "evolucion", "tendencia")):
            labels = MESES_ORDEN
            ec_vals = [round(sum(float(r.get("ton_co2_ec") or 0) for r in sal_sub if r.get("mes") == m), 3) for m in labels]
            sec_vals = [round(sum(float(r.get("ton_co2_sec") or 0) for r in sal_sub if r.get("mes") == m), 3) for m in labels]
            ahorro_vals = [round(sum(float(r.get("ton_co2_sin_emitir") or 0) for r in sal_sub if r.get("mes") == m), 3) for m in labels]
            tot_ahorro = round(sum(ahorro_vals), 3)
            return {
                "type": "line" if chart_type == "line" else "bar",
                "title": f"Salidas: Comparativa CO2 Mensual ({scope_label})",
                "subtitle": "CO2 Con Economía Circular vs. Sin Economía Circular vs. Ahorro Neto (tCO2e)",
                "y_label": "Toneladas CO2e",
                "labels": labels,
                "datasets": [
                    {"label": "CO2 Sin Economía Circular (t)", "data": sec_vals, "backgroundColor": "#94A3B8", "borderColor": "#64748B"},
                    {"label": "CO2 Con Economía Circular (t)", "data": ec_vals, "backgroundColor": "#0088D6", "borderColor": "#0070B8"},
                    {"label": "CO2 Sin Emitir / Ahorro (t)", "data": ahorro_vals, "backgroundColor": "#78BE20", "borderColor": "#65A30D"},
                ],
                "insight": f"En el alcance '{scope_label}', las salidas analizadas acumulan un ahorro neto total de {tot_ahorro:,.3f} tCO2e gracias a la Economía Circular.",
                "engine": "analitico_local",
            }
        # Por cliente de salidas
        cli_agg: Dict[str, float] = {}
        for r in sal_sub:
            c = _sal_cliente(r)
            cli_agg[c] = cli_agg.get(c, 0.0) + float(r.get("ton_co2_sin_emitir") or 0)
        top = sorted(cli_agg.items(), key=lambda x: x[1], reverse=True)[:10]
        labels = [k for k, _ in top]
        vals = [round(v, 3) for _, v in top]
        lider = f"{labels[0]} ({vals[0]:,.3f} tCO2e)" if labels else "sin registros"
        return {
            "type": chart_type,
            "title": f"CO2 Sin Emitir en Salidas por Cliente ({scope_label})",
            "subtitle": "Toneladas de CO2e evitadas en entregas con Economía Circular",
            "y_label": "Toneladas CO2e",
            "labels": labels,
            "datasets": [{
                "label": "tCO2e Sin Emitir",
                "data": vals,
                "backgroundColor": PT_PALETTE[:len(labels)] if chart_type in ("pie", "doughnut") else "#78BE20",
                "borderColor": "#65A30D",
            }],
            "insight": f"El cliente con mayor mitigación de CO2 en salidas es {lider}. Total filtrado: {sum(vals):,.3f} tCO2e.",
            "engine": "analitico_local",
        }

    # Caso B: Comparación por residuo específico (ej. "Compara el CO2 evitado de Playo vs Cono en Quaker Nau")
    if res_mencionados or any(w in p_norm for w in ("residuo", "residuos", "material", "distribucion", "playo", "cono", "carton")):
        ent_target = ent_sub
        if res_mencionados:
            rm_set = {_norm_cmp(x) for x in res_mencionados}
            ent_target = [r for r in ent_sub if _norm_cmp(r.get("residuo")) in rm_set]

        agg: Dict[str, float] = {}
        for r in ent_target:
            k = str(r.get("residuo") or "Otro")
            agg[k] = agg.get(k, 0.0) + metric_fn(r)
        top = sorted(agg.items(), key=lambda x: x[1], reverse=True)
        labels = [k for k, _ in top]
        vals = [round(v, 3) for _, v in top]
        total = sum(vals)
        lider = f"{labels[0]} con {vals[0]:,.2f}" if labels else "sin datos suficientes"
        return {
            "type": chart_type,
            "title": f"{metric_label} por Residuo ({scope_label})",
            "subtitle": f"Comparativa basada en {len(ent_target)} registros de entradas",
            "y_label": metric_label,
            "labels": labels,
            "datasets": [{
                "label": metric_label,
                "data": vals,
                "backgroundColor": [PT_PALETTE[i % len(PT_PALETTE)] for i in range(len(labels))],
                "borderColor": "#0070B8",
            }],
            "insight": f"Para '{scope_label}', el residuo líder en {metric_label} es {lider}, sobre un total acumulado de {total:,.2f}.",
            "engine": "analitico_local",
        }

    # Caso C: Evolución mensual
    if any(w in p_norm for w in ("mes", "mensual", "evolucion", "tendencia", "ano", "tiempo")):
        labels = MESES_ORDEN
        ent_vals = [round(sum(metric_fn(r) for r in ent_sub if r.get("mes") == m), 3) for m in labels]
        sal_vals = [round(sum(float(r.get("ton_co2_sin_emitir") or 0) for r in sal_sub if r.get("mes") == m), 3) for m in labels]
        datasets = [
            {"label": f"Entradas: {metric_label}", "data": ent_vals, "backgroundColor": "#0088D6", "borderColor": "#0088D6"},
        ]
        if metric_is_co2 and any(v > 0 for v in sal_vals):
            datasets.append({"label": "Salidas: tCO2e Sin Emitir", "data": sal_vals, "backgroundColor": "#78BE20", "borderColor": "#78BE20"})
        max_idx = max(range(len(ent_vals)), key=lambda i: ent_vals[i]) if ent_vals else 0
        pico = f"{labels[max_idx]} ({ent_vals[max_idx]:,.2f})" if ent_vals else "N/D"
        return {
            "type": "line",
            "title": f"Evolución Mensual: {metric_label} ({scope_label})",
            "subtitle": "Serie cronológica de Enero a Diciembre",
            "y_label": metric_label,
            "labels": labels,
            "datasets": datasets,
            "insight": f"El pico mensual en Entradas ({metric_label}) se registró en {pico}, con un acumulado de {sum(ent_vals):,.2f}.",
            "engine": "analitico_local",
        }

    # Caso D: Desempeño por sitio (por defecto)
    agg_s: Dict[str, float] = {}
    for r in ent_sub:
        s = str(r.get("sitio") or "Sin Sitio")
        agg_s[s] = agg_s.get(s, 0.0) + metric_fn(r)
    top = sorted(agg_s.items(), key=lambda x: x[1], reverse=True)[:10]
    labels = [k for k, _ in top]
    vals = [round(v, 3) for _, v in top]
    lider = f"{labels[0]} ({vals[0]:,.2f})" if labels else "sin datos"
    return {
        "type": chart_type,
        "title": f"Top Sitios por {metric_label}",
        "subtitle": f"Comparativa sobre {len(ent_sub)} registros filtrados",
        "y_label": metric_label,
        "labels": labels,
        "datasets": [{
            "label": metric_label,
            "data": vals,
            "backgroundColor": [PT_PALETTE[i % len(PT_PALETTE)] for i in range(len(labels))] if chart_type in ("pie", "doughnut") else "#0088D6",
            "borderColor": "#0070B8",
        }],
        "insight": f"El sitio líder en {metric_label} es {lider}. Total acumulado en el tablero: {sum(vals):,.2f}.",
        "engine": "analitico_local",
    }


def generar_grafico_ia(
    prompt: str,
    sitio: Optional[str],
    mes: Optional[str],
    residuo: Optional[str],
    demo: bool,
    sitios: Optional[List[str]] = None,
) -> Dict[str, Any]:
    all_ent = storage.get_records("entradas_ambientales", demo=demo)
    all_sal = storage.get_records("salidas_ambientales", demo=demo)
    ent_f, sal_f = filtrar_registros(
        all_ent, all_sal, sitio=sitio, sitios=sitios, mes=mes, residuo=residuo
    )

    if not ent_f and not sal_f:
        return {
            "type": "bar",
            "title": "Sin datos disponibles para graficar",
            "subtitle": "Carga archivos de Entradas/Salidas o activa el Modo Demo",
            "y_label": "Valor",
            "labels": ["Sin datos"],
            "datasets": [{"label": "Sin registros", "data": [0], "backgroundColor": "#CBD5E1"}],
            "insight": "No existen registros bajo los filtros actuales. Sube un archivo Excel o simula datos en Modo Demo.",
            "engine": "analitico_local",
        }

    # Si existe cliente OpenAI, pedir configuración JSON segura para Chart.js
    if openai_client is not None:
        try:
            # Construir resumen compacto pero exacto para el LLM
            by_sitio_res: Dict[str, Dict[str, Dict[str, float]]] = {}
            for r in ent_f:
                s = str(r.get("sitio") or "Sin Sitio")
                res = str(r.get("residuo") or "Otro")
                slot = by_sitio_res.setdefault(s, {}).setdefault(res, {
                    "cantidad_kg": 0.0, "co2_ec": 0.0, "arboles": 0.0,
                    "energia_kw": 0.0, "agua_l": 0.0, "combustible_l": 0.0
                })
                slot["cantidad_kg"] += float(r.get("cantidad") or 0)
                slot["co2_ec"] += _ent_co2(r)
                slot["arboles"] += _ent_arboles(r)
                slot["energia_kw"] += _ent_energia(r)
                slot["agua_l"] += _ent_agua(r)
                slot["combustible_l"] += _ent_combustible(r)

            by_mes_ent: Dict[str, Dict[str, float]] = {}
            for r in ent_f:
                m = str(r.get("mes") or "Sin Mes")
                slot = by_mes_ent.setdefault(m, {"cantidad_kg": 0.0, "co2_ec": 0.0, "arboles": 0.0})
                slot["cantidad_kg"] += float(r.get("cantidad") or 0)
                slot["co2_ec"] += _ent_co2(r)
                slot["arboles"] += _ent_arboles(r)

            by_cli_sal: Dict[str, Dict[str, float]] = {}
            for r in sal_f:
                c = _sal_cliente(r)
                slot = by_cli_sal.setdefault(c, {"total_kg": 0.0, "ton_co2_ec": 0.0, "ton_co2_sec": 0.0, "ton_co2_sin_emitir": 0.0})
                slot["total_kg"] += float(r.get("total_kg") or 0)
                slot["ton_co2_ec"] += float(r.get("ton_co2_ec") or 0)
                slot["ton_co2_sec"] += float(r.get("ton_co2_sec") or 0)
                slot["ton_co2_sin_emitir"] += float(r.get("ton_co2_sin_emitir") or 0)

            by_mes_sal: Dict[str, Dict[str, float]] = {}
            for r in sal_f:
                m = str(r.get("mes") or "Sin Mes")
                slot = by_mes_sal.setdefault(m, {"total_kg": 0.0, "ton_co2_ec": 0.0, "ton_co2_sec": 0.0, "ton_co2_sin_emitir": 0.0})
                slot["total_kg"] += float(r.get("total_kg") or 0)
                slot["ton_co2_ec"] += float(r.get("ton_co2_ec") or 0)
                slot["ton_co2_sec"] += float(r.get("ton_co2_sec") or 0)
                slot["ton_co2_sin_emitir"] += float(r.get("ton_co2_sin_emitir") or 0)

            context_json = json.dumps({
                "entradas_por_sitio_y_residuo": by_sitio_res,
                "entradas_por_mes": by_mes_ent,
                "salidas_por_cliente": by_cli_sal,
                "salidas_por_mes": by_mes_sal,
            }, ensure_ascii=False)
            if len(context_json) > 14000:
                context_json = context_json[:14000]

            system_prompt = (
                "Eres un analista de datos ambientales de Plastic Trade. Con base EXCLUSIVA en los datos JSON provistos, "
                "responde SOLO con un objeto JSON válido para renderizar en Chart.js con estas claves exactas: "
                "'type' ('bar', 'line', 'doughnut' o 'pie'), 'title' (string corto), 'subtitle' (string corto), "
                "'y_label' (string), 'labels' (lista de strings), 'datasets' (lista de objetos con 'label', 'data' lista numérica, "
                "'backgroundColor' color hex o lista de hex de la paleta ['#0088D6','#78BE20','#0EA5E9','#10B981','#F59E0B','#6366F1']), "
                "e 'insight' (resumen ejecutivo en español de 1-2 oraciones con cifras reales). No inventes números."
            )
            resp = openai_client.chat.completions.create(
                model="gpt-4o-mini",
                response_format={"type": "json_object"},
                temperature=0.1,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"Solicitud del usuario: {prompt}\n\nDatos reales agregados:\n{context_json}"},
                ],
            )
            parsed = json.loads(resp.choices[0].message.content)
            if parsed.get("type") in {"bar", "line", "doughnut", "pie", "polarArea"} and parsed.get("labels") and parsed.get("datasets"):
                parsed["engine"] = "openai_gpt4o_mini"
                return parsed
        except Exception as e:
            print(f"[AVISO] Fallback IA local activado tras error de OpenAI: {e}")

    return _generar_grafico_ia_fallback(prompt, ent_f, sal_f)


# ==========================================
# RUTAS DE AUTENTICACIÓN Y PÁGINAS
# ==========================================
class LoginPayload(BaseModel):
    username: Optional[str] = None
    password: Optional[str] = None


@app.get("/", response_class=HTMLResponse)
async def serve_home(request: Request):
    home_path = BASE_DIR / "Home.html"
    if not home_path.exists():
        raise HTTPException(status_code=404, detail="Home.html no encontrado")

    # Consumir flag de sesión de un solo uso para disparar la animación de entrada corporativa
    just_logged_in = False
    try:
        just_logged_in = bool(request.session.pop("just_logged_in", False))
    except Exception:
        just_logged_in = False

    html = home_path.read_text(encoding="utf-8")
    if just_logged_in:
        html = html.replace(
            "window.__PT_JUST_LOGGED_IN__ = false;",
            "window.__PT_JUST_LOGGED_IN__ = true;",
            1,
        )

    return HTMLResponse(
        content=html,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )


@app.get("/Logo.png", response_class=FileResponse)
async def serve_logo():
    logo_path = BASE_DIR / "Logo.png"
    if not logo_path.exists():
        raise HTTPException(status_code=404, detail="Logo.png no encontrado")
    return FileResponse(logo_path, media_type="image/png")


@app.get("/health")
@app.get("/api/health")
@app.get("/api/status")
async def health_check():
    """Endpoint público para monitoreo de Render / UptimeRobot."""
    return {
        "status": "online",
        "version": "2.0.0",
        "service": "Plastic Trade • Portal Ambiental",
        "supabase_connected": supabase_client is not None,
        "supabase_tables_ready": storage.supabase_tables_ready,
    }


@app.get("/login", response_class=FileResponse)
async def serve_login(request: Request):
    if is_request_authenticated(request):
        return RedirectResponse(url="/", status_code=303)
    login_path = BASE_DIR / "login.html"
    if not login_path.exists():
        raise HTTPException(status_code=404, detail="login.html no encontrado")
    resp = FileResponse(login_path, media_type="text/html")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp


@app.post("/login")
@app.post("/api/login")
async def login_handler(request: Request):
    user = ""
    pwd = ""
    content_type = (request.headers.get("content-type") or "").lower()
    accept = (request.headers.get("accept") or "").lower()
    is_ajax = (
        "application/json" in content_type
        or "application/json" in accept
        or request.headers.get("x-requested-with", "").lower() == "xmlhttprequest"
    )

    if "application/json" in content_type:
        try:
            body = await request.json()
            user = body.get("username", "")
            pwd = body.get("password", "")
        except Exception:
            pass
    else:
        try:
            form = await request.form()
            user = form.get("username", "")
            pwd = form.get("password", "")
        except Exception:
            try:
                body = await request.json()
                user = body.get("username", "")
                pwd = body.get("password", "")
                is_ajax = True
            except Exception:
                pass

    valid_user = (os.getenv("APP_USER") or "admin").strip()
    valid_pass = os.getenv("APP_PASSWORD") or "PlasticTrade2026!"

    if hmac.compare_digest(str(user).strip(), valid_user) and hmac.compare_digest(str(pwd), valid_pass):
        clean_user = str(user).strip()
        token = create_session_token(clean_user)
        try:
            request.session["just_logged_in"] = True
            request.session["user"] = clean_user
        except Exception:
            pass

        if is_ajax:
            resp = JSONResponse(
                {
                    "ok": True,
                    "success": True,
                    "redirect": "/",
                    "message": "Autenticación exitosa",
                    "user": clean_user,
                },
                status_code=200,
            )
        else:
            resp = RedirectResponse(url="/", status_code=303)

        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            httponly=True,
            max_age=86400 * 7,
            samesite="lax",
            path="/",
        )
        return resp

    if not is_ajax and "text/html" in accept:
        return RedirectResponse(url="/login?error=1", status_code=303)

    return JSONResponse(
        status_code=401,
        content={"ok": False, "success": False, "detail": "Usuario o contraseña incorrectos. Verifica tus credenciales."},
    )


@app.get("/logout")
@app.post("/logout")
@app.get("/api/logout")
@app.post("/api/logout")
async def logout_handler(request: Request):
    try:
        request.session.clear()
    except Exception:
        pass
    accept = (request.headers.get("accept") or "").lower()
    if "text/html" in accept or request.method == "GET":
        resp = RedirectResponse(url="/login", status_code=303)
    else:
        resp = JSONResponse({"ok": True, "success": True, "message": "Sesión cerrada exitosamente"})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/", httponly=True, samesite="lax")
    return resp


# ==========================================
# ENDPOINTS DE CARGA EXCEL (ENTRADAS Y SALIDAS)
# ==========================================
@app.post("/api/upload/entradas")
async def upload_entradas(
    file: UploadFile = File(...),
    demo: bool = Form(False),
):
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="El archivo debe ser formato Excel (.xlsx).")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="El archivo recibido está vacío.")

    try:
        parsed = parse_entradas_excel(content, filename=file.filename)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error leyendo Excel de Entradas: {str(e)}")

    save_res = storage.insert_deduplicated("entradas_ambientales", parsed["records"], demo=demo)
    insertados = save_res["insertados"]
    duplicados_omitidos = save_res["duplicados_omitidos"]
    descartados_regla = parsed["descartadas"]
    mensaje = f"Carga completada: {insertados} registros nuevos guardados, {duplicados_omitidos} duplicados omitidos"
    return {
        "success": True,
        "tipo": "entradas",
        "archivo": file.filename,
        "hoja": parsed["hoja"],
        "total_leidas": parsed["total_leidas"],
        "validas": parsed["validas"],
        "insertados": insertados,
        "duplicados_omitidos": duplicados_omitidos,
        "descartados_regla": descartados_regla,
        "descartadas": descartados_regla,
        "guardadas": insertados,
        "mensaje": mensaje,
        "storage": save_res["storage"],
        "demo": demo,
    }



@app.post("/api/upload/salidas")
async def upload_salidas(
    file: UploadFile = File(...),
    demo: bool = Form(False),
):
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="El archivo debe ser formato Excel (.xlsx).")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="El archivo recibido está vacío.")

    try:
        parsed = parse_salidas_excel(content, filename=file.filename)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error leyendo Excel de Salidas: {str(e)}")

    save_res = storage.insert_deduplicated("salidas_ambientales", parsed["records"], demo=demo)
    insertados = save_res["insertados"]
    duplicados_omitidos = save_res["duplicados_omitidos"]
    descartados_regla = parsed["descartadas"]
    mensaje = (
        f"Carga completada: {insertados} registros nuevos guardados, "
        f"{duplicados_omitidos} duplicados omitidos"
        + (f", {descartados_regla} descartados por regla" if descartados_regla else "")
    )
    return {
        "success": True,
        "tipo": "salidas",
        "archivo": file.filename,
        "hoja": parsed["hoja"],
        "total_leidas": parsed["total_leidas"],
        "validas": parsed["validas"],
        "insertados": insertados,
        "duplicados_omitidos": duplicados_omitidos,
        "descartados_regla": descartados_regla,
        "descartadas": descartados_regla,
        "descartadas_pz": parsed["descartadas_pz"],
        "descartadas_especificacion": parsed["descartadas_especificacion"],
        "guardadas": insertados,
        "mensaje": mensaje,
        "storage": save_res["storage"],
        "demo": demo,
    }


# ==========================================
# CORRECCIÓN MASIVA (PREVIEW + APLICAR)
# ==========================================
CORRECCION_TOLERANCIA = 0.001

ENTRADAS_DIFF_FIELDS = [
    ("cantidad", "Cantidad (kg)"),
    ("co2_sin_emitir_ec", "CO2e Sin Emitir (kg)"),
    ("arboles_sin_talar_cono", "Árboles Sin Talar"),
    ("energia_kwh_cono", "Energía (kW/hr)"),
    ("agua_litros_cono", "Agua (L)"),
    ("combustible_litros_cono", "Combustible (L)"),
]

SALIDAS_DIFF_FIELDS = [
    ("peso_unitario_kg", "Peso Unit. (kg)"),
    ("piezas", "Piezas (PZ)"),
    ("total_kg", "Total (kg)"),
    ("ton_co2_ec", "CO2EC (tCO2e)"),
    ("ton_co2_sec", "CO2sEC (tCO2e)"),
    ("ton_co2_sin_emitir", "CO2e Sin Emitir (tCO2e)"),
]


def _norm_upper_trim(val: Any) -> str:
    """Normaliza llaves de búsqueda equivalente a UPPER(TRIM(...)) sin acentos."""
    if val is None:
        return ""
    s = re.sub(r"\s+", " ", str(val).strip())
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return s.upper()


def _calcular_co2_respaldo_entrada(residuo: str, cantidad_kg: float) -> Tuple[float, bool]:
    """
    Cálculo automático de respaldo para `co2_sin_emitir_ec` (almacenado en kg CO2e)
    cuando la celda viene vacía o en 0 en el Excel corregido.
      - Playo: cantidad * 3.5 kg CO2e (equiv. (cantidad/1000) * 3.5 tCO2e)
      - Cono: cantidad * 1.198 kg CO2e (equiv. (cantidad*1.198)/1000 tCO2e)
      - Cartón: cantidad * 0.852 kg CO2e
    """
    if cantidad_kg <= 0:
        return 0.0, False
    res_up = _norm_upper_trim(residuo)
    if "PLAYO" in res_up:
        return round(cantidad_kg * 3.5, 6), True
    if "CONO" in res_up:
        return round(cantidad_kg * 1.198, 6), True
    if "CARTON" in res_up:
        return round(cantidad_kg * 0.852, 6), True
    return 0.0, False


def _key_entrada_cm(rec: Dict[str, Any]) -> Tuple[str, int, str, str]:
    return (
        _norm_upper_trim(rec.get("sitio")),
        int(rec.get("anio") or 0),
        _norm_upper_trim(normalizar_mes(rec.get("mes"))),
        _norm_upper_trim(rec.get("residuo")),
    )


def _key_salida_cm_primary(rec: Dict[str, Any]) -> Tuple[str, str, str, str]:
    fecha = rec.get("fecha_entrega") if rec.get("fecha_entrega") is not None else rec.get("fecha")
    cliente = rec.get("sitio_cliente") if rec.get("sitio_cliente") is not None else rec.get("cliente")
    oc = rec.get("orden_compra") or ""
    spec = rec.get("especificacion_raw") if rec.get("especificacion_raw") is not None else rec.get("especificacion")
    return (
        _norm_upper_trim(fecha),
        _norm_upper_trim(cliente),
        _norm_upper_trim(oc),
        _norm_upper_trim(spec),
    )


def _key_salida_cm_fallback(rec: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
    oc = _norm_upper_trim(rec.get("orden_compra") or "")
    if not oc:
        return None
    fecha = rec.get("fecha_entrega") if rec.get("fecha_entrega") is not None else rec.get("fecha")
    cliente = rec.get("sitio_cliente") if rec.get("sitio_cliente") is not None else rec.get("cliente")
    return (
        _norm_upper_trim(fecha),
        _norm_upper_trim(cliente),
        oc,
    )


def _diff_numeric_fields(
    db_row: Dict[str, Any],
    excel_row: Dict[str, Any],
    field_specs: List[Tuple[str, str]],
    extra_text_fields: Optional[List[str]] = None,
) -> List[str]:
    changed: List[str] = []
    for field_name, _ in field_specs:
        v_db = float(db_row.get(field_name) or 0.0)
        v_ex = float(excel_row.get(field_name) or 0.0)
        if abs(v_ex - v_db) > CORRECCION_TOLERANCIA:
            changed.append(field_name)
    for t_field in (extra_text_fields or []):
        if _norm_upper_trim(db_row.get(t_field)) != _norm_upper_trim(excel_row.get(t_field)):
            changed.append(t_field)
    return changed


@app.post("/api/correccion-masiva/preview")
async def correccion_masiva_preview(
    tipo: str = Form(...),
    file: UploadFile = File(...),
    demo: bool = Form(False),
):
    tipo_clean = (tipo or "").strip().lower()
    if tipo_clean not in {"entradas", "salidas"}:
        raise HTTPException(status_code=400, detail="El tipo debe ser 'entradas' o 'salidas'.")
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="El archivo debe ser formato Excel (.xlsx).")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="El archivo recibido está vacío.")

    table_name = "entradas_ambientales" if tipo_clean == "entradas" else "salidas_ambientales"

    try:
        if tipo_clean == "entradas":
            parsed = parse_entradas_excel(content, filename=file.filename)
        else:
            parsed = parse_salidas_excel(content, filename=file.filename)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error leyendo Excel de {tipo_clean}: {str(e)}")

    excel_rows = parsed["records"]
    existing_rows = storage.get_records(table_name, demo=demo)

    cambios: List[Dict[str, Any]] = []
    no_encontrados_muestra: List[Dict[str, Any]] = []
    sin_cambios = 0
    no_encontrados = 0
    matched_db_ids = set()

    if tipo_clean == "entradas":
        db_index: Dict[Tuple[str, int, str, str], List[Dict[str, Any]]] = {}
        for r in existing_rows:
            db_index.setdefault(_key_entrada_cm(r), []).append(r)

        for ex in excel_rows:
            ex_work = dict(ex)
            co2_respaldo = False
            if float(ex_work.get("co2_sin_emitir_ec") or 0.0) <= 0.0 and float(ex_work.get("cantidad") or 0.0) > 0.0:
                calc_co2, used_fallback = _calcular_co2_respaldo_entrada(
                    str(ex_work.get("residuo") or ""),
                    float(ex_work.get("cantidad") or 0.0),
                )
                if used_fallback:
                    ex_work["co2_sin_emitir_ec"] = calc_co2
                    co2_respaldo = True

            key = _key_entrada_cm(ex_work)
            candidates = [r for r in db_index.get(key, []) if int(r.get("id") or -1) not in matched_db_ids]
            if not candidates:
                no_encontrados += 1
                if len(no_encontrados_muestra) < 25:
                    no_encontrados_muestra.append({
                        "sitio": ex_work.get("sitio", ""),
                        "anio": ex_work.get("anio", ""),
                        "mes": ex_work.get("mes", ""),
                        "residuo": ex_work.get("residuo", ""),
                        "cantidad": float(ex_work.get("cantidad") or 0.0),
                    })
                continue

            # Preferir coincidencia idéntica en el bucket para evitar falsos positivos con filas duplicadas
            chosen = None
            chosen_diff: List[str] = []
            for cand in candidates:
                diff = _diff_numeric_fields(cand, ex_work, ENTRADAS_DIFF_FIELDS)
                if not diff:
                    chosen = cand
                    chosen_diff = []
                    break
            if chosen is None:
                chosen = candidates[0]
                chosen_diff = _diff_numeric_fields(chosen, ex_work, ENTRADAS_DIFF_FIELDS)

            matched_db_ids.add(int(chosen.get("id")))
            if not chosen_diff:
                sin_cambios += 1
                continue

            antes = {
                "cantidad": round(float(chosen.get("cantidad") or 0.0), 4),
                "co2_sin_emitir_ec": round(float(chosen.get("co2_sin_emitir_ec") or 0.0), 6),
                "co2_tco2e": round(float(chosen.get("co2_sin_emitir_ec") or 0.0) / 1000.0, 4),
                "arboles_sin_talar_cono": round(float(chosen.get("arboles_sin_talar_cono") or 0.0), 4),
                "energia_kwh_cono": round(float(chosen.get("energia_kwh_cono") or 0.0), 4),
                "agua_litros_cono": round(float(chosen.get("agua_litros_cono") or 0.0), 4),
                "combustible_litros_cono": round(float(chosen.get("combustible_litros_cono") or 0.0), 4),
            }
            despues = {
                "cantidad": round(float(ex_work.get("cantidad") or 0.0), 4),
                "co2_sin_emitir_ec": round(float(ex_work.get("co2_sin_emitir_ec") or 0.0), 6),
                "co2_tco2e": round(float(ex_work.get("co2_sin_emitir_ec") or 0.0) / 1000.0, 4),
                "arboles_sin_talar_cono": round(float(ex_work.get("arboles_sin_talar_cono") or 0.0), 4),
                "energia_kwh_cono": round(float(ex_work.get("energia_kwh_cono") or 0.0), 4),
                "agua_litros_cono": round(float(ex_work.get("agua_litros_cono") or 0.0), 4),
                "combustible_litros_cono": round(float(ex_work.get("combustible_litros_cono") or 0.0), 4),
            }
            cambios.append({
                "id": int(chosen.get("id")),
                "llave": {
                    "sitio": chosen.get("sitio") or ex_work.get("sitio", ""),
                    "anio": int(chosen.get("anio") or ex_work.get("anio") or 0),
                    "mes": chosen.get("mes") or ex_work.get("mes", ""),
                    "residuo": chosen.get("residuo") or ex_work.get("residuo", ""),
                },
                "antes": antes,
                "despues": despues,
                "campos_modificados": chosen_diff,
                "co2_calculado_respaldo": co2_respaldo,
            })
    else:
        db_prim: Dict[Tuple[str, str, str, str], List[Dict[str, Any]]] = {}
        db_fb: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
        for r in existing_rows:
            db_prim.setdefault(_key_salida_cm_primary(r), []).append(r)
            fk = _key_salida_cm_fallback(r)
            if fk is not None:
                db_fb.setdefault(fk, []).append(r)

        for ex in excel_rows:
            pk = _key_salida_cm_primary(ex)
            candidates = [r for r in db_prim.get(pk, []) if int(r.get("id") or -1) not in matched_db_ids]
            used_fallback_key = False
            if not candidates:
                fk = _key_salida_cm_fallback(ex)
                if fk is not None:
                    candidates = [r for r in db_fb.get(fk, []) if int(r.get("id") or -1) not in matched_db_ids]
                    used_fallback_key = bool(candidates)

            if not candidates:
                no_encontrados += 1
                if len(no_encontrados_muestra) < 25:
                    fecha_s = str(ex.get("fecha_entrega") or "")
                    no_encontrados_muestra.append({
                        "sitio": ex.get("sitio_cliente", ""),
                        "anio": fecha_s[:4] if len(fecha_s) >= 4 else "",
                        "mes": ex.get("mes", ""),
                        "residuo": ex.get("especificacion_raw", ""),
                        "orden_compra": ex.get("orden_compra", ""),
                        "total_kg": float(ex.get("total_kg") or 0.0),
                    })
                continue

            extra_txt = ["especificacion_raw"] if used_fallback_key else []
            chosen = None
            chosen_diff = []
            for cand in candidates:
                diff = _diff_numeric_fields(cand, ex, SALIDAS_DIFF_FIELDS, extra_text_fields=extra_txt)
                if not diff:
                    chosen = cand
                    chosen_diff = []
                    break
            if chosen is None:
                chosen = candidates[0]
                chosen_diff = _diff_numeric_fields(chosen, ex, SALIDAS_DIFF_FIELDS, extra_text_fields=extra_txt)

            matched_db_ids.add(int(chosen.get("id")))
            if not chosen_diff:
                sin_cambios += 1
                continue

            fecha_val = str(chosen.get("fecha_entrega") or ex.get("fecha_entrega") or "")
            anio_val = int(fecha_val[:4]) if len(fecha_val) >= 4 and fecha_val[:4].isdigit() else 0
            antes = {
                "especificacion_raw": str(chosen.get("especificacion_raw") or ""),
                "peso_unitario_kg": round(float(chosen.get("peso_unitario_kg") or 0.0), 4),
                "piezas": round(float(chosen.get("piezas") or 0.0), 4),
                "total_kg": round(float(chosen.get("total_kg") or 0.0), 4),
                "ton_co2_ec": round(float(chosen.get("ton_co2_ec") or 0.0), 6),
                "ton_co2_sec": round(float(chosen.get("ton_co2_sec") or 0.0), 6),
                "ton_co2_sin_emitir": round(float(chosen.get("ton_co2_sin_emitir") or 0.0), 6),
            }
            despues = {
                "especificacion_raw": str(ex.get("especificacion_raw") or ""),
                "peso_unitario_kg": round(float(ex.get("peso_unitario_kg") or 0.0), 4),
                "piezas": round(float(ex.get("piezas") or 0.0), 4),
                "total_kg": round(float(ex.get("total_kg") or 0.0), 4),
                "ton_co2_ec": round(float(ex.get("ton_co2_ec") or 0.0), 6),
                "ton_co2_sec": round(float(ex.get("ton_co2_sec") or 0.0), 6),
                "ton_co2_sin_emitir": round(float(ex.get("ton_co2_sin_emitir") or 0.0), 6),
            }
            cambios.append({
                "id": int(chosen.get("id")),
                "llave": {
                    "sitio": chosen.get("sitio_cliente") or ex.get("sitio_cliente", ""),
                    "anio": anio_val,
                    "fecha_entrega": fecha_val,
                    "mes": chosen.get("mes") or ex.get("mes", ""),
                    "residuo": ex.get("especificacion_raw") or chosen.get("especificacion_raw", ""),
                    "orden_compra": chosen.get("orden_compra") or ex.get("orden_compra", ""),
                },
                "antes": antes,
                "despues": despues,
                "campos_modificados": chosen_diff,
                "co2_calculado_respaldo": False,
            })

    return {
        "success": True,
        "tipo": tipo_clean,
        "tabla": table_name,
        "archivo": file.filename,
        "hoja": parsed["hoja"],
        "demo": demo,
        "resumen": {
            "analizados": len(excel_rows),
            "con_cambios": len(cambios),
            "sin_cambios": sin_cambios,
            "no_encontrados": no_encontrados,
        },
        "cambios": cambios,
        "no_encontrados_muestra": no_encontrados_muestra,
    }


class CorreccionAplicarRequest(BaseModel):
    tipo: str
    registros: List[Dict[str, Any]]
    demo: bool = False


@app.post("/api/correccion-masiva/aplicar")
async def correccion_masiva_aplicar(req: CorreccionAplicarRequest):
    tipo_clean = (req.tipo or "").strip().lower()
    if tipo_clean not in {"entradas", "salidas"}:
        raise HTTPException(status_code=400, detail="El tipo debe ser 'entradas' o 'salidas'.")
    if not req.registros:
        raise HTTPException(status_code=400, detail="No se recibieron registros seleccionados para actualizar.")

    table_name = "entradas_ambientales" if tipo_clean == "entradas" else "salidas_ambientales"
    res = storage.update_records(table_name, req.registros, demo=req.demo)
    actualizados = res["actualizados"]
    errores = res["errores"]
    if actualizados == 0 and errores:
        raise HTTPException(
            status_code=400,
            detail=f"No se pudo actualizar ningún registro: {' | '.join(errores[:3])}",
        )
    destino = "Modo Demo" if req.demo else ("Supabase" if res["storage"] == "supabase" else "respaldo local")
    return {
        "success": True,
        "tipo": tipo_clean,
        "tabla": table_name,
        "actualizados": actualizados,
        "errores": errores,
        "storage": res["storage"],
        "demo": req.demo,
        "mensaje": f"✓ {actualizados} registro{'s' if actualizados != 1 else ''} actualizado{'s' if actualizados != 1 else ''} en {destino}",
    }


# ==========================================
# ENDPOINTS DE DASHBOARD, FILTROS Y DEMO
# ==========================================
@app.get("/api/dashboard")
@app.get("/api/metricas")
async def get_dashboard(
    sitio: Optional[str] = Query(None),
    sitios: Optional[List[str]] = Query(None),
    mes: Optional[str] = Query(None),
    residuo: Optional[str] = Query(None),
    demo: bool = Query(False),
):
    return build_dashboard_payload(sitio=sitio, sitios=sitios, mes=mes, residuo=residuo, demo=demo)


@app.post("/api/demo/simular")
async def demo_simular():
    counts = storage.load_demo_simulation()
    return {
        "success": True,
        "message": "Datos de simulación cargados en memoria (Modo Demo).",
        "counts": counts,
    }


@app.post("/api/demo/clear")
async def demo_clear():
    storage.clear_demo()
    return {"success": True, "message": "Memoria de Modo Demo vaciada."}


# ==========================================
# ENDPOINTS DE BASE DE DATOS (AUDITORÍA Y CRUD)
# ==========================================
@app.get("/api/registros/entradas")
@app.get("/api/historico")
async def list_entradas(
    q: Optional[str] = Query(None),
    demo: bool = Query(False),
    limit: int = Query(500, ge=1, le=5000),
):
    rows = storage.get_records("entradas_ambientales", demo=demo)
    if q:
        qn = _norm_cmp(q)
        rows = [
            r for r in rows
            if qn in _norm_cmp(r.get("sitio"))
            or qn in _norm_cmp(r.get("residuo"))
            or qn in _norm_cmp(r.get("mes"))
            or qn in _norm_cmp(str(r.get("anio") or ""))
        ]
    rows_sorted = sorted(rows, key=lambda r: int(r.get("id") or 0), reverse=True)
    return {
        "total": len(rows_sorted),
        "registros": rows_sorted[:limit],
        "supabase_ready": storage.supabase_tables_ready["entradas_ambientales"],
        "demo": demo,
    }


@app.get("/api/registros/salidas")
async def list_salidas(
    q: Optional[str] = Query(None),
    demo: bool = Query(False),
    limit: int = Query(500, ge=1, le=5000),
):
    rows = storage.get_records("salidas_ambientales", demo=demo)
    if q:
        qn = _norm_cmp(q)
        rows = [
            r for r in rows
            if qn in _norm_cmp(_sal_cliente(r))
            or qn in _norm_cmp(_sal_spec(r))
            or qn in _norm_cmp(r.get("orden_compra"))
            or qn in _norm_cmp(r.get("mes"))
            or qn in _norm_cmp(_sal_fecha(r))
        ]
    rows_sorted = sorted(rows, key=lambda r: int(r.get("id") or 0), reverse=True)
    return {
        "total": len(rows_sorted),
        "registros": rows_sorted[:limit],
        "supabase_ready": storage.supabase_tables_ready["salidas_ambientales"],
        "demo": demo,
    }


@app.delete("/api/registros/entradas/{record_id}")
async def delete_entrada(record_id: int, demo: bool = Query(False)):
    ok = storage.delete_record("entradas_ambientales", record_id, demo=demo)
    if not ok:
        raise HTTPException(status_code=404, detail="Registro de entrada no encontrado.")
    return {"success": True, "deleted_id": record_id}


@app.delete("/api/registros/salidas/{record_id}")
async def delete_salida(record_id: int, demo: bool = Query(False)):
    ok = storage.delete_record("salidas_ambientales", record_id, demo=demo)
    if not ok:
        raise HTTPException(status_code=404, detail="Registro de salida no encontrado.")
    return {"success": True, "deleted_id": record_id}


@app.delete("/api/registros/{tabla}/limpiar")
async def clear_registros_tabla(tabla: str, demo: bool = Query(False)):
    table_map = {
        "entradas": "entradas_ambientales",
        "salidas": "salidas_ambientales",
    }
    if tabla not in table_map:
        raise HTTPException(status_code=400, detail="Tabla no válida. Use 'entradas' o 'salidas'.")
    storage.clear_table(table_map[tabla], demo=demo)
    return {"success": True, "tabla": table_map[tabla], "demo": demo}


@app.get("/api/schema-sql")
async def get_schema_sql():
    sql_path = BASE_DIR / "supabase_schema_v2.sql"
    sql_text = sql_path.read_text(encoding="utf-8") if sql_path.exists() else ""
    return {"sql": sql_text, "supabase_tables_ready": storage.supabase_tables_ready}


# ==========================================
# GENERADOR DE GRÁFICOS CON IA
# ==========================================
class AIChartRequest(BaseModel):
    prompt: str
    sitio: Optional[str] = None
    sitios: Optional[List[str]] = None
    mes: Optional[str] = None
    residuo: Optional[str] = None
    demo: bool = False


@app.post("/api/ai/chart")
async def ai_chart_endpoint(req: AIChartRequest):
    if not req.prompt or not req.prompt.strip():
        raise HTTPException(status_code=400, detail="Escribe una solicitud en lenguaje natural para generar el gráfico.")
    result = generar_grafico_ia(
        prompt=req.prompt.strip(),
        sitio=req.sitio,
        sitios=req.sitios,
        mes=req.mes,
        residuo=req.residuo,
        demo=req.demo,
    )
    return {"success": True, "chart": result}


# ==========================================
# REPORTE EJECUTIVO PDF
# ==========================================
class PdfReportRequest(BaseModel):
    sitio: Optional[str] = None
    sitios: Optional[List[str]] = None
    mes: Optional[str] = None
    residuo: Optional[str] = None
    demo: bool = False
    charts: Optional[Dict[str, str]] = None


@app.post("/api/reporte/pdf")
async def reporte_pdf_endpoint(req: PdfReportRequest):
    sitios_sel = _parse_sitios_filter(sitio=req.sitio, sitios=req.sitios)
    dashboard_data = build_dashboard_payload(
        sitio=req.sitio,
        sitios=req.sitios,
        mes=req.mes,
        residuo=req.residuo,
        demo=req.demo,
    )
    sitio_label = ", ".join(sitios_sel) if sitios_sel else "Todos los Sitios / Clientes"
    filtros = {
        "sitio": sitio_label,
        "mes": req.mes or "Todos los Meses",
        "residuo": req.residuo or "Todos los Residuos",
    }
    pdf_bytes = generar_pdf_ejecutivo(
        dashboard_data=dashboard_data,
        filtros=filtros,
        chart_images=req.charts or {},
        logo_path=BASE_DIR / "Logo.png",
        modo_demo=req.demo,
    )
    fecha_str = datetime.date.today().strftime("%Y%m%d")
    filename = f"Reporte_Ambiental_PlasticTrade_{fecha_str}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("app:app", host="0.0.0.0", port=port, reload=False)
