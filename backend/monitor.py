#!/usr/bin/env python3
"""Read-only live terminal view for River Range workers and the tile servers."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

UNITS = ("river-range-volga.service", "river-range-volga-forks.service", "river-range-preview-jobs.service",
         "river-range-local-rivers.service", "river-range-local-relief.service",
         "river-range-schedule.service")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
STATS = {}
SYSTEM_UNITS = ("river-range-russia-streams.service", "river-range-relief.service")


def cpu(v):
    try:
        n = int(v)
        return f"{n / 1e9:.0f} с" if 0 <= n < 2**64-1 else "—"
    except (ValueError,TypeError):
        return "—"



def command(*args):
    try:
        p = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=2)
        return p.stdout, p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as err:
        return "", str(err)


def human(v):
    try:
        n = int(v)
    except (ValueError, TypeError):
        return "—"
    if n < 0 or n >= 2**64-1:
        return "—"
    for unit in ("Б", "КиБ", "МиБ", "ГиБ", "ТиБ"):
        if n < 1024 or unit == "ТиБ":
            return f"{n:.1f} {unit}" if unit != "Б" else f"{n} Б"
        n /= 1024


def files(path):
    stamp = time.monotonic()
    if path in STATS and stamp - STATS[path][0] < 12:
        return STATS[path][1]
    count = size = 0
    for root, dirs, names in os.walk(path, followlinks=False):
        for name in names:
            if name.endswith(".mvt"):
                try:
                    size += (Path(root)/name).stat(follow_symlinks=False).st_size
                    count += 1
                except OSError:
                    pass
    STATS[path] = (stamp, (count, size))
    return count, size


def read(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def records(work):
    for family in ("volga-fork", "volga-lazy", "belaya-lazy", "chapaevka-fork"):
        latest = [p for p in work.glob(f"{family}.*") if p.is_dir()]
        latest.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for i, folder in enumerate(latest):
            info = read(folder/"index/monitor.json")
            stamp = info.get("timestamp")
            live = isinstance(stamp, (int, float)) and 0 <= time.time()-stamp < 8
            if i == 0 or live:
                yield folder, info, live


def queue_rows(work):
    import sqlite3
    from contextlib import closing
    path = work/"backend/server/tasks.sqlite3"
    if not path.is_file():
        return []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
            return [f"  #{i} {job}: {state} {detail}" for i,job,state,detail in db.execute(
                """SELECT id,job,state,detail FROM queue ORDER BY
                (state IN ('running','waiting','queued')) DESC,id DESC LIMIT 5""")]
    except sqlite3.Error:
        return ["  Очередь временно недоступна"]


def process_marker(state, result="", known=False, journal_outcome=None):
    if state == "failed":
        return "*"
    if state in {"active", "activating", "reloading", "deactivating"}:
        return ">"
    if result and result != "success":
        return "*" if result != "signal" or journal_outcome != "stopped" else "!"
    if journal_outcome == "failed":
        return "*"
    if journal_outcome == "finished":
        return "✓"
    if journal_outcome == "stopped" or (state == "inactive" and known):
        return "!"
    return "·"


def last_outcome(lines):
    # A --collect unit can lose Result after it is unloaded. Consult the most
    # recent lifecycle in the journal and never reuse a previous run's failure.
    for line in reversed(lines):
        if re.search(r"Failed with result|(?:Main|Control) process exited.*(?:/FAILURE|status=[1-9]\d*/)", line):
            return "failed"
        if re.match(r"^(?:Stopping|Stopped) ", line):
            return "stopped"
        if line.startswith("Finished "):
            return "finished"
        if re.search(r"Deactivated successfully", line):
            return "finished"
        if re.match(r"^(?:Starting|Started) ", line):
            return None
    return None


PROPERTIES = ("Id", "ActiveState", "SubState", "Result", "MainPID", "CPUUsageNSec",
              "MemoryCurrent", "InvocationID")
LIVE_STATES = {"active", "activating", "reloading", "deactivating"}


def unit_snapshot(names, scope):
    out, err = command("systemctl", *scope, "show", *[f"--property={k}" for k in PROPERTIES], *names)
    snapshot = {}
    for section in re.split(r"\n\s*\n", out):
        fields = dict(line.split("=", 1) for line in section.splitlines() if "=" in line)
        if "Id" in fields:
            snapshot[fields["Id"]] = fields
    return snapshot, err


def unit_journal(name, fields):
    scope = [] if name in SYSTEM_UNITS else ["--user"]
    current = fields.get("ActiveState") in LIVE_STATES
    invocation = fields.get("InvocationID", "")
    if current and not (re.fullmatch(r"[a-fA-F0-9]{32}", invocation) and int(invocation, 16)):
        return [], "Журнал текущего запуска пока недоступен"
    matches = [f"_SYSTEMD_INVOCATION_ID={invocation}"] if current else []
    journal, err = command("journalctl", *scope, "-u", name, "-n", "100", "--no-pager", "-o", "cat", *matches)
    lines = journal.splitlines()
    if not current:
        # Keep the last execution only, including its failure/success footer.
        for i in range(len(lines) - 1, -1, -1):
            if re.match(r"^(?:Starting|Started) ", lines[i]):
                lines = lines[i:]
                break
    return lines, err


def view(work, unit, seen=None):
    output = [f"River Range • {datetime.now().astimezone():%H:%M:%S}    Ctrl+C — выход", "",
              "СЛУЖБЫ / РАСЧЁТЫ · память всей службы"]
    users, user_err = unit_snapshot(UNITS, ["--user"])
    systems, system_err = unit_snapshot(SYSTEM_UNITS, []) if unit in SYSTEM_UNITS else ({}, "")
    snapshot = {**users, **systems}
    lines, journal_err = unit_journal(unit, snapshot.get(unit, {}))
    for name in (*UNITS, *((unit,) if unit in SYSTEM_UNITS else ())):
        fields = snapshot.get(name, {})
        state = fields.get("ActiveState")
        if name == unit:
            history = lines
        elif state in LIVE_STATES or state == "failed" or not fields:
            history = []
        else:
            history, _ = unit_journal(name, fields)
        marker = process_marker(state, fields.get("Result"), bool(history), last_outcome(history))
        status = {">":"работает", "*":"сбой", "✓":"завершено без ошибки",
                  "!":"остановлен", "·":"нет данных" if not state else "не запущен"}[marker]
        selected = " [журнал]" if name == unit else ""
        output.append(f"  {marker} {name}: {state or '?'}/{fields.get('SubState','?')}"
                      f"  PID {fields.get('MainPID','—')}  память {human(fields.get('MemoryCurrent'))}"
                      f"  CPU {cpu(fields.get('CPUUsageNSec'))}  {status}{selected}")
    if not users and user_err:
        output.append("  " + user_err)
    if unit in SYSTEM_UNITS and not systems and system_err:
        output.append("  " + system_err)
    phases = [line for line in lines if re.match(r"\[\d+/\d+\]", line)]
    if phases:
        output.append("  Последний этап: " + phases[-1])
    run_lines = [line for line in lines if line.startswith(("Прогон Волги:", "Опытный каталог всего бассейна:", "Опытный каталог:"))]
    if run_lines:
        output.append("  " + run_lines[-1])
    causes = [line for line in lines if re.search(r"остановлен[ао]|Выпуск не опубликован:|^[A-Za-z]+Error:|^ERROR", line)
              and not line.startswith("subprocess.CalledProcessError:")]
    if causes:
        output.append("  Последняя ошибка в журнале: " + causes[-1])
    output += queue_rows(work)
    output += ["", "КАРТА / ТАЙЛЫ"]
    for folder, info, live in records(work):
        count, n = files(folder/"index/cache")
        pre, p = files(folder/"http/river-tiles")
        output.append(f"  {folder.name}: готовые {pre} / {human(p)} · кэш {count} / {human(n)}")
        if not live:
            output.append("    Нет живых данных от сервера тайлов")
            continue
        output.append(f"    Порт {info['port']} | сейчас запросов: {len(info['requests'])}, "
                      f"строятся: {info['active']} | кэш: {info['hit']} | генераций: {info['miss']} | ошибок: {info['failed']}")
        for req in (info["requests"][:4] or info["recent"][:3]):
            output.append(f"      {req['method']} {req['tile']} "
                          f"{req.get('result') or req.get('code') or 'в работе'}  {req['seconds']:.3f} с")
    output += ["", f"ЖУРНАЛ {unit}", *(lines[-8:] or [journal_err or "Нет записей"])]
    return [CONTROL.sub(" ", line) for line in output]


RESET = "\033[0m"
PALETTE = {
    "heading": "1;36", "ok": "1;32", "wait": "1;33",
    "error": "1;31", "neutral": "2",
}
WORDS = {
    **dict.fromkeys(("active", "running", "success", "complete", "HIT", "STATIC"), "ok"),
    **dict.fromkeys(("waiting", "queued", "activating", "deactivating", "start",
                     "MISS", "в работе"), "wait"),
    **dict.fromkeys(("failed", "exit-code", "interrupted", "timeout",
                     "FAILURE", "ERROR"), "error"),
    **dict.fromkeys(("inactive", "dead", "OUTSIDE"), "neutral"),
}
TOKENS = re.compile(r"(?<![\w-])(" + "|".join(map(re.escape, WORDS)) + r")(?![\w-])")
TILE_ERROR = re.compile(r" (?:[45]\d\d)(?=  \d)")


def style_row(line, enabled):
    if not enabled:
        return line

    def paint(value, kind):
        return f"\033[{PALETTE[kind]}m{value}{RESET}"

    if line.startswith(("River Range", "СЛУЖБЫ /", "КАРТА /", "ЖУРНАЛ ")):
        return paint(line, "heading")
    if line.lstrip().startswith(("Последняя ошибка", "Traceback", "Сверка остановлена")):
        return paint(line, "error")
    if line.lstrip().startswith("Последний этап"):
        return paint(line, "wait")
    if line.lstrip().startswith(("GET ", "HEAD ")):
        line = TILE_ERROR.sub(lambda m: paint(m[0], "error"), line)
    return TOKENS.sub(lambda m: paint(m[0], WORDS[m[0]]), line)


SPINNER = "|/-\\"
PROCESS_ROW = re.compile(r"^(  )([>!*✓·])( river-range-[a-z-]+\.service:.*)$")


def frame_row(row, color, tick=None):
    match = PROCESS_ROW.match(row)
    if not match:
        return style_row(row, color)
    indent, marker, label = match.groups()
    if marker == ">":
        marker = SPINNER[tick % len(SPINNER)] if tick is not None else "|"
        kind = "ok"
    else:
        kind = {"*":"error", "!":"wait", "✓":"ok", "·":"neutral"}[marker]
        if marker == "!":
            marker = "*"
    if color:
        if kind in {"error","wait"} and marker == "*":
            return f"{indent}\033[{PALETTE[kind]}m{marker}{label}{RESET}"
        marker = f"\033[{PALETTE[kind]}m{marker}{RESET}"
    return indent + marker + style_row(label, color)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unit", default=UNITS[0], choices=UNITS+SYSTEM_UNITS, help="Служба для подробного журнала")
    parser.add_argument("--work", type=Path, default=Path(__file__).resolve().parents[2]/"work")
    parser.add_argument("--once", action="store_true", help="Один снимок без перерисовки")
    parser.add_argument("--color", choices=("auto","always","never"), default="auto")
    args = parser.parse_args()
    tty = sys.stdout.isatty()
    color_on = args.color == "always" or (
        args.color == "auto" and tty and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb")
    if args.once or not tty:
        print("\n".join(frame_row(row, color_on) for row in view(args.work,args.unit)))
        return
    print("\033[?1049h\033[?25l", end="", flush=True)
    seen, rows, next_poll = set(), [], 0
    try:
        while True:
            if time.monotonic() >= next_poll:
                rows = view(args.work, args.unit, seen)
                next_poll = time.monotonic() + 2
            width, height = shutil.get_terminal_size((115, 36))
            shown = rows
            if len(shown) >= height:
                n = max(1, height // 4)
                shown = shown[:max(0, height-n-2)] + ["…"] + shown[-n:]
            tick = int(time.monotonic() * 8)
            print("\033[H" + "\n".join(frame_row(row[:width-1], color_on, tick) + "\033[K"
                                         for row in shown) + "\033[J", end="", flush=True)
            time.sleep(.125 if any(PROCESS_ROW.match(row) and row[2] == ">" for row in shown) else .25)
    except KeyboardInterrupt:
        pass
    finally:
        print("\033[?25h\033[?1049l", end="", flush=True)


if __name__ == "__main__":
    main()
