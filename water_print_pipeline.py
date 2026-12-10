#!/usr/bin/env python3
"""Автономный расчёт рек для печатной карты. Python 3.9+, WSL/Linux/macOS.
Весь код этапов встроен в этот файл. См. --guide и --help.
"""
import argparse,base64,hashlib,json,math,os,platform,shutil,subprocess,sys,time,zlib
from pathlib import Path

GUIDE = r'''
РЕКИ ДЛЯ ПЕЧАТНОЙ КАРТЫ — АВТОНОМНЫЙ КОМПЛЕКТ

WSL:
  cd /mnt/g/ural
  /usr/bin/python3 water_print_pipeline.py ural-water-new.gpkg
Mac:
  cd /Volumes/Ventoy/ural
  python3 water_print_pipeline.py ural-water-new.gpkg

Если рядом ровно один исходный .gpkg, имя можно не указывать.
При нескольких GPKG укажите нужный явно. Папки результатов не просматриваются
при поиске исходника. Исходник никогда не изменяется.

Что принимается:
- Наш исходный ural-water-new.gpkg с lines__water_lines.
- Обычный OSM-GPKG с линейным слоем и полем waterway либо OGR other_tags.
- Географические или проецированные координаты с корректно заданной CRS.
Слой выбирается автоматически, при неоднозначности используйте --layer ИМЯ.
При нескольких линейных слоях скрипт не смешивает их и не добавляет дубли
из relations. Поддержаны river, stream, canal, ditch, drain.
Полигональные воды не входят в этот процесс. Без тегов водотоков или без
определённой CRS скрипт остановится и объяснит причину. Исходная подробная
геометрия предпочтительна: генерализованный исходник не восстановит потерянные
узлы соединения. Вход должен быть OSM-сетью с направлением по порядку вершин.

Четыре результата сохраняются отдельно:
  01-ranked/01-ranked.gpkg       рассчитанный индекс; слой osm_segments
  02-merged/02-merged.gpkg       объединение; слой water_lines_merged
  03-generalized/03-generalized.gpkg  генерализация; слой water_lines_merged
  04-final.gpkg                 чистый файл для макета; слой water_lines_merged
Для расчёта по водоразделам передайте --basins ПОЛИГОНЫ.gpkg.
При нескольких регионах одного уровня повторите --basins.
Поле толщины — river_index. Больше индекс = толще линия.
В финале fid, geom, name, waterway, river_index, intermittent и basin_id при расчёте по водоразделам.
Ручьи не участвуют в расчёте и сохраняются с river_index=1.
Каналы, канавы, дренаж сохраняются с NULL river_index; оформляйте их отдельно.
Генерализация по умолчанию 10 м (0,1 мм для 1:100000); --tolerance изменяет допуск.
Геометрия проверяется между этапами; фиксация узлов предотвращает отрыв притоков.
Если упрощение меняет пересечение с соседним руслом, исходная линия сохраняется.

Результаты по умолчанию рядом с исходником: ИМЯ-water-print-10m/.
Можно явно задать --output /путь/к/новой/папке.
Для продолжения после остановки повторите ту же команду. Вершины, разделение,
расчёт и последующие этапы имеют контрольные точки. Целостность завершённых
результатов проверяется по SHA-256. Незавершённый этап пересчитывается;
его старый результат сохраняется в incomplete. Удалять его можно после успеха.
После изменения исходника, допуска, версии кода используйте новую --output.
Не редактируйте промежуточные файлы, пока используете их для продолжения.

Окружение:
Сначала проверяются имеющиеся Python/Shapely/pyproj. Если нужно, создаётся
отдельный venv в water-print-tools рядом со скриптом и устанавливаются пакеты.
Системные Python-библиотеки не меняются. Для установки зависимостей впервые
нужен интернет. Если в Debian/Ubuntu не установлен python3-venv, скрипт может
вызвать sudo apt-get: терминал запросит ваш пароль. Ввод пароля не сохраняется.
Сам Python 3.9+ должен уже запускаться; установите его отдельно, если его нет.
На Windows используйте WSL. Активация venv вручную не требуется.

Без интернета:
  python3 water_print_pipeline.py --prepare-offline
Эта команда заранее проверит окружение и скачает колёса Python-библиотек
в water-print-tools для текущей ОС, архитектуры и версии Python.
После этого сохраняйте скрипт вместе с папкой water-print-tools и запускайте:
  python3 water_print_pipeline.py territory.gpkg --offline
Если окружение уже настроено, обычные повторные расчёты тоже не требуют сети.
Кэш Mac не заменяет кэш WSL: подготовьте его отдельно в каждой среде.
На другую машину перенесите скрипт и wheelhouse в water-print-tools; venv
при необходимости будет создан заново. Совместимые Python и python3-venv
нужны и при полностью отключённом интернете.

HydroRIVERS:
В принятом алгоритме ИНДЕКС СЧИТАЕТСЯ ПО OSM, HydroRIVERS НЕ участвует.
Его папки необязательны. Скрипт лишь проверяет метаданные найденных наборов
и записывает hydrorivers-inventory.json. --hydro-root задаёт папку поиска.
Автоматического переноса порядка рек или исправления направлений нет.

Алгоритм:
Участки между общими вершинами → уникальная накопленная длина сети →
raw index = 1 + floor(log2(max(накопленная длина в км, 1))) → выравнивание
локальных рукавов и передача индекса вниз. Направленные циклы сворачиваются,
затронутые участки помечаются в подробном результате. Это картографический
индекс, а не расход воды или расстояние до моря. Ошибки OSM не исправляются.
При объединении нужны одинаковые имя/тип/индекс и однозначная последовательная
связь. Безымянные линии объединяются только через узлы с одним входом/выходом.
Генерализация не проверяет русла относительно полигонов берегов.

Диагностика без расчёта:
  python3 water_print_pipeline.py territory.gpkg --check-only
Самопроверка на маленьких данных (создаёт и удаляет временные файлы):
  python3 water_print_pipeline.py --self-test
Полный лог — pipeline.log, итоговые числа — process-summary.json в результатах.
Для работы не нужны ChatGPT, API-ключи или внешние сервисы расчёта.
'''
BUNDLE_SHA256 = '5236bf629ab54376e8417f3612133d1d010d1837b1c3d1735508a1a4ba4eaa4c'
BUNDLE=(
    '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'
    '1mm4dGo94QG0DPPsLpPploDL/FBLAV0DVQ3UmZHCWm7OK4RgX1X29lxltcnN14B22i+yVQjWrcKCsblsTmSdhjOWz/tv8KWKf/E+'
    'FX/h2TrcDZMwJ5R3lsJK/FEU15FFXm440yTY2Q8WiW3O+SS0KQo8NtmSCXU0O+j/Z42CaAw4rQypKi4VuQ4SpOVMDU43kLuJtVDJ'
    'kOLQo4NQmMmxXwGeT+C4rCQcBOPBfByQETbscDRA+21pLld7bbnKQA4v8DGbI6fIg11F3B4iReTdT+OJtxukaBbnxakHl7NHH4BK'
    'Z5O3Uw3n9pH3lEwU0/3EL5FDm+Z8Vebid45xi9iCO3PyYxCbsDEhpzMdccnrQe4DrKUvfe5ef73hfudV1Rt8ev3iwnYlvpONxaMR'
    'AKt/ebkDKK7pXbyM///KxW4HCna1ewNX1JnGxk3BONa3r7CFBY4ISnR9X1r4vp7/UOcPpsCOxk3YWmqaFk3gne++aSFStsgbVIdN'
    'vqoY+c0niP56uI0ON75sA8LEoXgwFEA8cBLa+Mu/lLXwwO/H8djBhr5TP7pc5//c9r7x/qJ8X0Dx8LEpPrao7Yu50YlC9RH/pxvD'
    '76MDLtqshP4wOtiPh9Sd1zA7gnKp31xGNvcBiWy5HiIwp0F3FH7az39q4qec7PyMS5Ut1EVjvjRSv9nKy5qR3/I73aI7m3YFUP9l'
    'TiFcXRrxLhgg3mpqhC6P7/ISrk6Zo4TV4Ya7WLxkFpdaZbbELz6L3Wg8xK787Ni0hX0y3VVDh4q4pWPlguZIyw7E3Uk6n07JcYIO'
    'hRLf2EinOEweyvgQ1CR0LEbEp97V8MbwnE+qKcJe5d2FR1NAp2Hm90nnUHkEGMOXOFEKj1i6wgXH8aQBTOwM/oknTfzV9PeDKboI'
    '7NaSADc4hZsw8Jb6cgK7Pn1MgaJwsPwKVncvNN2lpeYyfRrEqUMvl/THpnjkitDbCnYuKhrDbi69svoqHLbLtctcBe0SeEjpe8mM'
    'aNcGUaF1b9clRxYSzpVL1f4qK/urrOyvsrK/ysr+Kiv7q6zsr7Kyv8rK/ior+6us7K+ysv/dZWUqXM9uAKDjJPGhQiYvofWZZ02A'
    'YSdGV/ycxezo4VnKldLS7KoF/zaB6UaTHf9qTdhCDCOgYxE03HY8n+3EFR9ldWAb4PNVZGcx3hfWyb/qHwMxK+lg5b6FM9DhxZt7'
    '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'
)

