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

BASINS = "river-range-basins.service"
UNITS = ("river-range-map.service", "river-range-tunnel.service", "river-range-volga-build.service", BASINS, "river-range-preview-jobs.service",
         "river-range-planet-download.service", "river-range-audit.service",
         "river-range-local-rivers.service", "river-range-local-relief.service",
         "river-range-schedule.service", "river-range-warm.service", "river-range-water-check.service")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
STATS = {}
SYSTEM_UNITS = ("river-range-planet-west.service", "river-range-russia-streams.service", "river-range-relief.service")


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
    if path in STATS and stamp - STATS[path][0] < 120:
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
        value = json.loads(path.read_text())
        return value if isinstance(value,dict) else {}
    except (OSError, ValueError):
        return {}


def current(work):
    env = Path.home()/".config/river-range/map.env"
    try:
        raw = env.read_text().strip()
        run = Path(raw.removeprefix("RR_RUN="))
        if raw.startswith("RR_RUN=/") and run.resolve().is_relative_to(work.resolve()):
            return run.resolve()
    except (OSError, RuntimeError):
        pass
    return (work/"current").resolve()


def records(work):
    folder = current(work)
    if folder.is_dir():
        info = read(folder/"index/monitor.json")
        stamp = info.get("timestamp")
        live = (isinstance(stamp,(int,float)) and 0 <= time.time()-stamp < 8
                and info.get("port") == 18776)
        yield folder, info, live


def breakdown(data):
    names = {"401":"401 вход", "404":"404 нет файла", "499":"499 отмена",
             "503":"503 недоступно", "4xx":"др. 4xx", "5xx":"др. 5xx", "unknown":"без кода"}
    values = data.get("codes",{})
    return " · ".join(f"{label} {values[k]}" for k,label in names.items() if values.get(k))


def warm_rows(warm, now):
    state = warm.get("state")
    label = {"running":"подготовка", "failed":"ошибка", "stopped":"остановлено",
             "complete":"готово"}.get(state,"—")
    fresh = now-warm.get("timestamp",0) <= 120
    if state=="running" and not fresh:
        label = "нет свежих данных"
    done,total = warm.get("done",0),warm.get("total",0)
    percent = f"{100*done/total:.1f}%" if total else "—"
    rows = [f"  z6–8 · {label} · {done}/{total} ({percent}) · {warm.get('tile','')}"]
    if state=="running" and fresh and "per_min" in warm:
        eta = warm.get("eta")
        text = "сбор данных"
        if eta is not None:
            minutes,seconds = divmod(eta,60)
            text = f"≈ {minutes//60}:{minutes%60:02}:{seconds:02}"
        rows.append(f"  {warm['per_min']:.1f} тайлов/мин · осталось {text} · ранее готово {warm['existing']}")
    if warm.get("error"):
        rows.append("  Последняя ошибка подготовки: "+warm["error"])
    return rows


def minute(label, values):
    total = values["total"]
    hits = values["hits"]
    ratio = f"{100*hits/total:.0f}%" if total else "—"
    return (f"  {label} · {total}/мин · HIT {hits} ({ratio}) · "
            f"{values['mean_ms']} мс · HTTP ≥400 {values['errors']}")


def daily(label,data,edge=False):
    total = data["total"]
    ratio = f'{100*data["hits"]/total:.1f}%' if total else "—"
    size = " · "+human(data["saved"]) if edge and data["saved"]>=0 else ""
    return (f'  24 ч · {label} · {total} запросов · HIT {data["hits"]} ({ratio})'
            f' · HTTP ≥400 {data["errors"]}{size}')


def tile_rows(work):
    rows = ["КАРТА / ТАЙЛЫ  ·  uralla.ru/river-range/"]
    for folder, info, live in records(work):
        meta = read(folder/"http/current.json")
        rows.append(f"  {meta.get('release','?')}  ·  {folder.name}  ·  127.0.0.1:18776")
        if not live:
            rows.append("  Нет свежего отчёта от службы карты")
            return rows
        rows.append(f"  Запросов {len(info['requests'])} · строится {info['active']} · с запуска "
                    f"HIT {info['hit']} MISS {info['miss']} ошибок {info['failed']}")
        if "waiting" in info:
            rows.append(f"  Очередь {info['waiting']} · ждут тот же тайл {info['joined']} · "
                        f"объединено {info['shared']} · повторов {info['retries']}")
        if "http_refused" in info:
            rows.append(f"  Отказы с запуска · лимит HTTP {info['http_refused']} · очередь полна {info['refused']}")
        if info.get("minute"):
            rows.append(minute("exje-bkp",info["minute"]))
        edge = info.get("edge",{})
        age = time.time()-edge.get("received",0)
        if 0 <= age < 75:
            rows.append(minute("exje",edge))
            saved = human(edge["saved"]) if edge["saved"]>=0 else "нет измерений"
            cache = human(edge["cache"]) if edge["cache"]>=0 else "—"
            rows.append(f"  Nginx {cache} · выдано из HIT за минуту {saved} · отчёт {age:.0f} с назад")
        else:
            rows.append("  exje · нет свежих метрик Nginx")
        if info.get("day"):
            rows.append(daily("exje-bkp",info["day"]))
        if 0<=age<75 and edge.get("day"):
            rows.append(daily("exje",edge["day"],True))
        warm = read(folder/"index/warm.json")
        if warm:
            rows.extend(warm_rows(warm,time.time()))
        for label,values in (("exje-bkp",info),("exje",edge if 0<=age<75 else {})):
            for period,bucket in (("1 мин",values.get("minute",values)),("24 ч",values.get("day") or {})):
                details=breakdown(bucket)
                if details:
                    rows.append(f"  {label} · {period} · {details}")
        for err in info.get("last_errors",[])[:4]:
            rows.append(f"  Последняя ошибка {datetime.fromtimestamp(err['at']):%H:%M:%S} "
                        f"{err['tile']} · {err['reason']}")
        count, n = files(folder/"index/cache")
        pre, p = files(folder/"http/river-tiles")
        rows.append(f"  Локально · готовые {pre} / {human(p)} · кэш {count} / {human(n)}")
        for req in (info["requests"][:5] or info["recent"][:5]):
            rows.append(f"      {req['method']} {req['tile']} "
                        f"{req.get('result') or req.get('code') or 'в работе'}  {req['seconds']:.3f} с")
        return rows
    return rows + ["  Не задан выпуск или каталог недоступен"]


