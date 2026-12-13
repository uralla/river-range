"""Local controls for the deployed services. Only named operations are exposed."""
from pathlib import Path
import subprocess

import manager
import monitor

ROOT = manager.REPO
MAP, TUNNEL, VOLGA = monitor.UNITS[:3]
PLANET = monitor.SYSTEM_UNITS[0]


def service(name):
    return {
        "1": ("Состояние", ("systemctl","--user","status",name,"--no-pager")),
        "2": ("Запустить", ("systemctl","--user","start",name)),
        "3": ("Перезапустить", ("systemctl","--user","restart",name)),
        "4": ("Остановить", ("systemctl","--user","stop",name)),
        "5": ("Журнал", ("journalctl","--user","-u",name,"-n","50","--no-pager")),
    }


def rr(*args):
    return ("rrctl", *args)


def maintenance(action):
    return ("/usr/bin/python3","-u","tools/workspace.py",action)


def job(name, *args):
    return ("systemd-run","--user","--unit="+name,"--collect","--service-type=exec",
            "--working-directory="+str(ROOT),"-p","Nice=12",*args)


PAGES = {
    "main": ("МЕНЮ", {
        "1": ("Процессы","processes"), "2": ("Тайлы","tiles"),
        "3": ("Карта","map"), "4": ("SSH-туннель","tunnel"),
        "5": ("OSM / Planet","osm"), "6": ("Расчёт рек","rivers"),
        "7": ("Рельеф","relief"), "8": ("Выпуски","releases"),
        "9": ("Качество","quality"), "10": ("Очередь","queue"),
        "11": ("Обслуживание","maintenance"), "12": ("Диагностика","logs"),
    }),
    "processes": ("ПРОЦЕССЫ", {"1": ("Снимок", rr("monitor","--mode","processes","--once"))}),
    "tiles": ("ТАЙЛЫ", {
        "1": ("Проверить карту", maintenance("verify")),
        "2": ("Подготовить z6–8", ("bash","deploy/warm-volga.sh")),
        "3": ("Остановить подготовку", ("bash","deploy/warm-volga.sh","stop")),
        "4": ("Журнал подготовки", ("journalctl","--user","-u","river-range-warm.service","-n","25","--no-pager")),
    }),
    "map": ("КАРТА", service(MAP)), "tunnel": ("SSH-ТУННЕЛЬ", service(TUNNEL)),
    "osm": ("ИСТОЧНИКИ", {
        "1": ("Снимки и размеры",("sources",)),
        "2": ("Скачать Planet вручную", job("river-range-planet-download.service",
              "/usr/bin/python3","-u",str(ROOT/"tools/prepare_planet.py"),"--snapshot","latest","--world-only")),
        "3": ("Журнал загрузки", ("journalctl","--user","-u","river-range-planet-download.service","-n","50","--no-pager")),
        "4": ("Журнал системной загрузки", ("journalctl","-u",PLANET,"-n","50","--no-pager")),
        "5": ("Общий кэш Geofabrik", ("geofabrik",)),
        "6": ("Проверить охват без PBF", job("river-range-coverage.service",
              "/usr/bin/python3", "-u", str(ROOT/"tools/geofabrik.py"))),
        "7": ("Журнал охвата", ("journalctl","--user","-u","river-range-coverage.service","-n","25","--no-pager")),
    }),
    "rivers": ("РАСЧЁТ РЕК", {
        "1": ("Волга из сохранённых рангов",job(VOLGA,"/bin/bash",str(ROOT/"deploy/build-volga.sh"),"channels")),
        "2": ("Волга из waterways.gpkg",job(VOLGA,"/bin/bash",str(ROOT/"deploy/build-volga.sh"),"full")),
        "3": ("Журнал Волги",("journalctl","--user","-u",VOLGA,"-n","60","--no-pager")),
        "4": ("Россия из Garmin",rr("run","rivers")),
        "5": ("Журнал России",rr("logs","rivers")),
    }),
    "relief": ("РЕЛЬЕФ", {
        "1": ("Подготовить",rr("run","relief")), "2": ("Опубликовать в map-http",rr("publish-relief")),
        "3": ("Журнал",rr("logs","relief")),
    }),
    "releases": ("ВЫПУСКИ", {
        "1": ("Список и активный выпуск",("releases",)),
        "2": ("Проверить активный",maintenance("verify")),
        "3": ("Сравнение рангов",("comparison",)),
    }),
    "quality": ("КАЧЕСТВО", {
        "1": ("Аудит Волги",job("river-range-audit.service","/bin/bash",str(ROOT/"deploy/audit-volga.sh"))),
        "2": ("Журнал аудита",("journalctl","--user","-u","river-range-audit.service","-n","40","--no-pager")),
        "3": ("Проверить карту",maintenance("verify")),
    }),
    "queue": ("ОЧЕРЕДЬ РАСЧЁТОВ", {
        "1": ("Состояние",rr("server","status")), "2": ("Запустить очередь",rr("server","start")),
        "3": ("Остановить очередь",rr("server","stop")), "4": ("Добавить Россию",rr("server","submit","rivers")),
        "5": ("Добавить рельеф",rr("server","submit","relief")),
    }),
    "maintenance": ("ОБСЛУЖИВАНИЕ", {**{
        str(i): (label,maintenance(action)) for i,(label,action) in enumerate((
            ("Инвентаризация","plan"),("Перенос Волги","prepare"),("Проверка","verify"),
            ("В карантин","retire"),("Вернуть из карантина","restore"),
            ("Откат карты","rollback"),("Удалить карантин","purge")),1)},
        "8": ("План старых карт", maintenance("plan")+("--legacy-tiles",)),
        "9": ("Старые карты в карантин", maintenance("retire")+("--legacy-tiles",)),
        "10": ("Вернуть старые карты", maintenance("restore")+("--legacy-tiles",)),
        "11": ("Удалить старые карты", maintenance("purge")+("--legacy-tiles",)),
    }),
    "logs": ("ДИАГНОСТИКА", {
        "1": ("Проверка окружения",rr("doctor")), "2": ("Настроить окружение",("bash","deploy/install-local.sh")),
        "3": ("Результаты",rr("status")), "4": ("Планировщик",rr("daemon","status")),
        "5": ("Отключить расписание",rr("daemon","stop")),
        "6": ("Включить расписание России",rr("daemon","start")),
        "7": ("Журнал планировщика",rr("logs","daemon")),
    }),
}


