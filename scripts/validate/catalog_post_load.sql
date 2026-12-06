-- Read-only checks after a separately authorized catalog import.
-- All four catalog tables must have been empty before that import.
SELECT 'composer' AS table_name, count(*) AS actual_count, 16 AS expected_count
FROM public.composer
UNION ALL
SELECT 'artist', count(*), 49 FROM public.artist
UNION ALL
SELECT 'composition', count(*), 479 FROM public.composition
UNION ALL
SELECT 'performance', count(*), 4120 FROM public.performance;

-- Every count below should be zero. FK constraints also protect these links.
SELECT
    (SELECT count(*) FROM public.composition c
     LEFT JOIN public.composer p ON p."composerID" = c."composerID"
     WHERE p."composerID" IS NULL) AS missing_composer,
    (SELECT count(*) FROM public.performance p
     LEFT JOIN public.composition c ON c."compositionID" = p."compositionID"
     WHERE c."compositionID" IS NULL) AS missing_composition,
    (SELECT count(*) FROM public.performance p
     LEFT JOIN public.artist a ON a."artistID" = p."artistID"
     WHERE a."artistID" IS NULL) AS missing_artist;

-- The twelve Cold Start IDs (current questions, then previous restore-only questions)
-- should each be present once.
SELECT expected."performanceID", p."performanceID" IS NOT NULL AS present
FROM (VALUES
    ('performance_2686'), ('performance_2689'),
    ('performance_6523'), ('performance_6539'),
    ('performance_1391'), ('performance_1392'),
    ('performance_2075'), ('performance_2077'),
    ('performance_5753'), ('performance_5755'),
    ('performance_206'), ('performance_220')
) AS expected("performanceID")
LEFT JOIN public.performance p USING ("performanceID");

-- youtubeMatchStatus is intentionally not stored in the DB. The offline
-- dry-run report is the evidence for the matched_auto source filter.
