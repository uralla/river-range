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
В финале fid, geom, name, waterway, river_index и basin_id при расчёте по водоразделам.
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
BUNDLE_SHA256 = 'd133dc8c250a71d912339f6c582240db2fdbb53ac45a3d5a0130c7f21304f163'
BUNDLE=(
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