def execute(config, work, command):
    cmd = command[0]
    if cmd == "geofabrik":
        root = Path("/mnt/nod/geofabrik")
        if not (root/"enabled").is_file():
            print("Общий кэш отключён")
            return
        return subprocess.run(["/usr/bin/python3", root/"git/sources.py", "status"]).returncode
    if cmd == "sources":
        print(*monitor.sources(work),sep="\n")
        return
    if cmd == "releases":
        print("Активный выпуск",monitor.current(work))
        for folder in sorted((work/"releases").glob("*")):
            print(folder.name,monitor.read(folder/"http/current.json").get("release",""))
        return
    if cmd == "comparison":
        data = monitor.read(monitor.current(work)/"data/comparison.json")
        print(str(data)[:3000] if data else "Отчёт не найден")
        return
    if cmd == "rrctl":
        if command[1]=="monitor":
            command = (str(ROOT/"rrctl"),*command[1:],"--work",str(work))
        elif not config.is_file():
            print("Сначала настройте окружение в меню 12 → 2.")
            return
        else:
            command = (str(ROOT/"rrctl"),"--config",str(config),*command[1:])
    if (cmd in ("systemd-run","systemctl","bash") or
            cmd=="/usr/bin/python3" and command[3] not in ("plan","verify","purge") or
            cmd=="rrctl" and any(v in command for v in ("run","start","stop","submit","publish-relief"))):
        print(" ".join(command))
        if input("Выполнить? [да/нет] ").strip().lower() not in ("да","yes"):
            return
    proc = subprocess.run(command, cwd=ROOT, check=False)
    if proc.returncode:
        print("Код завершения",proc.returncode)
