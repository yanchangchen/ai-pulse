-- Migration: Sage conversation scope fidelity (Phase 9.3)
-- Persists the RESOLVED research scope with each thread so loading a saved
-- conversation restores the exact window it was researched under:
--   date_from / date_to  — resolved bounds (date_to is exclusive, +1 day,
--                          matching the UI preset resolution)
--   source_filter        — the source scope (previously not persisted)
-- Additive, nullable columns — existing rows keep NULL (legacy restore).
-- Run in Supabase SQL Editor: SQL Editor > New Query > Paste > Run

ALTER TABLE sage_conversations ADD COLUMN IF NOT EXISTS date_from DATE;
ALTER TABLE sage_conversations ADD COLUMN IF NOT EXISTS date_to DATE;
ALTER TABLE sage_conversations ADD COLUMN IF NOT EXISTS source_filter VARCHAR(255);
