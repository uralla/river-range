import json
import tempfile
import unittest
from pathlib import Path
from tools.basin_review import audit


class Review(unittest.TestCase):
    def test_selected_version_empty_missing_and_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def put(name, value):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(value))
            put("masks/plan.json", {"ids": [1, 2, 3, 4]})
            put("basins/2/done.json", dict(id="2", empty=True))
            stats = dict(raised_3plus=4, raised_10plus=1)
            report = dict(before=stats, after=stats, changed_ranks=2, class_counts={},
                          cycle_review=[dict(segments=[{}])])
            for i in ("1", "4"):
                put(f"basins/{i}/done.json", dict(id=i, name="Река", empty=False, version="run-2"))
                if i == "4":
                    report["rejected_gates"] = [{}]
                put(f"basins/{i}/run-2/comparison.json", report)
                put(f"basins/{i}/run-2/review.geojson", dict(features=[
                    dict(properties=dict(status="cycle_component")), dict(properties=dict(status="normal"))]))
            result = audit(root, root)
            self.assertEqual(list(result["errors"]), ["3"])
            self.assertEqual(result["empty"], 1)
            self.assertEqual(result["missing_rejection_stats"], 1)
            self.assertEqual(result["totals"]["after_raised_10plus"], 2)
            self.assertEqual(result["totals"]["rejected"], 1)
            points = json.loads((root / "review.geojson").read_text())["features"]
            self.assertEqual([p["properties"]["basin_id"] for p in points], ["1", "4"])
