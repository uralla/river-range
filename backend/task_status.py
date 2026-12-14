"""Public read-only task snapshot. Never forward process arguments or raw logs."""
from contextlib import closing
from datetime import datetime
import fcntl
import json
from pathlib import Path
import re
import sqlite3
import time

from . import monitor

TITLES = {
    "basins": "Бассейны России", "catalog": "Справочник суббассейнов",
    "water-check": "Проверка рек и озёр", "geofabrik": "Расчёт Geofabrik", "coverage": "Покрытие Geofabrik",
    "volga-build": "Сборка Волги", "planet-download": "Загрузка Planet",
    "audit": "Проверка качества", "local-rivers": "Расчёт рек",
    "local-relief": "Рельеф", "schedule": "Расчёт по расписанию", "warm": "Прогрев тайлов",
    "planet-west": "Подготовка Planet", "russia-streams": "Водотоки России",
    "relief": "Рельеф России",
}
PHASE = dict(preparing="Подготовка данных", index="Индекс водотоков", checking="Сверка файлов",
             waiting="Ожидание блокировки", ranking="Ранжирование", ranked="Ранги готовы",
             failed="Ошибки расчёта", stopped="Остановлено", map_wait="Ожидание сборки карты",
             map="Сборка карты", ready="Кандидат карты готов", copying="Подготовка GPKG",
             combining="Объединение бассейнов", tiles="Создание индекса тайлов")
GARMIN = "uralla-build-daemon.service"
JOBS = {"rivers":"Расчёт рек", "relief":"Рельеф"}
WORK = Path(__file__).resolve().parents[2] / "work"


def unit(key):
    return "river-range-" + key + ".service"


def number(value):
    try:
        n = int(value)
        return n if 0 <= n < 2**63 else None
    except (TypeError, ValueError, OverflowError):
        return None


def token(value):
    return value if isinstance(value,str) and re.fullmatch(r"[a-zA-Z0-9_+.-]{1,60}",value) else None


def date(value):
    try:
        return int(datetime.fromisoformat(value).timestamp())
    except (ValueError,TypeError,OverflowError):
        return None


def query(path, sql):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.15)) as db:
        return db.execute(sql).fetchall()


def query_jobs(work, data, now):
    path = work/"backend/server/tasks.sqlite3"
    if path.exists():
        for ident,job,state,due,detail in query(path, """SELECT id,job,state,due,detail FROM queue
            WHERE state IN ('queued','waiting','running') ORDER BY id LIMIT 20"""):
            reason = None
            if state == "waiting":
                reason = "Ждёт освобождения ресурсов"
                if "Garmin" in detail:
                    reason = "Ожидает Garmin или River Range"
                elif "окн" in detail:
                    reason = "Ожидает окна запуска"
            data["queue"].append(dict(id=ident, title=JOBS.get(job,"Задание"), state=state,
                                      retry_at=number(due) if due>now else None, reason=reason))
    for job,title in JOBS.items():
        row = monitor.read(work/f"backend/{job}-status.json")
        if row.get("status") in ("complete","failed","interrupted"):
            data["history"].append(dict(title=title, state=row["status"], at=date(row.get("finished")),
                                        seconds=number(row.get("duration_seconds"))))


def garmin(path, data, now):
    for product,state,started,finished,stage in query(path, """SELECT product,status,created_at,finished_at,
        (SELECT stage_name FROM stage_attempts s WHERE s.build_id=b.build_id ORDER BY attempt_id DESC LIMIT 1)
        FROM builds b ORDER BY (status='running') DESC, created_at DESC LIMIT 12"""):
        begin = date(started)
        end = date(finished)
        title = "Garmin · " + (token(product) or "Карта")
        if state == "running":
            data["active"].append(dict(key="garmin", title=title, phase=token(stage) or "Подготовка",
                                       seconds=number(now-begin) if begin else None))
        elif state in ("success","failed","interrupted"):
            data["history"].append(dict(title=title, state="complete" if state=="success" else state,
                                        at=end, seconds=number(end-begin) if end and begin else None))


def journal(lines):
    # Extract counters only. Unknown lines may contain paths, tokens or user data.
    events = []
    for line in lines:
        match = re.match(r"^(Привязка рек|Масок|Общие границы суббассейнов:|Этап \d+: частей|Подготовка: водотоков)\s*(\d{1,12})(?:\s*/\s*(\d{1,12}))?",line)
        basin = re.match(r"^\[(\d+)/(\d+)\] Водосбор (\d+)", line)
        if match:
            name,done,total = match.groups()
            events.append(f"{name} {done}" + (f" / {total}" if total else ""))
        elif basin:
            events.append(f"Водосбор {basin[3]} · {basin[1]} из {basin[2]}")
        elif line.startswith("Строю справочник"):
            events.append("Определение общих границ и рек")
        elif line.startswith("Отложено на 5 минут"):
            events.append("Занята блокировка, повтор через 5 минут")
        elif line.startswith("Изменений:"):
            events.append("Проверены изменения рангов")
        elif re.match(r"^(ValueError|RuntimeError|OSError|Traceback|ERROR)",line):
            events.append("Ошибка обработки, подробности в локальном журнале")
    return events[-3:]


