#!/usr/bin/env python3
"""Compare already-built rank passes using FIDs selected from that exact L08."""
import argparse
import json
from pathlib import Path
import tempfile

from osgeo import ogr
from russia_rank_review import audit
from russia_coarse_review import compare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Folder containing fine/ and coarse/")
    args = parser.parse_args()
    run = args.run.resolve(strict=True)
    name = Path("01-ranked/01-ranked.gpkg")
    out = run / "compare.geojson"
    try:
        if out.exists():
            raise ValueError(f"{out} уже существует; проверка его не перезаписывает")
        ogr.UseExceptions()
        fine, coarse = (run / part / name for part in ("fine", "coarse"))
        sample = audit(fine, 9, 3)
        points = sample["features"]
        report = compare(fine, coarse, points, None) if points else {
            "type":"FeatureCollection", "features":[], "summary":{}, "qa":"no_candidates"
        }
        report["fine_audit"] = sample["stats"]
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=run) as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            # No partial report is visible, and the destination is never replaced.
            import os
            os.link(f.name, out)
        print("Сверка:", out)
        print(json.dumps({"control_points":len(points), "summary":report["summary"]}, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as err:
        parser.exit(1, f"Сверка не завершена: {err}\n")


if __name__ == "__main__":
    main()
