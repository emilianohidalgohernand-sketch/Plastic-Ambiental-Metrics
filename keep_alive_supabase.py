#!/usr/bin/env python3
"""
Script Keep-Alive para Supabase - Plastic Trade
==============================================
Evita que el proyecto de Supabase entre en pausa por inactividad.
Ejecuta un ciclo completo de inserción y eliminación de un registro temporal
identificado como 'KEEP_ALIVE_PING' en `entradas_ambientales` (con fallback
automático a `registros_residuos` si fuera necesario).
"""

import os
import sys
import time
import datetime
from dotenv import load_dotenv
from supabase import create_client, ClientOptions


def main():
    load_dotenv()

    supabase_url = (os.getenv("SUPABASE_URL") or "").strip().strip('"').strip("'")
    supabase_key = (
        os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or os.getenv("SUPABASE_KEY")
        or os.getenv("SUPABASE_PUBLISHABLE_KEY")
        or ""
    ).strip().strip('"').strip("'")

    if not supabase_url or not supabase_key:
        print("[ERROR] Credenciales de Supabase no definidas en variables de entorno.")
        print("Asegúrate de configurar SUPABASE_URL y SUPABASE_SERVICE_ROLE_KEY (o SUPABASE_KEY).")
        sys.exit(1)

    print(f"[{datetime.datetime.now().isoformat()}] Conectando a Supabase...")

    try:
        supabase = create_client(
            supabase_url,
            supabase_key,
            options=ClientOptions(postgrest_client_timeout=15),
        )
    except Exception as e:
        print(f"[ERROR] Falló la creación del cliente Supabase: {e}")
        sys.exit(1)

    timestamp_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    ping_tag = f"KEEP_ALIVE_PING_{timestamp_str}"
    today = datetime.date.today().isoformat()

    # 1. Ciclo principal en `entradas_ambientales`
    try:
        ping_v2 = {
            "sitio": ping_tag,
            "anio": datetime.date.today().year,
            "residuo": "KEEP_ALIVE_PING",
            "mes": "Enero",
            "cantidad": 0,
            "co2_sin_emitir_ec": 0,
            "arboles_sin_talar_cono": 0,
            "energia_kwh_cono": 0,
            "agua_litros_cono": 0,
            "combustible_litros_cono": 0,
        }
        print(f"[ESCRITURA] Insertando ping en entradas_ambientales: {ping_tag}...")
        res = supabase.table("entradas_ambientales").insert(ping_v2).execute()
        inserted_id = res.data[0]["id"] if res.data and "id" in res.data[0] else None
        print(f"[OK] Inserción exitosa en entradas_ambientales (id={inserted_id}).")

        time.sleep(0.5)

        print("[LIMPIEZA] Eliminando ping de entradas_ambientales...")
        if inserted_id is not None:
            supabase.table("entradas_ambientales").delete().eq("id", inserted_id).execute()
        else:
            supabase.table("entradas_ambientales").delete().eq("sitio", ping_tag).execute()
        print("[OK] Registro KEEP_ALIVE_PING eliminado correctamente.")
        print(f"[{datetime.datetime.now().isoformat()}] [ÉXITO] Ciclo de keep-alive (escritura y borrado) completado en Supabase.")
        sys.exit(0)
    except Exception as e_v2:
        print(f"[AVISO] No se pudo usar entradas_ambientales ({e_v2}); intentando fallback en registros_residuos...")

    # 2. Fallback compatible con tablas v1 (`archivos_subidos` + `registros_residuos`)
    ping_hash = f"keep_alive_{timestamp_str}"
    archivo_record = {
        "hash_sha256": ping_hash,
        "nombre": "KEEP_ALIVE_PING.xlsx",
        "modulo": "Keep-Alive Automation",
        "tipo_operacion": "SISTEMA",
        "fecha": today,
        "total_registros": 1,
    }
    ping_record = {
        "clave_duplicado": ping_tag,
        "tipo_operacion": "SISTEMA",
        "fecha": today,
        "sitio": "KEEP_ALIVE_PING",
        "tipo_residuo": "Playo",
        "kg": 0.0,
        "pz": 0.0,
        "tarimas": 0.0,
        "archivo_hash": ping_hash,
    }

    try:
        print(f"[ESCRITURA] Insertando ping en archivos_subidos y registros_residuos: {ping_tag}...")
        supabase.table("archivos_subidos").insert(archivo_record).execute()
        supabase.table("registros_residuos").insert(ping_record).execute()
        print("[OK] Inserción exitosa.")

        time.sleep(0.5)

        print("[LIMPIEZA] Eliminando registro ping...")
        supabase.table("registros_residuos").delete().eq("clave_duplicado", ping_tag).execute()
        supabase.table("archivos_subidos").delete().eq("hash_sha256", ping_hash).execute()
        print("[OK] Eliminación exitosa.")
        print(f"[{datetime.datetime.now().isoformat()}] [ÉXITO] Ciclo de keep-alive (escritura y borrado) completado en Supabase.")
        sys.exit(0)
    except Exception as e:
        print(f"[ERROR] Error durante el ciclo de keep-alive en Supabase: {e}")
        try:
            supabase.table("registros_residuos").delete().eq("clave_duplicado", ping_tag).execute()
            supabase.table("archivos_subidos").delete().eq("hash_sha256", ping_hash).execute()
        except Exception:
            pass
        sys.exit(1)


if __name__ == "__main__":
    main()
