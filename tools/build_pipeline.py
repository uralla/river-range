"""Rebuild the portable CLI from the reviewed Python sources."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import zlib

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "water_print_pipeline.py"


def payload():
    files = {p.name: p.read_text(encoding="utf8")
             for p in sorted((ROOT / "src/pipeline").glob("*.py"))}
    if not {"pipeline_worker.py", "rank_core.py"} <= files.keys():
        raise ValueError("Missing pipeline sources")
    for name, source in files.items():
        compile(source, name, "exec")
    return json.dumps(files, ensure_ascii=False).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    raw = payload()
    digest = hashlib.sha256(raw).hexdigest()
    text = SCRIPT.read_text(encoding="utf8")
    start = text.index("BUNDLE_SHA256 = ")
    end = text.index("\n)\n", start) + 2
    if args.check:
        import ast
        data = {n.targets[0].id: ast.literal_eval(n.value)
                for n in ast.parse(text[start:end]).body}
        if (digest != data["BUNDLE_SHA256"] or
                zlib.decompress(base64.b64decode(data["BUNDLE"])) != raw):
            raise SystemExit("Rebuild with python3 tools/build_pipeline.py")
    else:
        encoded = base64.b64encode(zlib.compress(raw, 9)).decode()
        block = f"BUNDLE_SHA256 = {digest!r}\nBUNDLE=(\n"
        block += "".join(f"    {encoded[i:i+100]!r}\n" for i in range(0, len(encoded), 100))
        SCRIPT.write_text(text[:start] + block + ")" + text[end:], encoding="utf8")
    print(digest)


if __name__ == "__main__":
    main()
