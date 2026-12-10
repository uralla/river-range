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
BUNDLE_SHA256 = 'f185962a815057d93352c3fd5bcf3a9b01cfe51ac892080b2823f9f6b57bd36a'
BUNDLE=(
    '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'
    '4riJ4aIkPtlQeEJvXd28uXG9NjuGXVxurp9t3S9UAPWvW7ZXph+WBge/IQTyI4l7ZOnyVTSx6JtBGppBNVtLx645TJLrHF6o9+9P'
    'KGlGDiVKXZSO0yyRv0VHepgj1GL1NN15nBby5OMatGsXHS3p8JkuMBTGrXJVz5JYOsUgUmh8oLsMnsU9eVtUZEu3oTB7Y6BhAGdS'
    'WJHuNesOtWCt115bJbp4mzNNV3olF5ySlTsyOSFLl+Q49dBnmD6YHsOlbsnigTyYZUpsJlA1c3EzdfTyLD13ARlA3/lcOWF8Jxjs'
    'AyYpCMCqsvDkMvCUt5tPvxOPRmk488tT7WShOWhFnWlsBOYALi0KJr59hbwMaURQAkP/Cm+11/MfNEOiXOYgbCmXmbB8Au98+00L'
    'cwQx76jjdjLAKwmPzI2v2ps2e/jBUFYbKHxt4y//UtbCA467gQ19q358uc7/wUVvvL8o3xfM/+BjU3xsUdsXS7JUQaH6iP/To5ge'
    'ID3iUWSQYXR4EA+pO69hdgTlUr+5ilTIAwQpUY9wdcNbd136dJD/1MRPuQvojEuVLdRFY740Ur/ZyhtLUvTlfNBJJXBjW0H2oikx'
    '0OPqUmm9ZIDDoTZCl8d3eQVXJ+8XQT4BHW64i8VLZnEprzk347k/9yz2ovEQu/KzY9MWkZCFgwYVcUvHKsI/GCMtOxD3Jul8Krh8'
    'PBTKC4MpdYQe1wilgW5BYkR86l0Nb4hoHoy9yrsLpcu46olydeUCuHFfEicaBo7KnXLS8IC9gn/iSRN/NX0MtUEqqCTADU49ZyXw'
    'VvpyAns+fYQLynGw/BpWdy803ZWV5ip9GsSpQy9X9MemeOSK0Nsadi4qGsNurryy/ioctsu1y1wFjXJ4SOn7CRwpeGp4HHF0zyWX'
    'Fvw/GYVCRJ/ILoR3bmz7mAj9xrXtzv3z8GRdvnj/vHf96s69W/yi13iNXm3feXvj7tbmdb0YjOVyY/1Vr/na5Vrz0qvN5vqlV9a7'
    'XcqpuIH1bwBhOTmKBntQuN717t3e3IG3HLwFX9XqjVcvXlpvvta81HjttYvrUNn+yyNHxHA7j4NpyrspVi4ABHHF73eaXbqVA/jx'
    'uo8h4MVjg76uy8d1+toQfij9fnyMdsECNI5Tb5H6qKxaGaTKowfX/jh1Pfy7wL+wC8fi7wLFQ4NxkKYiSkcru7R6PdRm9npOGo5H'
    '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'
    'Af66Af566+ov88loXg=='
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
