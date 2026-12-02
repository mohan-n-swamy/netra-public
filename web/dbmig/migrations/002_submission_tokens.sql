-- Persist the token counts needed for EXACT GPT-4o cost accounting.
-- Pre-002 the scorer wrote cost_usd=0.0 and dropped prompt/completion tokens, so the
-- dashboard cost read ₹0 despite real spend. Forward: dual_write persists all four
-- token fields + a computed cost. Historical rows keep NULL here (exact recompute
-- impossible — estimate from vision_calls instead).
ALTER TABLE netra.submission ADD COLUMN IF NOT EXISTS prompt_tokens     INTEGER NOT NULL DEFAULT 0;
ALTER TABLE netra.submission ADD COLUMN IF NOT EXISTS completion_tokens INTEGER NOT NULL DEFAULT 0;