def disks(work):
    result = {}
    for label, path in (("SSD", "/"), ("NOD", work), ("GDI", "/mnt/GDI")):
        try:
            if label == "GDI" and not os.path.ismount(path):
                result[label] = dict(state="unmounted")
                continue
            usage = shutil.disk_usage(path)
            capacity = usage.used + usage.free
            if capacity <= 0 or usage.total <= 0:
                raise ValueError
            # As in df, reserved blocks are unavailable to the service account.
            percent = 100 * usage.used / capacity
            state = "critical" if percent > 95 else "warning" if percent > 90 else "ok"
            result[label] = dict(free=usage.free, total=usage.total,
                                 percent=round(percent, 1), state=state)
        except (OSError, ValueError):
            result[label] = dict(state="unavailable")
    return result


def disk_rows(work):
    for label, disk in disks(work).items():
        state = disk["state"]
        if "free" not in disk:
            yield label + (" · не подключён" if state == "unmounted" else " · нет данных")
            continue
        level = {"ok":"", "warning":" · мало места", "critical":" · критично"}[state]
        yield (f"{label} · свободно {human(disk['free'])} / {human(disk['total'])}"
               f" · занято {disk['percent']:.1f}%{level}")


def resources(work):
    rows = []
    try:
        mem = {p[0].rstrip(":"):int(p[1])*1024 for p in (l.split() for l in Path("/proc/meminfo").read_text().splitlines())}
        fields = list(map(int,Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
        total, idle = sum(fields), sum(fields[3:5])
        prev = STATS.get("cpu")
        STATS["cpu"] = total,idle
        load = f"{100*(1-(idle-prev[1])/(total-prev[0])):.0f}%" if prev and total>prev[0] else "—"
        rows.append(f"CPU {load} · RAM {human(mem['MemTotal']-mem['MemAvailable'])} / {human(mem['MemTotal'])}")
    except (OSError,KeyError,ValueError):
        rows.append("Ресурсы недоступны")
    rows.extend(disk_rows(work))
    return rows


def sources(work):
    rows = []
    cfg = read(work.parent/"backend-config.json")
    pbf = Path(cfg.get("pbf","/mnt/nod/garmin_dev/input/russia-latest.osm.pbf"))
    for path in [pbf, *sorted((work/"planet-west").glob("*/planet-*.osm.pbf"),reverse=True)[:2]]:
        try:
            st = path.stat()
            rows.append(f"  {path.name} · {human(st.st_size)} · изменён {datetime.fromtimestamp(st.st_mtime):%d.%m.%Y %H:%M}")
        except OSError:
            rows.append(f"  Нет {path}")
    for manifest in sorted((work/"planet-west").glob("*/world-source.json"),reverse=True)[:2]:
        source = read(manifest)
        rows.append(f"  Мировые водотоки {manifest.parent.name} · {source.get('timestamp') or source.get('osm_timestamp') or manifest.name}")
    return rows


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
              "MemoryCurrent", "InvocationID","ActiveEnterTimestampMonotonic")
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


def basin_rows(work, fields):
    """Only sample the latest snapshot; avoid walking thousands of basin directories."""
    try:
        paths = (work / "national").glob("[0-9]" * 6 + "/progress.json")
        path = max(paths, key=lambda p:p.stat().st_mtime_ns, default=None)
        if path is None:
            return []
        data = read(path)
        phase = data.get("phase")
        pid = fields.get("MainPID")
        live = fields.get("ActiveState") in LIVE_STATES
        if live and pid and str(data.get("pid")) != str(pid):
            return ["  Водосборы · запуск"]
        label = {"preparing":"подготовка", "index":"индекс водотоков",
                 "checking":"сверка готовых файлов", "waiting":"ожидание блокировки",
                 "ranking":"ранжирование", "ranked":"ранги готовы", "failed":"с ошибками",
                 "stopped":"остановлено", "map_wait":"ожидание сборки карты",
                 "map":"сборка карты", "ready":"кандидат карты готов"}.get(phase,"последний отчёт")
        if not live and phase in {"preparing","index","checking","waiting","ranking","map","map_wait"}:
            label = "последний этап · " + label
        title = f"  Водосборы {path.parent.name} · {label}"
        if data.get("current"):
            title += f" · ID {data['current']}"
        if data.get("fd_used") is not None:
            title += f" · FD {data['fd_used']}/{data.get('fd_limit') or '∞'}"
        rows = [title]
        total = int(data.get("total",0))
        if total and phase == "checking":
            rows.append(f"  Проверено {data['checked']}/{total} · сохранено {data['completed']}")
        elif total and "completed" in data:
            done = int(data["completed"])
            errors = len(data.get("failed",[]))
            rows.append(f"  Готово {done}/{total} ({100*done/total:.1f}%) · пустых {data.get('empty',0)}"
                        f" · из прошлых запусков {data.get('reused', '—')} · ошибок {errors}"
                        f" · осталось {max(0,total-done-errors)}")
        if data.get("error"):
            rows.append("  Последняя ошибка: " + str(data["error"])[:160])
        return rows
    except (OSError,ValueError,TypeError,KeyError):
        return ["  Водосборы · отчёт недоступен"]


def view(work, unit, seen=None, mode="main"):
    if mode == "tiles":
        return [CONTROL.sub(" ", line) for line in tile_rows(work)]
    output = [f"River Range • {datetime.now().astimezone():%H:%M:%S}", *resources(work),
              "СЛУЖБЫ / РАСЧЁТЫ · память всей службы"]
    users, user_err = unit_snapshot(UNITS, ["--user"])
    systems, system_err = unit_snapshot(SYSTEM_UNITS, [])
    snapshot = {**users, **systems}
    if mode == "processes" and unit == UNITS[0]:
        unit = next((name for name in (*UNITS[2:],*SYSTEM_UNITS)
                     if snapshot.get(name,{}).get("ActiveState") in LIVE_STATES|{"failed"}),unit)
    lines, journal_err = unit_journal(unit, snapshot.get(unit, {}))
    for name in (*UNITS, *SYSTEM_UNITS):
        fields = snapshot.get(name, {})
        state = fields.get("ActiveState")
        if name not in (unit,*UNITS[:2]) and state in (None,"inactive"):
            if mode != "processes" or not fields.get("InvocationID","").strip("0"):
                continue
        if name == unit:
            history = lines
        elif state in LIVE_STATES or state == "failed" or not fields or mode != "processes":
            history = []
        else:
            history, _ = unit_journal(name, fields)
        marker = process_marker(state, fields.get("Result"), bool(history), last_outcome(history))
        status = {">":"работает", "*":"сбой", "✓":"завершено без ошибки",
                  "!":"остановлен", "·":"нет данных" if not state else "не запущен"}[marker]
        selected = " [журнал]" if name == unit else ""
        started = fields.get("ActiveEnterTimestampMonotonic","")
        if state=="active" and started.isdigit() and int(started):
            minutes, seconds = divmod(max(0,int(time.monotonic()-int(started)/1e6)),60)
            status = f"{minutes//60}:{minutes%60:02}:{seconds:02}"
        output.append(f"  {marker} {name}: {state or '?'}/{fields.get('SubState','?')}"
                      f"  {status} PID {fields.get('MainPID','—')} RAM {human(fields.get('MemoryCurrent'))}"
                      f"  CPU {cpu(fields.get('CPUUsageNSec'))} {selected}")
    output += basin_rows(work, users.get(BASINS, {}))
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
    if mode != "processes":
        output += tile_rows(work)[:8]
    else:
        output += sources(work)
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

    if line.startswith(("SSD · ", "NOD · ", "GDI · ")):
        if line.endswith("критично"):
            return paint(line, "error")
        if line.endswith(("мало места", "не подключён", "нет данных")):
            return paint(line, "wait")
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
    parser.add_argument("--mode", choices=("main","tiles","processes"),default="main")
    parser.add_argument("--once", action="store_true", help="Один снимок без перерисовки")
    parser.add_argument("--color", choices=("auto","always","never"), default="auto")
    args = parser.parse_args()
    tty = sys.stdout.isatty()
    color_on = args.color == "always" or (
        args.color == "auto" and tty and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb")
    if args.once or not tty:
        print("\n".join(frame_row(row, color_on) for row in view(args.work,args.unit,mode=args.mode)))
        return
    print("\033[?1049h\033[?25l", end="", flush=True)
    seen, rows, next_poll = set(), [], 0
    try:
        while True:
            if time.monotonic() >= next_poll:
                rows = view(args.work, args.unit, seen, args.mode)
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
