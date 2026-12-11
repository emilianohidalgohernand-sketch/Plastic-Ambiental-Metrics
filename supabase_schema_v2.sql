-- =====================================================================
-- PLASTIC TRADE • Smart Packaging | Portal Ambiental v2
-- Esquema SQL para Supabase (PostgreSQL) con restricciones anti-duplicados
-- =====================================================================

CREATE TABLE IF NOT EXISTS public.entradas_ambientales (
    id BIGSERIAL PRIMARY KEY,
    sitio TEXT NOT NULL,
    anio INTEGER NOT NULL,
    residuo TEXT NOT NULL,
    mes TEXT NOT NULL,
    cantidad NUMERIC DEFAULT 0,
    co2_sin_emitir_ec NUMERIC DEFAULT 0,
    arboles_sin_talar_cono NUMERIC DEFAULT 0,
    energia_kwh_cono NUMERIC DEFAULT 0,
    agua_litros_cono NUMERIC DEFAULT 0,
    combustible_litros_cono NUMERIC DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    CONSTRAINT uq_entradas_ambientales UNIQUE (sitio, anio, residuo, mes, cantidad)
);

CREATE TABLE IF NOT EXISTS public.salidas_ambientales (
    id BIGSERIAL PRIMARY KEY,
    fecha_entrega TEXT DEFAULT '',
    mes TEXT NOT NULL,
    sitio_cliente TEXT NOT NULL,
    orden_compra TEXT DEFAULT '',
    especificacion_raw TEXT NOT NULL,
    peso_unitario_kg NUMERIC DEFAULT 0,
    piezas NUMERIC DEFAULT 0,
    total_kg NUMERIC DEFAULT 0,
    ton_co2_ec NUMERIC DEFAULT 0,
    ton_co2_sec NUMERIC DEFAULT 0,
    ton_co2_sin_emitir NUMERIC DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    CONSTRAINT uq_salidas_ambientales UNIQUE (fecha_entrega, sitio_cliente, orden_compra, especificacion_raw, piezas)
);

CREATE INDEX IF NOT EXISTS idx_entradas_sitio ON public.entradas_ambientales (sitio);
CREATE INDEX IF NOT EXISTS idx_entradas_mes ON public.entradas_ambientales (mes);
CREATE INDEX IF NOT EXISTS idx_entradas_residuo ON public.entradas_ambientales (residuo);

CREATE INDEX IF NOT EXISTS idx_salidas_cliente ON public.salidas_ambientales (sitio_cliente);
CREATE INDEX IF NOT EXISTS idx_salidas_mes ON public.salidas_ambientales (mes);
