-- Per-performance style features from the final source dataset g_features_clip_relative.csv,
-- loaded from data/import/performance_features.csv (see docs/performance-features.md).
--
-- This migration adds nullable columns only. Existing rows, relativeValue, relativeBinary and
-- performanceEmbedding are untouched; nothing is filled with 0 or placeholder values.
-- Values are loaded afterwards in one transaction (scripts/load/performance_features.py --apply).
-- The five columns stay nullable; no NOT NULL constraint is planned.
--
-- Adding nullable columns without a default does not rewrite the table. NaN and +-Infinity
-- fail the range check because they are not between -1 and 1.

ALTER TABLE public.performance
    ADD COLUMN "featureTempo" double precision,
    ADD COLUMN "featureDynamics" double precision,
    ADD COLUMN "featureRubato" double precision,
    ADD COLUMN "featureArticulation" double precision,
    ADD COLUMN "featurePedaling" double precision,
    ADD CONSTRAINT performance_feature_range_check CHECK (
        "featureTempo" BETWEEN -1 AND 1
        AND "featureDynamics" BETWEEN -1 AND 1
        AND "featureRubato" BETWEEN -1 AND 1
        AND "featureArticulation" BETWEEN -1 AND 1
        AND "featurePedaling" BETWEEN -1 AND 1
    ),
    -- All five are loaded together or not at all.
    ADD CONSTRAINT performance_feature_complete_check CHECK (
        num_nulls("featureTempo", "featureDynamics", "featureRubato",
                  "featureArticulation", "featurePedaling") IN (0, 5)
    );
