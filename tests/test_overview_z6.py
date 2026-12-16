"""Build overview tiles with GDAL and exercise the real tile HTTP handler."""
from argparse import Namespace
from functools import partial
from http.client import HTTPConnection
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from threading import Thread
import unittest
from unittest.mock import patch

from web.lazy_tiles import Handler, PreviewServer, Tiles
from web import warm

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))


class Overview(unittest.TestCase):
    def test_warm_coordinates_cover_world_edges_only_at_z6(self):
        points = list(warm.coordinates([-180, 37, 180, 81], (6,)))
        self.assertEqual({z for z, _, _ in points}, {6})
        self.assertEqual({x for _, x, _ in points}, set(range(64)))
        self.assertEqual(len(set(points)), len(points))

    def test_existing_release_warms_only_missing_z6(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            root, store = run/"http", run/"index"
            release = "ru-active"
            folder = root/"river-tiles"/release
            folder.mkdir(parents=True)
            store.mkdir()
            (store/f"{release}.gpkg").touch()
            meta = dict(release=release, basin_clip=True, maxzoom=12, bounds=[48,55,49,56])
            for file in (root/"current.json", folder/"manifest.json"):
                file.write_text(json.dumps(meta))
            (store/"monitor.json").write_text(json.dumps(
                dict(port=18776, timestamp=time.time(), waiting=0)))
            paths = [f"{release}/{z}/{x}/{y}.mvt" for z,x,y in warm.coordinates(meta["bounds"], (6,))]

            def write_cache(path):
                target = store/"cache"/path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"tile")

            write_cache(paths[0])
            with patch.object(warm, "request_tile", side_effect=write_cache) as request:
                warm.run(run, current_z6=True)
                self.assertEqual([call.args[0] for call in request.call_args_list], paths[1:])
                request.reset_mock()
                warm.run(run, current_z6=True)
                request.assert_not_called()
            self.assertEqual(json.loads((store/"warm.json").read_text())["state"], "complete")

    @unittest.skipUnless(shutil.which("ogr2ogr"), "GDAL CLI unavailable")
    def test_national_build_and_static_tile_http_path(self):
        try:
            from osgeo import ogr  # noqa: F401
        except ImportError:
            self.skipTest("GDAL Python bindings unavailable")
        from web import build
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src, gpkg = base/"river.geojson", base/"ranked.gpkg"
            src.write_text(json.dumps({"type": "FeatureCollection", "features": [{
                "type": "Feature", "properties": {"name": "River", "waterway": "river",
                                                   "basin_id": "1", "river_index": 12},
                "geometry": {"type": "LineString", "coordinates": [[48, 55], [49, 56]]}
            }]}))
            subprocess.run(["ogr2ogr", "-q", str(gpkg), str(src), "-nln", "osm_segments"], check=True)
            root, store = base/"http", base/"index"
            store.mkdir()
            args = Namespace(gpkg=gpkg, layer="osm_segments", root=root, release="ru-z6",
                             preclipped_basins=True, clip_basin=None, bbox=None,
                             maxzoom=12, lazy_store=store, no_activate=False,
                             audit=None, scale_audit=None)
            with patch.object(build, "vendor", side_effect=lambda _, target: target.mkdir()):
                build.build(args)
            meta = json.loads((root/"current.json").read_text())
            self.assertEqual(meta["static_maxzoom"], 6)
            release = root/"river-tiles/ru-z6"
            for zoom in range(2, 7):
                self.assertTrue(list((release/str(zoom)).glob("*/*.mvt")), zoom)
            self.assertFalse((release/"7").exists())
            tile = next((release/"6").glob("*/*.mvt"))
            with PreviewServer(("127.0.0.1", 0), partial(Handler, directory=str(root))) as server:
                server.tiles = Tiles(root, store)
                thread = Thread(target=server.serve_forever, args=(.01,), daemon=True)
                thread.start()
                try:
                    def get(path):
                        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
                        try:
                            conn.request("GET", path)
                            response = conn.getresponse()
                            return response.status, response.getheader("X-River-Tile"), response.read()
                        finally:
                            conn.close()

                    path = "/" + tile.relative_to(root).as_posix()
                    self.assertEqual(get(path), (200, "STATIC", tile.read_bytes()))
                    self.assertEqual(get("/river-tiles/ru-z6/6/0/0.mvt"), (200, "STATIC", b""))
                    with patch.object(server.tiles, "get", return_value=(b"generated", "MISS")) as render:
                        self.assertEqual(get("/river-tiles/ru-z6/7/81/40.mvt"), (200, "MISS", b"generated"))
                        server.tiles.release["ru-z6"].pop("static_maxzoom")
                        self.assertEqual(get(path), (200, "MISS", b"generated"))
                        self.assertEqual(render.call_count, 2)
                finally:
                    server.shutdown()
                    thread.join(3)
