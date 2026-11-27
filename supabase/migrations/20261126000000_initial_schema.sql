-- ClassicFy initial schema, based on the final ERD in docs/reference.
-- The pgvector extension is expected to exist in the extensions schema.
-- Load only youtubeMatchStatus = 'matched_auto' rows into performance;
-- that source-only status is intentionally not a database column.

CREATE TABLE public.composer (
    "composerID" text PRIMARY KEY,
    "name" text
);

CREATE TABLE public.artist (
    "artistID" text PRIMARY KEY,
    "name" text
);

CREATE TABLE public.composition (
    "compositionID" text PRIMARY KEY,
    "title" text,
    "eraGroup" text,
    "composerID" text NOT NULL REFERENCES public.composer ("composerID"),
    CONSTRAINT composition_era_group_check CHECK (
        "eraGroup" IN ('baroque', 'classical_transition', 'romantic_impressionist')
    )
);

CREATE TABLE public.performance (
    "performanceID" text PRIMARY KEY,
    "sourcePerformanceID" text,
    "clipStartSeconds" numeric(12, 4),
    "clipEndSeconds" numeric(12, 4),
    "fullDurationSeconds" double precision,
    "performanceEmbedding" extensions.vector(64),
    "compositionID" text NOT NULL REFERENCES public.composition ("compositionID"),
    "artistID" text NOT NULL REFERENCES public.artist ("artistID"),
    "eraGroup" text,
    "albumName" text,
    "relativeBinary" smallint[],
    "relativeValue" real[],
    "youtubeVideoID" text,
    CONSTRAINT performance_era_group_check CHECK (
        "eraGroup" IN ('baroque', 'classical_transition', 'romantic_impressionist')
    ),
    CONSTRAINT performance_relative_binary_check CHECK (
        "relativeBinary" IS NULL OR (
            array_ndims("relativeBinary") = 1
            AND cardinality("relativeBinary") = 5
            AND array_position("relativeBinary", NULL::smallint) IS NULL
            AND "relativeBinary" <@ ARRAY[-1, 0, 1]::smallint[]
        )
    ),
    CONSTRAINT performance_relative_value_check CHECK (
        "relativeValue" IS NULL OR (
            array_ndims("relativeValue") = 1
            AND cardinality("relativeValue") = 5
            AND array_position("relativeValue", NULL::real) IS NULL
        )
    )
);

CREATE TABLE public.user_profile (
    "userID" uuid PRIMARY KEY REFERENCES auth.users (id),
    "nickname" text,
    "isEraColdStart" smallint[] NOT NULL DEFAULT ARRAY[0, 0, 0]::smallint[],
    "eraKeyword" text[][],
    "requestVersion" integer NOT NULL DEFAULT 0,
    CONSTRAINT user_profile_cold_start_check CHECK (
        array_ndims("isEraColdStart") = 1
        AND cardinality("isEraColdStart") = 3
        AND array_position("isEraColdStart", NULL::smallint) IS NULL
        AND "isEraColdStart" <@ ARRAY[0, 1]::smallint[]
    ),
    CONSTRAINT user_profile_request_version_check CHECK ("requestVersion" >= 0)
);

CREATE TABLE public.user_like (
    "performanceID" text NOT NULL REFERENCES public.performance ("performanceID"),
    "userID" uuid NOT NULL REFERENCES public.user_profile ("userID"),
    "createdAt" timestamptz DEFAULT now(),
    PRIMARY KEY ("performanceID", "userID")
);

CREATE TABLE public.user_era_embedding (
    "userID" uuid NOT NULL REFERENCES public.user_profile ("userID"),
    "eraGroup" text NOT NULL,
    "embedding" extensions.vector(64),
    "abInitialEmbedding" extensions.vector(64) NOT NULL,
    "updatedAt" timestamptz,
    PRIMARY KEY ("userID", "eraGroup"),
    CONSTRAINT user_era_embedding_era_group_check CHECK (
        "eraGroup" IN ('baroque', 'classical_transition', 'romantic_impressionist')
    )
);

CREATE TABLE public.user_explored_work (
    "userID" uuid NOT NULL REFERENCES public.user_profile ("userID"),
    "compositionID" text NOT NULL REFERENCES public.composition ("compositionID"),
    PRIMARY KEY ("userID", "compositionID")
);

-- Primary keys already index their leading columns. These ordinary indexes
-- support the remaining foreign-key lookups and user_like's owner lookup.
CREATE INDEX composition_composer_id_idx ON public.composition ("composerID");
CREATE INDEX performance_composition_id_idx ON public.performance ("compositionID");
CREATE INDEX performance_artist_id_idx ON public.performance ("artistID");
CREATE INDEX user_like_user_id_idx ON public.user_like ("userID");

ALTER TABLE public.composer ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.artist ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.composition ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.performance ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_profile ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_like ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_era_embedding ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_explored_work ENABLE ROW LEVEL SECURITY;

-- Do not depend on a project's existing default grants. Backend writes use
-- the server-side service_role, which bypasses RLS; never expose its key.
REVOKE ALL ON TABLE
    public.composer, public.artist, public.composition, public.performance,
    public.user_profile, public.user_like, public.user_era_embedding,
    public.user_explored_work
FROM PUBLIC, anon, authenticated;

GRANT SELECT ON TABLE
    public.composer, public.artist, public.composition, public.performance,
    public.user_profile, public.user_like, public.user_era_embedding,
    public.user_explored_work
TO authenticated;

GRANT INSERT ("performanceID", "userID") ON public.user_like TO authenticated;
GRANT DELETE ON public.user_like TO authenticated;
GRANT INSERT ON public.user_explored_work TO authenticated;
GRANT DELETE ON public.user_explored_work TO authenticated;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    public.composer, public.artist, public.composition, public.performance,
    public.user_profile, public.user_like, public.user_era_embedding,
    public.user_explored_work
TO service_role;

CREATE POLICY composer_select_authenticated ON public.composer
    FOR SELECT TO authenticated USING (true);
CREATE POLICY artist_select_authenticated ON public.artist
    FOR SELECT TO authenticated USING (true);
CREATE POLICY composition_select_authenticated ON public.composition
    FOR SELECT TO authenticated USING (true);
CREATE POLICY performance_select_authenticated ON public.performance
    FOR SELECT TO authenticated USING (true);

CREATE POLICY user_profile_select_own ON public.user_profile
    FOR SELECT TO authenticated
    USING ((SELECT auth.uid()) = "userID");

CREATE POLICY user_like_select_own ON public.user_like
    FOR SELECT TO authenticated
    USING ((SELECT auth.uid()) = "userID");
CREATE POLICY user_like_insert_own ON public.user_like
    FOR INSERT TO authenticated
    WITH CHECK ((SELECT auth.uid()) = "userID");
CREATE POLICY user_like_delete_own ON public.user_like
    FOR DELETE TO authenticated
    USING ((SELECT auth.uid()) = "userID");

CREATE POLICY user_era_embedding_select_own ON public.user_era_embedding
    FOR SELECT TO authenticated
    USING ((SELECT auth.uid()) = "userID");

CREATE POLICY user_explored_work_select_own ON public.user_explored_work
    FOR SELECT TO authenticated
    USING ((SELECT auth.uid()) = "userID");
CREATE POLICY user_explored_work_insert_own ON public.user_explored_work
    FOR INSERT TO authenticated
    WITH CHECK ((SELECT auth.uid()) = "userID");
CREATE POLICY user_explored_work_delete_own ON public.user_explored_work
    FOR DELETE TO authenticated
    USING ((SELECT auth.uid()) = "userID");
