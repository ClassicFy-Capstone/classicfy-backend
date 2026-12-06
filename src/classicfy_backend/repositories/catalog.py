import re

from classicfy_backend.config import Settings
from classicfy_backend.db import read_connection
from classicfy_backend.performance_features import FEATURE_SELECT, with_features


def escape_like(value: str) -> str:
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def escape_regex(value: str) -> str:
    """Literal text for a PostgreSQL regular expression: every non-alphanumeric is escaped."""
    return "".join(char if char.isalnum() else "\\" + char for char in value)


# Catalogue numbers whose "." and spaces vary in titles (K.331, K. 331; Op.27, Op. 27; BWV 846,
# BWV846). Only a listed symbol that follows the start or a non-letter and comes right before a
# digit is rewritten, always to "symbol." (K.331, Op.27, BWV.846); all other text stays as it is.
CATALOG_SYMBOLS = ("Op", "BWV", "K", "D", "L", "M", "S")
_CATALOG_NUMBER = re.compile(r"(?<![^\W\d_])(" + "|".join(CATALOG_SYMBOLS) + r")\.?\s*(?=[0-9])", re.IGNORECASE)
NORMALIZED_TITLE = (
    "regexp_replace(c.\"title\", '(^|[^[:alpha:]])(" + "|".join(CATALOG_SYMBOLS) +
    r")\.?[[:space:]]*([0-9])', '\1\2.\3', 'gi')"
)


def catalog_number_pattern(q: str) -> str | None:
    """Regex for [q] against NORMALIZED_TITLE when [q] holds a catalogue number, else None.

    The text is matched literally with the numbers normalized; a number at the start has to begin
    a word and a number at the end may not run on into more digits ("Op 2" never finds Op. 27).
    """
    normalized = _CATALOG_NUMBER.sub(lambda m: m.group(1) + ".", q)
    numbers = list(_CATALOG_NUMBER.finditer(q))
    if not numbers:
        return None
    pattern = escape_regex(normalized)
    if numbers[0].start() == 0:
        pattern = "(^|[^[:alpha:]])" + pattern
    if re.search(r"(?<![^\W\d_])(" + "|".join(CATALOG_SYMBOLS) + r")\.[0-9]+$", normalized, re.IGNORECASE):
        pattern += "([^0-9]|$)"
    return pattern


COMPOSITION_COLUMNS = '''
    c."compositionID", c."title", c."composerID", composer."name" AS "composerName",
    c."eraGroup", (SELECT count(*) FROM public.performance p
                   WHERE p."compositionID" = c."compositionID") AS "performanceCount"
'''

# The Android app's composerDisplayName() (ui/display/WorkDisplayTitle.kt); names not listed
# keep the full name. Used only to order search results.
COMPOSER_DISPLAY_NAMES = {
    "Alexander Scriabin": "Scriabin",
    "Claude Debussy": "Debussy",
    "Edvard Grieg": "Grieg",
    "Franz Joseph Haydn": "Haydn",
    "Franz Liszt": "Liszt",
    "Franz Schubert": "Schubert",
    "Frédéric Chopin": "Chopin",
    "Johann Sebastian Bach": "Bach",
    "Johannes Brahms": "Brahms",
    "Ludwig van Beethoven": "Beethoven",
    "Maurice Ravel": "Ravel",
    "Modest Mussorgsky": "Mussorgsky",
    "Pyotr Ilyich Tchaikovsky": "Tchaikovsky",
    "Robert Schumann": "Schumann",
    "Sergei Rachmaninoff": "Rachmaninoff",
    "Wolfgang Amadeus Mozart": "Mozart",
}

DISPLAY_NAME = 'COALESCE(display."displayName", composer."name")'
# Separators after a composer prefix, as in the app's formatWorkDisplayTitle().
_SEPARATOR = "[：–—:-]"


def _prefix_length(name: str) -> str:
    """Length of [name] when the title starts with it (ignoring case) followed by the end, a
    space or a separator; otherwise 0."""
    return (f'CASE WHEN lower(left(c."title", length({name}))) = lower({name}) AND '
            f'(length(c."title") = length({name}) OR substr(c."title", length({name}) + 1, 1) '
            f"~ '^([[:space:]]|{_SEPARATOR})$') THEN length({name}) ELSE 0 END")


# The title without a leading composer name (full name first, then display name) and the
# separator after it; titles without such a prefix are unchanged.
_FULL_PREFIX = _prefix_length('composer."name"')
_DISPLAY_PREFIX = _prefix_length(DISPLAY_NAME)
WORK_TITLE = (
    f'CASE WHEN ({_FULL_PREFIX}) > 0 THEN regexp_replace(substr(c."title", ({_FULL_PREFIX}) + 1), '
    f"'^[[:space:]]*({_SEPARATOR}[[:space:]]*)?', '') "
    f'WHEN ({_DISPLAY_PREFIX}) > 0 THEN regexp_replace(substr(c."title", ({_DISPLAY_PREFIX}) + 1), '
    f"'^[[:space:]]*({_SEPARATOR}[[:space:]]*)?', '') "
    'ELSE c."title" END'
)

