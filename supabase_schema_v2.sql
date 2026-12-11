-- =====================================================================
-- PLASTIC TRADE • Smart Packaging | Portal Ambiental v2
-- Esquema SQL para Supabase (PostgreSQL)
-- Ejecuta este script una sola vez en el SQL Editor de Supabase
-- =====================================================================

CREATE TABLE IF NOT EXISTS public.entradas_ambientales (
    id BIGSERIAL PRIMARY KEY,
    sitio TEXT NOT NULL,
    anio INTEGER,
    residuo TEXT NOT NULL,
    mes TEXT NOT NULL,
    cantidad DOUBLE PRECISION DEFAULT 0,
    co2_ec DOUBLE PRECISION DEFAULT 0,
    arboles DOUBLE PRECISION DEFAULT 0,
    energia_kw DOUBLE PRECISION DEFAULT 0,
    agua_l DOUBLE PRECISION DEFAULT 0,
    combustible_l DOUBLE PRECISION DEFAULT 0,
    archivo_origen TEXT,
    clave_unica TEXT UNIQUE,
    creado_en TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.salidas_ambientales (
    id BIGSERIAL PRIMARY KEY,
    fecha TEXT,
    anio INTEGER,
    mes TEXT NOT NULL,
    cliente TEXT NOT NULL,
    especificacion TEXT,
    peso_unitario_kg DOUBLE PRECISION DEFAULT 0,
    piezas DOUBLE PRECISION DEFAULT 0,
    total_kg DOUBLE PRECISION DEFAULT 0,
    ton_co2_ec DOUBLE PRECISION DEFAULT 0,
    ton_co2_sec DOUBLE PRECISION DEFAULT 0,
    ton_co2_sin_emitir DOUBLE PRECISION DEFAULT 0,
    archivo_origen TEXT,
    clave_unica TEXT UNIQUE,
    creado_en TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_entradas_sitio ON public.entradas_ambientales (sitio);
CREATE INDEX IF NOT EXISTS idx_entradas_mes ON public.entradas_ambientales (mes);
CREATE INDEX IF NOT EXISTS idx_entradas_residuo ON public.entradas_ambientales (residuo);

CREATE INDEX IF NOT EXISTS idx_salidas_cliente ON public.salidas_ambientales (cliente);
CREATE INDEX IF NOT EXISTS idx_salidas_mes ON public.salidas_ambientales (mes);
