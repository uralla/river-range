"""Constrain the OSM network to a non-overlapping level of HydroBASINS."""
from contextlib import closing
import sqlite3

from pyproj import CRS, Transformer
from shapely import force_2d, from_wkb
from shapely.geometry import LineString, Point
from shapely.ops import substring, transform
from shapely.strtree import STRtree


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def read_polygons(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        layers = db.execute(
            "SELECT table_name,column_name,srs_id FROM gpkg_geometry_columns "
            "WHERE upper(geometry_type_name) IN ('POLYGON','MULTIPOLYGON')"
        ).fetchall()
        matches = []
        for table, geom, srs in layers:
            fields = {r[1].lower(): r[1] for r in db.execute(f'PRAGMA table_info({quote(table)})')}
            if 'hybas_id' in fields:
                matches.append((table, geom, srs, fields['hybas_id']))
        if len(matches) != 1:
            raise ValueError(f'{path}: нужен один полигональный слой с полем HYBAS_ID')
        table, geom, srs, id_field = matches[0]
        definition, authority, code = db.execute(
            'SELECT definition,organization,organization_coordsys_id FROM gpkg_spatial_ref_sys WHERE srs_id=?',
            (srs,),
        ).fetchone()
        crs = CRS.from_epsg(code) if authority.upper() == 'EPSG' else CRS.from_wkt(definition)
        target = CRS.from_epsg(4326)
        project = None if crs.equals(target, ignore_axis_order=True) else Transformer.from_crs(crs, target, always_xy=True)
        for basin_id, blob in db.execute(f'SELECT {quote(id_field)},{quote(geom)} FROM {quote(table)}'):
            if basin_id is None or not blob or blob[:2] != b'GP':
                raise ValueError(f'{path}: отсутствует HYBAS_ID или геометрия бассейна')
            header = 8 + (0, 32, 48, 48, 64)[(blob[3] >> 1) & 7]
            polygon = force_2d(from_wkb(blob[header:]))
            if project:
                polygon = transform(project.transform, polygon)
            if polygon.is_empty or not polygon.is_valid:
                raise ValueError(f'{path}: некорректная геометрия HYBAS_ID={basin_id}')
            yield str(basin_id), polygon


def cut_points(geometry):
    if geometry.is_empty:
        return
    if geometry.geom_type == 'Point':
        yield geometry
    elif geometry.geom_type == 'LineString':
        yield Point(geometry.coords[0])
        yield Point(geometry.coords[-1])
    else:
        for part in geometry.geoms:
            yield from cut_points(part)


class Basins:
    def __init__(self, paths):
        self.polygons = {}
        for path in paths:
            for basin_id, polygon in read_polygons(path):
                if basin_id in self.polygons:
                    raise ValueError(f'Повторяется HYBAS_ID={basin_id}. Используйте один уровень HydroBASINS.')
                self.polygons[basin_id] = polygon
        if not self.polygons:
            raise ValueError('Границы HydroBASINS пусты')
        self.ids = list(self.polygons)
        self.tree = STRtree(list(self.polygons.values()))
        self.boundaries = [polygon.boundary for polygon in self.polygons.values()]

    def split(self, coords):
        # Longitude jumps need a wrapped overlay. Quarantine these lines for review.
        if any(abs(a[0] - b[0]) > 180 for a, b in zip(coords, coords[1:])):
            yield coords, None, 'antimeridian'
            return
        line = LineString(coords)
        hits = self.tree.query(line, predicate='intersects')
        if not len(hits):
            yield coords, None, 'outside_basins'
            return
        if len(hits) == 1:
            basin_id = self.ids[hits[0]]
            polygon = self.polygons[basin_id]
            if polygon.covers(line) and not self.boundaries[hits[0]].covers(line):
                yield coords, basin_id, None
                return
        # A non-simple path can visit one cut coordinate several times. Isolate
        # those cases instead of letting project() pick one visit arbitrarily.
        if not line.is_simple:
            yield coords, None, 'non_simple_at_boundary'
            return
        breaks = {0.0, line.length}
        for index in hits:
            breaks.update(line.project(point) for point in cut_points(line.intersection(self.boundaries[index])))
        distances = sorted(breaks)
        ranges = []
        for start, end in zip(distances, distances[1:]):
            middle = line.interpolate(start + (end - start) / 2)
            matches = [self.ids[i] for i in self.tree.query(middle, predicate='within')]
            if len(matches) == 1:
                assignment = (matches[0], None)
            else:
                touching = self.tree.query(middle, predicate='intersects')
                issue = 'overlapping_basins' if len(matches) > 1 else 'on_boundary' if len(touching) else 'outside_basins'
                assignment = (None, issue)
            if ranges and ranges[-1][2:] == assignment:
                ranges[-1] = (ranges[-1][0], end, *assignment)
            else:
                ranges.append((start, end, *assignment))
        result = []
        for start, end, basin_id, issue in ranges:
            segment = substring(line, start, end)
            if segment.geom_type != 'LineString' or segment.length == 0:
                yield coords, None, 'unstable_boundary_cut'
                return
            result.append((list(segment.coords), basin_id, issue))
        yield from result
