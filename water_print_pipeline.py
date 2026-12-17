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
BUNDLE_SHA256 = '3efe088838ce0a3dc8a7b149963f53a5ab58ea5fbc50301626df31ce0a24fb3b'
BUNDLE=(
    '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'
    'fZR6SekT0heMJcSmL5MRkDPj2WTs72LvJvZwiscIr8L1rmEvqzhr0pqrU+gfYEcJyuiAsns4eMSGLPr22XkGe+yxF0vKhXKEOpyN'
    '6xbz3GRBm3y7jh/+/Ipvun70EneBg49mwSutbYu0gsKXP7NVOOl0q2i1PVqnRdsm3cfhxXDe0M0mhaZ/N5zwhSrQvlg8vGzRYNhM'
    'RC+yShVkj/rze/8NLra9Ej86MhUS3vblNkJKzEkyomFw0O0HDWGbc2mpVq2v0T+u17Vtt7En5XPdrMVFPjUgj8aGOnvhcT/apfhp'
    '8BpIe6BpeVxmWj4ZU8dMm51GLVDxiCmnApntZZNkK4aCIxtSUAIghxu8tP8fR1K2ao1cRquTfzRzFmnJ2zKJv41oZUjMmAPBQxFh'
    'DmseENEdC3PPFMRIgDpm5ANxkfWC3l5IS+Wv1FZr1VfrdhqBRhXuweZNxTVvpctImIIcg03X2JH0DbZub+1QeiZPxBCw9sM51/MW'
    '+Myy+2dVV4h9C2eIpXkmJZUlo9iTXE+5olbhADUNRqBzuRBmcPMaMJkoERwNhqR1U5O1+rEl7KfRUnrk123PEd+XdM+NsemLhzHN'
    'hSeBQTrRy5cvCnt+3Zo/B5rKspUCDlNFLc6QrJaiFYO0lZlE8CDBlDG/jiQD5ToyvatTn/Sm2ZtNfMICBXEiUr9zDwG8M4o9vmxx'
    'WcNjILf78idZqNPda8RxVTflKU0pYzyg51hwDuNiyXnzfxSo6TA1CbuziOxwmzDJvLyayM6MXxRSpQ2MiusMvHH2aux4HZ4w/BuP'
    'iRhAEVUTVsrXblRDF6qbLZ3zQ/YqJkFJuOue87EhTpC6XMMvjhg0D4Z/oyoCSoa76GhUcF1uY3DMvrJJkCGVcyq1zLoApExRlgP1'
    'pLRHdk6UBHaIznu0eDjOZn5fTcUC1z7n95LyUSqGW47OCqbicqcl1y948ziS6sLYsUKmBWg5KzH7snPBvpoyZBP2cH/0xubGTWCx'
    'W46dgrgeTsJ70cgV4phk2jIOjfkpPY2ZDyrqctH7abYHFuZ2sDDeFAujaCiJQ2cvGmWjaKhIT4svc4kr9Gjzp13l9ee5ys0Ur2VX'
    'uRqGvMo5F8mCizzNU4I3t7QswejmBdz9XnAYSvdZX5bKR8qucUhlJg06B0GCTBwHw6bYVzanjrbWb1/n0AC26Zmb4eN1iNfu7QSH'
    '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'
    'kIHP'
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