# Search relevance (catalog-api.md): 1 display name, 2 display-name prefix, 3 work title,
# 4 work-title prefix, 5 word start in the full name or original title, 6 any other match.
# Parameters: exact text twice, prefix pattern twice, word regex twice.
RELEVANCE = (
    f'CASE WHEN lower({DISPLAY_NAME}) = lower(%s) THEN 1 '
    f"WHEN {DISPLAY_NAME} ILIKE %s ESCAPE '!' THEN 2 "
    f'WHEN lower({WORK_TITLE}) = lower(%s) THEN 3 '
    f"WHEN {WORK_TITLE} ILIKE %s ESCAPE '!' THEN 4 "
    'WHEN composer."name" ~* %s OR c."title" ~* %s THEN 5 '
    'ELSE 6 END'
)
# Ties use the database's default collation, so accented titles (Étude) sort beside their
# unaccented spellings (Etude).
SEARCH_ORDER = f'{RELEVANCE}, lower({DISPLAY_NAME}), lower({WORK_TITLE}), c."compositionID"'


class CatalogRepository:
    def __init__(self, settings: Settings):
        self.settings = settings

    def list_compositions(self, q: str, era_group: str | None, limit: int, offset: int) -> dict:
        filters = [
            'EXISTS (SELECT 1 FROM public.performance p WHERE p."compositionID" = c."compositionID")'
        ]
        parameters: list[str] = []
        if q:
            pattern = f"%{escape_like(q)}%"
            numbers = catalog_number_pattern(q)
            # The plain substring match stays; a catalogue number in q also matches its other
            # spellings. Count and rows share this filter.
            filters.append("""(c."title" ILIKE %s ESCAPE '!' OR composer."name" ILIKE %s ESCAPE '!'"""
                           + (f" OR {NORMALIZED_TITLE} ~* %s" if numbers else "") + ")")
            parameters.extend((pattern, pattern, *([numbers] if numbers else [])))
        if era_group is not None:
            filters.append('c."eraGroup" = %s')
            parameters.append(era_group)
        joined = (' FROM public.composition c JOIN public.composer composer '
                  'ON composer."composerID" = c."composerID"')
        where = ' WHERE ' + ' AND '.join(filters)
        with read_connection(self.settings) as connection:
            total = connection.execute('SELECT count(*)' + joined + where, parameters).fetchone()["count"]
            if q:
                # Same rows as the count; only the order changes. The display-name table is
                # joined here alone (one row per full name, so no row is added or removed).
                names = ', '.join(['(%s, %s)'] * len(COMPOSER_DISPLAY_NAMES))
                display = (f' LEFT JOIN (VALUES {names}) AS display("fullName", "displayName")'
                           ' ON display."fullName" = composer."name"')
                prefix = f"{escape_like(q)}%"
                word = f"(^|[^[:alnum:]]){escape_regex(q)}"
                rows = connection.execute(
                    'SELECT ' + COMPOSITION_COLUMNS + joined + display + where +
                    ' ORDER BY ' + SEARCH_ORDER + ' LIMIT %s OFFSET %s',
                    (*[value for pair in COMPOSER_DISPLAY_NAMES.items() for value in pair],
                     *parameters, q, prefix, q, prefix, word, word, limit, offset),
                ).fetchall()
            else:
                rows = connection.execute(
                    'SELECT ' + COMPOSITION_COLUMNS + joined + where +
                    ' ORDER BY composer."name" ASC NULLS LAST, c."title" ASC NULLS LAST, '
                    'c."compositionID" ASC LIMIT %s OFFSET %s',
                    (*parameters, limit, offset),
                ).fetchall()
        return {"items": rows, "total": total, "limit": limit, "offset": offset}

    def get_composition(self, composition_id: str) -> dict | None:
        with read_connection(self.settings) as connection:
            return connection.execute(
                'SELECT ' + COMPOSITION_COLUMNS +
                ' FROM public.composition c JOIN public.composer composer '
                'ON composer."composerID" = c."composerID" WHERE c."compositionID" = %s',
                (composition_id,),
            ).fetchone()

    def list_performances(self, composition_id: str) -> dict | None:
        with read_connection(self.settings) as connection:
            exists = connection.execute(
                'SELECT 1 FROM public.composition WHERE "compositionID" = %s',
                (composition_id,),
            ).fetchone()
            if exists is None:
                return None
            rows = connection.execute(
                f'''SELECT p."performanceID", p."artistID", a."name" AS "artistName",
                          p."albumName", p."eraGroup", p."youtubeVideoID",
                          p."clipStartSeconds", p."clipEndSeconds", p."fullDurationSeconds",
                          {FEATURE_SELECT}
                   FROM public.performance p JOIN public.artist a
                     ON a."artistID" = p."artistID"
                   WHERE p."compositionID" = %s
                   ORDER BY a."name" ASC NULLS LAST, p."performanceID" ASC''',
                (composition_id,),
            ).fetchall()
        items = [with_features(row) for row in rows]
        return {"compositionID": composition_id, "items": items, "total": len(items)}

    def get_performance(self, performance_id: str) -> dict | None:
        with read_connection(self.settings) as connection:
            row = connection.execute(
                f'''SELECT p."performanceID", p."sourcePerformanceID", p."compositionID",
                          c."title" AS "compositionTitle", c."composerID",
                          composer."name" AS "composerName", p."artistID",
                          a."name" AS "artistName", p."eraGroup", p."albumName",
                          p."youtubeVideoID", p."clipStartSeconds", p."clipEndSeconds",
                          p."fullDurationSeconds", p."relativeBinary", p."relativeValue",
                          {FEATURE_SELECT}
                   FROM public.performance p
                   JOIN public.composition c ON c."compositionID" = p."compositionID"
                   JOIN public.composer composer ON composer."composerID" = c."composerID"
                   JOIN public.artist a ON a."artistID" = p."artistID"
                   WHERE p."performanceID" = %s''',
                (performance_id,),
            ).fetchone()
        return None if row is None else with_features(row)