def progress(work, key, fields):
    if key not in ("basins","geofabrik"):
        return {}
    pattern = ("national/??????" if key=="basins" else "geofabrik/??????/*")
    for path in work.glob(pattern+"/progress.json"):
        row = monitor.read(path)
        if not number(row.get("pid")) or str(row["pid"]) != fields.get("MainPID"):
            continue
        phase = row.get("map_stage") if row.get("phase")=="map" and row.get("map_stage") else row.get("phase")
        result = dict(phase=PHASE.get(phase,"Подготовка"), updated=number(row.get("updated")),
                      basin=number(row.get("current")), completed=number(row.get("completed")),
                      total=number(row.get("total")), failed=len(row.get("failed",[])))
        if phase in ("checking","ranking","waiting"):
            result.update(done=number(row.get("checked" if phase=="checking" else "completed")),
                          goal=result["total"], units="бассейнов")
        elif phase in ("combining","copying"):
            result.update(done=number(row.get("map_done")), goal=number(row.get("map_total")),units="файлов")
        return result
    return {}


def services(work, data):
    users,_ = monitor.unit_snapshot([unit(k) for k in TITLES if unit(k) not in monitor.SYSTEM_UNITS]
                                    + list(monitor.UNITS[:2]), ["--user"])
    systems,_ = monitor.unit_snapshot([*monitor.SYSTEM_UNITS,GARMIN], [])
    if not users:
        data["unavailable"].append("Службы пользователя")
    if not systems:
        data["unavailable"].append("Системные службы")
    all_units = {**systems, **users}
    for key,name in (("tunnel",unit("tunnel")),("map",unit("map")),("daemon",GARMIN)):
        state = all_units.get(name,{}).get("ActiveState")
        data["server"][key] = state if state in monitor.LIVE_STATES|{"inactive","failed"} else "unknown"
    for key,title in TITLES.items():
        name = unit(key)
        fields = all_units.get(name,{})
        if fields.get("ActiveState") not in monitor.LIVE_STATES:
            if fields.get("ActiveState") == "failed":
                data["history"].append(dict(title=title,state="failed"))
            continue
        start = number(fields.get("ActiveEnterTimestampMonotonic"))
        elapsed = number(time.monotonic()-start/1e6) if start else None
        cpu = number(fields.get("CPUUsageNSec"))
        item = dict(key=key,title=title,phase="Выполняется",seconds=elapsed,
                    memory=number(fields.get("MemoryCurrent")),cpu_seconds=cpu//10**9 if cpu else None)
        item.update(progress(work,key,fields))
        lines,_ = monitor.unit_journal(name,fields)
        item["events"] = journal(lines)
        if key in ("coverage","catalog") and item["events"]:
            m = re.search(r"(\d+) / (\d+)$",item["events"][-1])
            if m:
                item.update(done=int(m[1]),goal=int(m[2]),units="масок" if key=="coverage" else "объектов")
        data["active"].append(item)


def tiles(store, data, now):
    info = monitor.read(store/"monitor.json")
    if not 0 <= now-info.get("timestamp",0) < 10:
        raise ValueError
    stats = data["tiles"]
    for field in ("active","waiting","hit","miss","failed","http_refused"):
        stats[field] = number(info.get(field))
    edge = info.get("edge",{})
    for k,row in (("local",info.get("minute",{})),("edge",edge)):
        if k=="edge" and not 0 <= now-row.get("received",0)<75:
            continue
        stats[k] = {f:number(row.get(f)) for f in ("total","hits","errors","mean_ms","cache","saved")}
        stats[k]["day"] = {f:number((info if k=="local" else row).get("day",{}).get(f))
                           for f in ("total","hits","errors")}
    warm = monitor.read(store/"warm.json")
    for task in data["active"]:
        if task["key"]=="warm" and warm.get("state")=="running" and 0<=now-warm.get("timestamp",0)<120:
            task.update(done=number(warm.get("done")),goal=number(warm.get("total")),
                        eta=number(warm.get("eta")),units="тайлов")


SOURCE_REASONS = {
    "changed": "Geofabrik сменил MD5 во время загрузки",
    "md5": "MD5 файла не совпадает с опубликованной суммой",
    "checksum": "Некорректная контрольная сумма Geofabrik",
    "network": "Сбой сети или таймаут",
    "http": "Временная ошибка HTTP",
    "failed": "Не удалось обновить источник",
}


def sources(work, cache, data):
    for path in sorted((work/"planet-west").glob("??????/world-source.json"),reverse=True)[:3]:
        row = monitor.read(path)
        stamp = date(row.get("timestamp") or row.get("osm_timestamp"))
        data["sources"].append(dict(name="Planet "+path.parent.name, snapshot=stamp,state="local"))
    data["cache_enabled"] = (cache/"enabled").is_file()
    for path in sorted((cache/"metadata").glob("*.status")):
        if not token(path.stem):
            continue
        status = monitor.read(path)
        row = monitor.read(path.with_suffix(".json"))
        action = status.get("action")
        if action in ("checking", "retry", "downloading"):
            try:
                with (cache/"locks"/path.stem).open("r") as lock:
                    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    action = "interrupted"
            except OSError:
                pass
        if action not in ("interrupted","retry","checking","downloading","updated","reused","local","downloaded","error"):
            action = "unknown"
        extra = {}
        attempt, attempts = number(status.get("attempt")), number(status.get("attempts"))
        if attempt and attempts and attempt <= attempts <= 10:
            extra.update(attempt=attempt, attempts=attempts)
        if action in ("retry","error","checking","downloading"):
            reason = SOURCE_REASONS.get(token(status.get("reason")))
            if reason:
                extra["reason"] = reason
        if action == "retry":
            extra["retry_at"] = number(status.get("retry_at"))
        data["sources"].append(dict(name=path.stem,snapshot=date(row.get("timestamp")), **extra,
                                    checked=number(row.get("checked")),size=number(row.get("size")),state=action))


def recent_units():
    """Transient systemd --collect units disappear after exit. Use manager events only."""
    items, starts = [], {}
    text,_ = monitor.command("journalctl","--user","--no-pager","-o","json",
        "--output-fields=MESSAGE,USER_UNIT","--since=7 days ago","-n","120",
        "_COMM=systemd","--grep=river-range-")
    # journalctl --grep -n may return the newest event first. Pair only
    # chronological starts and stops from the same boot.
    events = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
            msg = row["MESSAGE"]
            stamp = int(row["__REALTIME_TIMESTAMP"])
            key = re.search(r"river-range-([a-z-]+)\.service",row.get("USER_UNIT") or msg)[1]
        except (ValueError,TypeError,KeyError):
            continue
        if key not in TITLES or key in ("local-rivers","local-relief"):
            continue
        events.append((stamp,row.get("_BOOT_ID"),key,msg))
    for stamp,boot,key,msg in sorted(events,key=lambda event:event[0]):
        when = stamp//1000000
        if msg.startswith("Started "):
            starts[boot,key] = when
            continue
        if "Failed with result" in msg:
            status = "failed"
        elif msg.startswith("Stopped "):
            status = "interrupted"
        elif "Deactivated successfully" in msg or msg.startswith("Finished "):
            status = "complete"
        else:
            continue
        start = starts.pop((boot,key),None)
        if items and not start and items[-1]["title"]==TITLES[key] and when-items[-1]["at"]<=1:
            if status=="interrupted":
                items[-1]["state"]=status
            continue
        items.append(dict(title=TITLES[key],at=when,state=status,seconds=number(when-start) if start is not None else None))
    return items[-15:]


def resources(work):
    fields = list(map(int,Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    total, idle = sum(fields), sum(fields[3:5])
    prev = monitor.STATS.get("web_cpu")
    monitor.STATS["web_cpu"] = total,idle
    load = round(100*(1-(idle-prev[1])/(total-prev[0])),1) if prev and total>prev[0] else None
    ram = {line.split(":")[0]:int(line.split()[1])*1024 for line in
           Path("/proc/meminfo").read_text().splitlines() if line.startswith(("MemTotal:","MemAvailable:"))}
    disks = monitor.disks(work)
    return dict(cpu_percent=load, ram_used=ram["MemTotal"]-ram["MemAvailable"], ram_total=ram["MemTotal"],
                disks=disks, **{name.lower()+"_free": row.get("free") for name, row in disks.items()})


def sample(work, store, cache=Path("/mnt/nod/geofabrik"), garmin_db=Path("/mnt/nod/garmin_dev/state/history.sqlite3")):
    now = int(time.time())
    data = dict(schema=1, generated_at=now, active=[], queue=[], history=[], tiles={}, server={},
                sources=[], unavailable=[])
    for title,fn,args in (("Службы",services,(work,data)),("Очередь",query_jobs,(work,data,now)),
                          ("Garmin",garmin,(garmin_db,data,now)),("Тайлы",tiles,(store,data,time.time())),
                          ("Источники",sources,(work,cache,data))):
        try:
            fn(*args)
        except (OSError,ValueError,TypeError,KeyError,AttributeError,sqlite3.Error):
            data["unavailable"].append(title)
    data["active_count"] = len(data["active"])
    try:
        data["server"].update(resources(work))
    except (OSError,ValueError,KeyError):
        data["unavailable"].append("Ресурсы")
    return data


def collect(server, stop):
    history, refresh = [], 0
    while not stop.is_set():
        try:
            if time.monotonic() >= refresh:
                history, refresh = recent_units(), time.monotonic()+30
            data = sample(WORK, server.tiles.store)
            data["history"].extend(history)
            data["history"].sort(key=lambda row:row.get("at") or 0,reverse=True)
            server.task_report = json.dumps(data,ensure_ascii=False,allow_nan=False).encode()
        except Exception as exc:
            print("Монитор задач:",type(exc).__name__,flush=True)
        stop.wait(4)