def log(*a):print(*a,flush=True)
PROBE = r'''import json,sys,sqlite3
import shapely,pyproj
from shapely.geometry import LineString
from pyproj import Transformer
assert sys.version_info >= (3,9)
assert int(shapely.__version__.split('.')[0])>=2
assert tuple(map(int,pyproj.__version__.split('.')[:2])) >= (3,6)
assert LineString([(0,0),(1,1)]).is_simple
Transformer.from_crs(4326,3857,always_xy=True).transform(58,54,errcheck=True)
c=sqlite3.connect(':memory:');c.execute('create virtual table t using rtree(id,a,b,c,d)');c.close()
print(json.dumps({'python':sys.executable,'version':list(sys.version_info[:2]),'shapely':shapely.__version__,'pyproj':pyproj.__version__}))
'''
def probe(exe):
    try:
        p=subprocess.run([str(exe),'-c',PROBE],capture_output=True,text=True,timeout=60)
        return json.loads(p.stdout) if p.returncode==0 else None
    except (OSError,ValueError,subprocess.TimeoutExpired):return None

def ensure_runtime(tools,args):
    key='%s-%s-py%d%d'%(platform.system().lower(),platform.machine().lower(),sys.version_info.major,sys.version_info.minor)
    home=tools/key;home.mkdir(parents=True,exist_ok=True);venv=home/'venv';wheels=home/'wheelhouse'
    local=venv/'bin/python';selected=None;info=None
    for candidate in (local,Path(sys.executable),Path.home()/'.venvs/ural-water/bin/python'):
        if candidate.exists():
            result=probe(candidate)
            if result and result['version']==list(sys.version_info[:2]):selected=candidate;info=result;break
    if selected is None:
        if not local.exists() or not (venv/'pyvenv.cfg').is_file():
            log('Создание отдельного Python-окружения:',venv)
            p=subprocess.run([sys.executable,'-m','venv',str(venv)])
            if p.returncode:
                if args.offline:raise RuntimeError('Не удалось создать venv без сети. Установите python3-venv заранее; см. --guide.')
                if platform.system()=='Linux' and shutil.which('apt-get'):
                    sudo=[] if os.geteuid()==0 else ['sudo']
                    log('Для venv нужны системные пакеты Python. При необходимости sudo запросит пароль.')
                    subprocess.run(sudo+['apt-get','update'],check=True)
                    subprocess.run(sudo+['apt-get','install','-y','python3-venv','python3-pip'],check=True)
                    subprocess.run([sys.executable,'-m','venv',str(venv)],check=True)
                else:raise RuntimeError('Не удалось создать venv. Проверьте установку Python; см. --guide.')
        selected=local
        subprocess.run([str(selected),'-c','import sys; assert sys.prefix != sys.base_prefix, "Managed venv is incomplete"'],check=True)
        subprocess.run([str(selected),'-m','ensurepip','--upgrade'],check=True)
        cmd=[str(selected),'-m','pip','install','--only-binary=:all:','--disable-pip-version-check']
        if args.offline:cmd+=['--no-index','--find-links',str(wheels)]
        elif wheels.exists():cmd+=['--find-links',str(wheels)]
        log('Установка необходимых библиотек в отдельное окружение…')
        subprocess.run(cmd+['shapely>=2.0,<3','pyproj>=3.6,<4'],check=True)
        info=probe(selected)
        if not info:raise RuntimeError('Проверка установленного окружения не прошла')
    log('Окружение:',selected,'; Shapely',info['shapely'],'; pyproj',info['pyproj'])
    if args.prepare_offline:
        if args.offline:raise ValueError('--prepare-offline требует сети; не совмещайте с --offline')
        wheels.mkdir(parents=True,exist_ok=True)
        p=subprocess.run([str(selected),'-m','pip','--version'],capture_output=True)
        downloader=selected
        if p.returncode:
            download_env=home/'download-env'
            subprocess.run([str(selected),'-m','venv',str(download_env)],check=True)
            downloader=download_env/'bin/python'
        subprocess.run([str(downloader),'-m','pip','download','--only-binary=:all:','--disable-pip-version-check','--dest',str(wheels),'shapely=='+info['shapely'],'pyproj=='+info['pyproj']],check=True)
        (home/'environment.json').write_text(json.dumps(info,indent=2),encoding='utf8')
        log('Библиотеки для автономной установки сохранены:',wheels)
    return str(selected)

