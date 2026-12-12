"""Measure a single batch of worldwide daily OSM diffs, without publishing it."""

import argparse
import fcntl
import gzip
import hashlib
import json
import os
import re
import resource
import select
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

BASE = "https://planet.openstreetmap.org/replication/day"
ROOT = Path(__file__).resolve().parents[1]
GIB = 1024**3
RESERVE = 30 * GIB
MARGIN = 2 * GIB
WATER = "w/waterway=river,stream,canal,ditch,drain"


def timestamp(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def state(text):
    fields = dict(
        line.split("=", 1)
        for line in text.splitlines()
        if "=" in line and not line.startswith("#")
    )
    return int(fields["sequenceNumber"]), timestamp(
        fields["timestamp"].replace(r"\:", ":")
    )


def key(n):
    if not 0 < n < 10**9:
        raise ValueError("Invalid daily sequence")
    s = f"{n:09d}"
    return f"{s[:3]}/{s[3:6]}/{s[6:]}"


def curl(url):
    return [
        "curl",
        "-fsSL",
        "--proto",
        "=https",
        "--retry",
        "4",
        "--connect-timeout",
        "30",
        "--max-time",
        "1800",
        "-A",
        "RiverRange/1.0 (github.com/uralla/river-range)",
        url,
    ]


def remote(n=None):
    suffix = "state.txt" if n is None else key(n) + ".state.txt"
    result = state(subprocess.check_output(curl(f"{BASE}/{suffix}"), text=True))
    if n is not None and result[0] != n:
        raise ValueError("Неверная последовательность OSM")
    return result


def cached_state(cache, n=None):
    if n is None:
        return remote()
    path = cache / f"{n:09d}.state.txt"
    if path.exists():
        result = state(path.read_text())
        if result[0] != n:
            raise ValueError(f"Неверный номер состояния в {path}")
        return result
    _, until = remote(n)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(f"sequenceNumber={n}\ntimestamp={until:%Y-%m-%dT%H:%M:%SZ}\n")
    tmp.replace(path)
    return n, until


def plan(start, days, fetch=remote):
    latest, end = fetch()
    if start >= end:
        raise ValueError(f"Нет суточных изменений после снимка. Последняя метка {end}")
    # Locate the preceding state by time. Never reuse a minutely sequence as a day ID.
    n = latest - (end - start).days
    _, t = fetch(n)
    while t > start:
        n, t = fetch(n - 1)
    while n < latest:
        _, following = fetch(n + 1)
        if following > start:
            break
        n, t = n + 1, following
    count = latest - n if days is None else days
    if n + count > latest:
        raise ValueError(f"Доступно {latest - n} суточных файлов, запрошено {count}")
    result = []
    for seq in range(n + 1, n + count + 1):
        _, until = fetch(seq)
        if until <= t or until - t > timedelta(hours=26):
            raise ValueError(f"Разрыв суточных меток у {seq}")
        result.append((seq, t, until))
        t = until
    return result


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def changes(cache, n):
    path = cache / f"{n:09d}.osc.gz"
    marker = path.with_suffix(".sha256")
    if (
        path.is_file()
        and marker.is_file()
        and checksum(path) == marker.read_text().strip()
    ):
        return path, True
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        part = Path(tmp) / path.name
        subprocess.run(curl(f"{BASE}/{key(n)}.osc.gz") + ["-o", str(part)], check=True)
        with gzip.open(part) as f:
            if b"<osmChange" not in f.read(4096):
                raise ValueError(f"Нет osmChange в {path.name}")
            while f.read(1024**2):
                pass  # gzip verifies the full stream and trailer
        digest = checksum(part)
        part.replace(path)
        marker.write_text(digest)
    return path, False


def limited_writer(folder):
    # Bound this process even if the free-space monitor gets delayed.
    budget = shutil.disk_usage(folder).free - RESERVE - MARGIN
    if budget <= 0:
        raise ValueError(f"{folder}: недостаточно места для сохранения резерва")

    soft, _ = resource.getrlimit(resource.RLIMIT_FSIZE)
    return budget if soft == resource.RLIM_INFINITY else min(soft, budget)


def wait_with_reserve(child, folder):
    try:
        fd = os.pidfd_open(child.pid)
        try:
            while not select.select([fd], [], [], 0.5)[0]:
                space(folder, RESERVE + MARGIN)
        finally:
            os.close(fd)
    except BaseException:
        child.kill()
        raise


def measure(cmd, log, metrics, label, guarded_dir=None):
    print(label, flush=True)
    start = time.monotonic()
    if guarded_dir:
        cap = limited_writer(guarded_dir)
        cmd = ["prlimit", f"--fsize={cap}:{cap}", "--", *cmd]
    with log.open("wb") as stream, subprocess.Popen(cmd, stdout=stream) as child:
        if guarded_dir:
            wait_with_reserve(child, guarded_dir)
        _, status, usage = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(status)
    elapsed = time.monotonic() - start
    stats = {
        "seconds": round(elapsed, 3),
        "cpu_seconds": round(usage.ru_utime + usage.ru_stime, 3),
        "cpu_percent": round(100 * (usage.ru_utime + usage.ru_stime) / elapsed, 1),
        "peak_rss_mib": round(usage.ru_maxrss / 1024, 2),
        "read_bytes": usage.ru_inblock * 512,
        "write_bytes": usage.ru_oublock * 512,
        "exit_code": child.returncode,
    }
    metrics[label] = stats
    print(label, stats, flush=True)
    if child.returncode:
        raise subprocess.CalledProcessError(child.returncode, cmd)


def space(folder, needed):
    free = shutil.disk_usage(folder).free
    if free < needed:
        raise ValueError(
            f"{folder}: свободно {free / GIB:.1f} ГиБ, нужно минимум {needed / GIB:.1f} ГиБ"
        )


def check_storage(folder, scratch, size, water):
    if scratch is None:
        space(folder, int(size * (1.4 if water else 1.15)) + MARGIN)
        return
    if not scratch.is_dir() or not os.access(scratch, os.W_OK | os.X_OK):
        raise ValueError(f"Недоступен временный каталог {scratch}")
    if folder.stat().st_dev == scratch.stat().st_dev:
        raise ValueError("Для раздельной записи выберите другую файловую систему")
    space(scratch, int(size * 1.15) + RESERVE + MARGIN)
    space(folder, (size // 4 if water else 0) + MARGIN)


def benchmark(src, files, seq, until, folder, report, water, scratch=None):
    stamp = until.strftime("%Y-%m-%dT%H:%M:%SZ")
    size = src.stat().st_size
    metrics = report["metrics"]
    check_storage(folder, scratch, size, water)
    with (
        tempfile.TemporaryDirectory(dir=folder, prefix="scratch-") as tmp,
        tempfile.TemporaryDirectory(
            dir=scratch or tmp, prefix="river-range-planet-"
        ) as candidate_dir,
    ):
        out = Path(candidate_dir) / "candidate.osm.pbf"
        print(f"Planet: {src} → {out} · водотоки и отчёт: {folder}", flush=True)
        opts = [
            f"--output-header=osmosis_replication_{k}={v}"
            for k, v in (
                ("timestamp", stamp),
                ("sequence_number", seq),
                ("base_url", BASE),
            )
        ]
        measure(
            ["osmium", "apply-changes", src, *files, *opts, "--fsync", "-o", out],
            folder / "apply.log",
            metrics,
            "apply",
            guarded_dir=scratch,
        )
        if scratch:
            space(scratch, RESERVE)
            report["free_after_apply_bytes"] = shutil.disk_usage(scratch).free
        report["candidate_bytes"] = out.stat().st_size
        report["input_mib_per_second"] = round(
            size / 1024**2 / max(0.001, metrics["apply"]["seconds"]), 2
        )
        info = folder / "fileinfo.json"
        measure(["osmium", "fileinfo", "-e", "-j", out], info, metrics, "verify")
        result = json.loads(info.read_text())
        data = result["data"]
        header = result["header"]["option"]
        if (
            not data["objects_ordered"]
            or data["multiple_versions"]
            or not data["count"]["nodes"]
            or header.get("osmosis_replication_timestamp") != stamp
            or str(header.get("osmosis_replication_sequence_number")) != str(seq)
        ):
            raise ValueError("Не пройдена проверка структуры PBF")
        if water:
            rivers = Path(tmp) / "waterways.osm.pbf"
            space(folder, max(2 * GIB, size // 5))
            measure(
                ["osmium", "tags-filter", out, WATER, "--fsync", "-o", rivers],
                folder / "waterways.log",
                metrics,
                "waterways",
            )
            report["waterways_bytes"] = rivers.stat().st_size
        report["extra_output_bytes"] = report["candidate_bytes"] + report.get(
            "waterways_bytes", 0
        )


def compare_baseline(root, report):
    """Match both the exact diff contents and the set of measured phases."""

    def identity(data):
        return (
            data["md5"],
            data["osmium"],
            sorted(data["metrics"]),
            [(f["sequence"], f["sha256"]) for f in data["files"]],
        )

    for path in sorted(
        root.glob("*/report.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True
    ):
        try:
            old = json.loads(path.read_text())
            if (
                old["status"] != "tested"
                or old.get("scratch_dir")
                or identity(old) != identity(report)
            ):
                continue
            times = {}
            for phase, stats in report["metrics"].items():
                a, b = old["metrics"][phase]["seconds"], stats["seconds"]
                times[phase] = {
                    "baseline_seconds": a,
                    "current_seconds": b,
                    "speedup": round(a / b, 3) if b else None,
                }
        except (KeyError, ValueError, OSError, TypeError):
            continue
        report["comparison"] = {"baseline": str(path), "phases": times}
        print("Сравнение с", path, json.dumps(times), flush=True)
        return
    print("Нет завершённого базового теста с теми же входами и этапами", flush=True)


def execute(src, root, args, folder, report):
    stat = src.stat()
    receipt = json.loads(src.with_suffix(".verified.json").read_text())
    md5 = src.with_suffix(".pbf.md5").read_text().split()[0].lower()
    if not re.fullmatch("[0-9a-f]{32}", md5) or receipt != {
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "md5": md5,
    }:
        raise ValueError("Нет актуальной проверки MD5 от prepare_planet.py")
    value = subprocess.check_output(
        [
            "osmium",
            "fileinfo",
            "-g",
            "header.option.osmosis_replication_timestamp",
            src,
        ],
        text=True,
    ).strip()
    if not value:
        raise ValueError("В PBF нет метки репликации. Дата имени файла не используется")
    start = timestamp(value)
    report.update(
        source=str(src),
        input_bytes=stat.st_size,
        md5=md5,
        start=value,
        osmium=subprocess.check_output(["osmium", "--version"], text=True).splitlines()[
            0
        ],
    )
    cache = root / "daily"
    cache.mkdir(exist_ok=True)
    states = plan(
        start,
        None if args.cache_only else args.days,
        lambda n=None: cached_state(cache, n),
    )
    last, _, until = states[-1]
    report.update(
        first_sequence=states[0][0],
        last_sequence=last,
        until=until.isoformat(),
        overlap_seconds=(start - states[0][1]).total_seconds(),
        coverage_hours=(until - start).total_seconds() / 3600,
        files=[],
    )
    began = time.monotonic()
    paths = []
    for n, _, end in states:
        space(root, 2 * GIB)
        t = time.monotonic()
        path, hit = changes(cache, n)
        paths.append(path)
        report["files"].append(
            {
                "sequence": n,
                "until": end.isoformat(),
                "bytes": path.stat().st_size,
                "cached": hit,
                "seconds": round(time.monotonic() - t, 3),
                "sha256": path.with_suffix(".sha256").read_text().strip(),
            }
        )
        print(n, "cache" if hit else "download", path.stat().st_size, flush=True)
    report["fetch_and_check_seconds"] = round(time.monotonic() - began, 3)
    report["download_and_validation_seconds"] = sum(
        f["seconds"] for f in report["files"] if not f["cached"]
    )
    report["download_bytes"] = sum(
        f["bytes"] for f in report["files"] if not f["cached"]
    )
    report["batch_bytes"] = sum(f["bytes"] for f in report["files"])
    if args.cache_only:
        return
    available = (
        int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())[1])
        * 1024
    )
    report["available_ram_bytes"] = available
    if report["batch_bytes"] * 20 > available:
        raise ValueError(
            "Пакет слишком велик для консервативной оценки RAM (20×). Уменьшите --days"
        )
    benchmark(src, paths, last, until, folder, report, args.waterways, args.scratch_dir)
    if args.scratch_dir:
        compare_baseline(root, report)
    after = src.stat()
    if (after.st_ino, after.st_size, after.st_mtime_ns) != (
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
    ):
        raise ValueError("Исходный снимок изменился во время теста")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=ROOT.parent / "work")
    parser.add_argument("--snapshot", default="261207")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--days", type=int, default=1)
    mode.add_argument("--cache-only", action="store_true")
    parser.add_argument("--waterways", action="store_true")
    parser.add_argument(
        "--scratch-dir", type=Path, help="Другая ФС для временной Planet, резерв 30 ГиБ"
    )
    args = parser.parse_args()
    if args.scratch_dir:
        if args.cache_only:
            parser.error("--scratch-dir нельзя использовать с --cache-only")
        args.scratch_dir = args.scratch_dir.resolve()
    if (
        not re.fullmatch(r"[0-9]{6}", args.snapshot)
        or not 1 <= args.days <= 60
        or (args.cache_only and args.waterways)
    ):
        parser.error("Нужны дата ГГММДД и 1–60 файлов или --cache-only без --waterways")
    work = args.work.resolve()
    if work.is_relative_to("/mnt/nod") and not os.path.ismount("/mnt/nod"):
        parser.error("NOD не смонтирован")
    west = work / "planet-west"
    src = west / args.snapshot / f"planet-{args.snapshot}.osm.pbf"
    if not src.is_file() or not src.with_suffix(".verified.json").is_file():
        parser.error(f"Ожидается завершение загрузки и проверки {src}")
    with (west / "prepare.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Идёт подготовка Planet или другой тест")
        root = work / "planet-diffs"
        root.mkdir(exist_ok=True)
        folder = Path(tempfile.mkdtemp(dir=root, prefix=f"{args.snapshot}-"))
        report = {
            "metrics": {},
            "scratch_dir": str(args.scratch_dir) if args.scratch_dir else None,
            "reserve_bytes": RESERVE if args.scratch_dir else 0,
            "work_dir": str(work),
            "cache_only": args.cache_only,
            "status": "running",
            "script_sha256": checksum(Path(__file__)),
            "started_utc": datetime.now(UTC).isoformat(),
        }
        began = time.monotonic()
        path = folder / "report.json"
        print(path, flush=True)
        path.write_text(json.dumps(report))
        try:
            if args.scratch_dir:
                check_storage(
                    folder, args.scratch_dir, src.stat().st_size, args.waterways
                )
            execute(src, root, args, folder, report)
            report["status"] = "cached" if args.cache_only else "tested"
        except Exception as exc:
            report.update(status="failed", error=str(exc))
            raise
        finally:
            report["elapsed_seconds"] = round(time.monotonic() - began, 3)
            path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print("Готово", path)


if __name__ == "__main__":
    main()
