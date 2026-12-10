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
BUNDLE_SHA256 = 'ba9e39951960c31d59568f055135c4e04c3bd252db5e85dd944e0e21eb7020a7'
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
