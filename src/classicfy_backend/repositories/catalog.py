from classicfy_backend.config import Settings
from classicfy_backend.db import read_connection


def escape_like(value: str) -> str:
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


COMPOSITION_COLUMNS = '''
    c."compositionID", c."title", c."composerID", composer."name" AS "composerName",
    c."eraGroup", (SELECT count(*) FROM public.performance p
                   WHERE p."compositionID" = c."compositionID") AS "performanceCount"
'''


class CatalogRepository:
    def __init__(self, settings: Settings):
        self.settings = settings

    def list_compositions(self, q: str, era_group: str | None, limit: int, offset: int) -> dict:
        filters = [
            'EXISTS (SELECT 1 FROM public.performance p WHERE p."compositionID" = c."compositionID")'
        ]
        parameters: list[str] = []
        if q:
            filters.append('''(c."title" ILIKE %s ESCAPE '!' OR composer."name" ILIKE %s ESCAPE '!')''')
            pattern = f"%{escape_like(q)}%"
            parameters.extend((pattern, pattern))
        if era_group is not None:
            filters.append('c."eraGroup" = %s')
            parameters.append(era_group)
        source = (' FROM public.composition c JOIN public.composer composer '
                  'ON composer."composerID" = c."composerID" WHERE ' + ' AND '.join(filters))
        with read_connection(self.settings) as connection:
            total = connection.execute('SELECT count(*)' + source, parameters).fetchone()["count"]
            rows = connection.execute(
                'SELECT ' + COMPOSITION_COLUMNS + source +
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
                '''SELECT p."performanceID", p."artistID", a."name" AS "artistName",
                          p."albumName", p."eraGroup", p."youtubeVideoID",
                          p."clipStartSeconds", p."clipEndSeconds", p."fullDurationSeconds"
                   FROM public.performance p JOIN public.artist a
                     ON a."artistID" = p."artistID"
                   WHERE p."compositionID" = %s
                   ORDER BY a."name" ASC NULLS LAST, p."performanceID" ASC''',
                (composition_id,),
            ).fetchall()
        return {"compositionID": composition_id, "items": rows, "total": len(rows)}

    def get_performance(self, performance_id: str) -> dict | None:
        with read_connection(self.settings) as connection:
            return connection.execute(
                '''SELECT p."performanceID", p."sourcePerformanceID", p."compositionID",
                          c."title" AS "compositionTitle", c."composerID",
                          composer."name" AS "composerName", p."artistID",
                          a."name" AS "artistName", p."eraGroup", p."albumName",
                          p."youtubeVideoID", p."clipStartSeconds", p."clipEndSeconds",
                          p."fullDurationSeconds", p."relativeBinary", p."relativeValue"
                   FROM public.performance p
                   JOIN public.composition c ON c."compositionID" = p."compositionID"
                   JOIN public.composer composer ON composer."composerID" = c."composerID"
                   JOIN public.artist a ON a."artistID" = p."artistID"
                   WHERE p."performanceID" = %s''',
                (performance_id,),
            ).fetchone()