def extract_code(tools):
    raw=zlib.decompress(base64.b64decode(BUNDLE))
    if hashlib.sha256(raw).hexdigest()!=BUNDLE_SHA256:raise RuntimeError('Встроенный код повреждён; восстановите копию скрипта')
    files=json.loads(raw);code=tools/('code-'+BUNDLE_SHA256[:16]);code.mkdir(parents=True,exist_ok=True)
    for name,content in files.items():
        if Path(name).name!=name or not name.endswith('.py'):raise ValueError('Invalid embedded filename')
        p=code/name
        if not p.exists() or p.read_text(encoding='utf8')!=content:
            tmp=p.with_suffix('.tmp');tmp.write_text(content,encoding='utf8');tmp.replace(p)
    return code

def main():
    p=argparse.ArgumentParser(description='Автономный расчёт, объединение, генерализация и очистка рек для печати.',epilog='Полная инструкция: --guide')
    p.add_argument('source',nargs='?',type=Path,help='Исходный GPKG; при одном файле рядом можно не указывать')
    p.add_argument('--output',type=Path,help='Папка результатов, по умолчанию ИМЯ-water-print-10m рядом с исходником')
    p.add_argument('--layer',help='Основной линейный слой, если выбор неоднозначен')
    p.add_argument('--tolerance',type=float,default=10,help='Допуск генерализации в метрах (по умолчанию 10)')
    p.add_argument('--basins',action='append',type=Path,default=[],help='Полигональный GeoPackage HydroBASINS; повторите для регионов одного уровня')
    p.add_argument('--hydro-root',type=Path,help='Папка для инвентаризации HydroRIVERS (не используется в расчёте индекса)')
    p.add_argument('--offline',action='store_true',help='Запретить скачивание библиотек')
    p.add_argument('--prepare-offline',action='store_true',help='Подготовить окружение и скачать библиотеки в локальный кэш')
    p.add_argument('--rank-only',action='store_true',help='Остановиться после индекса; не объединять и не упрощать линии')
    p.add_argument('--check-only',action='store_true',help='Проверить окружение и структуру входных данных, без расчёта')
    p.add_argument('--self-test',action='store_true',help='Проверить весь процесс на маленьких встроенных примерах')
    p.add_argument('--runtime-dir',type=Path,help='Каталог окружения и кеша; по умолчанию water-print-tools рядом со скриптом')
    p.add_argument('--guide',action='store_true',help='Показать полную встроенную инструкцию')
    args=p.parse_args()
    if args.guide:print(GUIDE);return
    if sys.version_info<(3,9):p.error('Нужен Python 3.9 или новее')
    if os.name=='nt':p.error('На Windows запускайте внутри WSL; см. --guide')
    if not math.isfinite(args.tolerance) or not 0<args.tolerance<=100:p.error('Допуск должен быть больше 0 и не больше 100 м')
    if args.prepare_offline and args.offline:p.error('--prepare-offline несовместим с --offline')
    if not args.self_test and not (args.prepare_offline and args.source is None):
        if args.source is None:
            choices=sorted(Path.cwd().glob('*.gpkg'))
            if len(choices)!=1:p.error('Укажите исходный GPKG явно. Файлы в текущей папке: '+', '.join(x.name for x in choices))
            args.source=choices[0]
        args.source=args.source.resolve()
        if not args.source.is_file():p.error('Нет исходника: '+str(args.source))
    tools=(args.runtime_dir or Path(__file__).resolve().parent/'water-print-tools').resolve()
    tools.mkdir(parents=True,exist_ok=True)
    # File locks release automatically even after a crash; no stale-lock cleanup needed.
    import fcntl
    with (tools/'.setup.lock').open('a+') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        python=ensure_runtime(tools,args);code=extract_code(tools)
    if args.prepare_offline and args.source is None:return
    cmd=[python,'-u',str(code/'pipeline_worker.py')]
    if args.self_test:cmd+=['--self-test']
    else:
        output=args.output or args.source.parent/(args.source.stem+'-water-print-%gm'%args.tolerance)
        cmd+=['--source',str(args.source),'--output',str(output.resolve()),'--tolerance',str(args.tolerance)]
        if args.layer:cmd+=['--layer',args.layer]
        for basin in args.basins:cmd+=['--basins',str(basin.resolve())]
        if args.hydro_root:cmd+=['--hydro-root',str(args.hydro_root.resolve())]
        if args.check_only:cmd+=['--check-only']
        if args.rank_only:cmd+=['--rank-only']
    if platform.system()=='Darwin' and shutil.which('caffeinate'):cmd=['caffeinate','-i']+cmd
    result=subprocess.run(cmd)
    if result.returncode:raise SystemExit(result.returncode)
if __name__=='__main__':
    try:main()
    except KeyboardInterrupt:raise SystemExit('\nОстановлено. Повторите ту же команду для продолжения.')
    except (OSError,ValueError,RuntimeError,subprocess.CalledProcessError) as exc:raise SystemExit('Ошибка: '+str(exc)+'\nИнструкция: python3 water_print_pipeline.py --guide')
