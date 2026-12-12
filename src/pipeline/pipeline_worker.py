import argparse,contextlib,datetime,fcntl,hashlib,json,os,platform,shutil,sqlite3,sys,time,traceback
from pathlib import Path
import shapely,pyproj
import prepare_input,run_ural,merge_water_lines,simplify_water_lines,finalize_water_print
VERSION='water-print-standalone-1'
def say(*a):print(time.strftime('%H:%M:%S'),*a,flush=True)
def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(8*1024*1024),b''):h.update(b)
    return h.hexdigest()
def save(path,obj):
    tmp=path.with_name(path.name+'.tmp');tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf8');tmp.replace(path)
def archive(path,root):
    if path.exists():
        dst=root/'incomplete';dst.mkdir(exist_ok=True)
        target=dst/(path.name+'-'+str(time.time_ns()));path.rename(target)
        say('Незавершённый результат сохранён:',target)
class Tee:
    def __init__(self,a,b):self.a=a;self.b=b
    def write(self,s):self.a.write(s);self.b.write(s);self.b.flush();return len(s)
    def flush(self):self.a.flush();self.b.flush()
def inspect_source(source,layer):
    if not source.is_file():raise ValueError('Нет исходника: '+str(source))
    if any(Path(str(source)+suffix).exists() for suffix in ('-wal','-journal')):raise ValueError('Исходник имеет журнал изменений: сохраните и закройте редактирование GPKG')
    selected=prepare_input.choose_layer(source,layer)
    return selected

def pipeline(source,root,tol,layer=None,hydro_root=None,basin_paths=(),rank_only=False):
    source=source.resolve();root=root.resolve()
    selected=inspect_source(source,layer)
    if source==root or source.is_relative_to(root):raise ValueError('Исходник должен находиться вне папки результатов')
    if root.exists() and not (root/'job.json').exists() and not (root/'.water-print-owner.json').exists() and any(p.name!='.pipeline.lock' for p in root.iterdir()):raise ValueError('Папка результатов не принадлежит этому скрипту. Задайте новую --output.')
    root.mkdir(parents=True,exist_ok=True)
    with (root/'.pipeline.lock').open('a+') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('В этой папке уже выполняется расчёт')
        if not (root/'.water-print-owner.json').exists():save(root/'.water-print-owner.json',{'tool':VERSION})
        with (root/'pipeline.log').open('a',encoding='utf8',buffering=1) as lf, contextlib.redirect_stdout(Tee(sys.stdout,lf)), contextlib.redirect_stderr(Tee(sys.stderr,lf)):
            start=time.monotonic()
            try:
                say('Исходник:',source,'; слой:',selected[0]);say('Проверка SHA-256 исходника…')
                identity={'version':VERSION,'code_id':Path(__file__).parent.name,'source_sha256':sha(source),'source_bytes':source.stat().st_size,'layer':selected[0],'tolerance_m':tol}
                basins = None
                if basin_paths:
                    from basins import Basins
                    if any(path.resolve().is_relative_to(root) for path in basin_paths):
                        raise ValueError('Границы HydroBASINS должны находиться вне папки результатов')
                    if any(Path(str(path.resolve())+'-wal').exists() for path in basin_paths):
                        raise ValueError('Закройте редактирование HydroBASINS и сохраните изменения')
                    identity['basins_sha256'] = [sha(path) for path in basin_paths]
                    basins = Basins(basin_paths)
                job=root/'job.json'
                if job.exists():
                    if json.loads(job.read_text())!=identity:raise ValueError('Исходник, допуск или версия изменились. Используйте новую --output; прежние результаты сохранены.')
                else:save(job,identity)
                statepath=root/'state.json';state=json.loads(statepath.read_text()) if statepath.exists() else {}
                def complete(key):
                    record=state.get(key)
                    if not record:return False
                    for rel,expected in record['files'].items():
                        p=root/rel
                        if not p.is_file() or sha(p)!=expected:raise ValueError('Сохранённый этап изменён или утрачен: '+str(p)+'. Восстановите файл либо задайте новую --output.')
                    say('Уже выполнено:',key);return True
                def mark(key,paths,seconds):
                    state[key]={'files':{str(p.relative_to(root)):sha(p) for p in paths},'seconds':round(seconds,2),'completed_at':datetime.datetime.now(datetime.timezone.utc).isoformat()};save(statepath,state)
                say('HydroRIVERS: только проверка наличия/метаданных; в принятом индексе НЕ используется.')
                hydro=prepare_input.hydro_inventory(hydro_root or source.parent);save(root/'hydrorivers-inventory.json',hydro)
                say('Наборов HydroRIVERS найдено:',len(hydro['datasets']))
                normal=root/'00-input';normalfile=normal/'input-water.gpkg'
                if not complete('00-input'):
                    archive(normal,root);t=time.monotonic();say('[0/4] Подготовка водных линий')
                    prepare_input.normalize(source,normal,selected,basins)
                    mark('00-input',[normalfile,normal/'summary.json'],time.monotonic()-t)
                ranked=root/'01-ranked';rankfile=ranked/'01-ranked.gpkg';ranked.mkdir(exist_ok=True)
                if not complete('01-ranked'):
                    if not complete('01-vertices'):
                        archive(ranked/'vertices.sqlite',root);t=time.monotonic();say('[1/4] Общие вершины')
                        run_ural.count_vertices(normalfile,ranked);mark('01-vertices',[ranked/'vertices.sqlite'],time.monotonic()-t)
                    if not complete('01-segments'):
                        archive(ranked/'segments.gpkg',root);t=time.monotonic();say('[1/4] Разделение линий')
                        run_ural.split(normalfile,ranked);mark('01-segments',[ranked/'segments.gpkg',ranked/'split-summary.json'],time.monotonic()-t)
                    archive(rankfile,root);t=time.monotonic();say('[1/4] Расчёт индекса')
                    run_ural.rank(ranked);mark('01-ranked',[rankfile,ranked/'summary.json'],time.monotonic()-t)
                if rank_only:
                    report={'status':'RANKED_REQUIRES_MAP_REVIEW','input':str(source),'version':VERSION,
                            'current_run_seconds':round(time.monotonic()-start,2),'stages':state,
                            'input_summary':json.loads((normal/'summary.json').read_text()),
                            'ranking':json.loads((ranked/'summary.json').read_text()),
                            'ranked_gpkg':str(rankfile),'print_generalization_skipped':True}
                    save(root/'rank-pass-summary.json',report)
                    say('ПЕРВЫЙ РАНГОВЫЙ ПРОГОН ГОТОВ:',rankfile)
                    return report
                merged=root/'02-merged';mergefile=merged/'02-merged.gpkg' 
                if not complete('02-merged'):
                    archive(merged,root);t=time.monotonic();say('[2/4] Объединение одинаковых последовательных участков')
                    merge_water_lines.merge(rankfile,merged);mark('02-merged',[mergefile,merged/'merge-summary.json'],time.monotonic()-t)
                generalized=root/'03-generalized';genfile=generalized/'03-generalized.gpkg'
                if not complete('03-generalized'):
                    archive(generalized,root);t=time.monotonic();say('[3/4] Генерализация, допуск',tol,'м')
                    simplify_water_lines.run(mergefile,generalized,tol,basins);mark('03-generalized',[genfile,generalized/'generalization-summary.json'],time.monotonic()-t)
                final=root/'04-final.gpkg'
                if not complete('04-final'):
                    archive(final,root);t=time.monotonic();say('[4/4] Чистый файл для макета')
                    finalize_water_print.run(genfile,final);mark('04-final',[final],time.monotonic()-t)
                environment={'python':sys.version,'executable':sys.executable,'platform':platform.platform(),'shapely':shapely.__version__,'pyproj':pyproj.__version__}
                report={'status':'PASS','input':str(source),'version':VERSION,'environment':environment,'hydrorivers_used_in_ranking':False,'current_run_seconds':round(time.monotonic()-start,2),'stages':state,'outputs':{str(p.relative_to(root)):p.stat().st_size for p in (rankfile,mergefile,genfile,final)},'input_summary':json.loads((normal/'summary.json').read_text()),'ranking':json.loads((ranked/'summary.json').read_text()),'merge':json.loads((merged/'merge-summary.json').read_text()),'generalization':json.loads((generalized/'generalization-summary.json').read_text())}
                save(root/'process-summary.json',report)
                (root/'README.txt').write_text('''ГОТОВЫЕ ФАЙЛЫ
01-ranked/01-ranked.gpkg — osm_segments, river_index: рассчитанные участки.
02-merged/02-merged.gpkg — water_lines_merged: объединённые линии.
03-generalized/03-generalized.gpkg — water_lines_merged: генерализованные линии.
04-final.gpkg — water_lines_merged: финальный слой для макета.
В финальном файле fid, geom, name, waterway, river_index и basin_id при расчёте по бассейнам.

Повторите ту же команду для продолжения. Завершённые результаты проверяются по SHA-256.
Для другого исходника, допуска или версии используйте отдельную --output.
Не редактируйте промежуточные файлы, пока используете их как контрольные точки.
Незавершённые результаты сохраняются в incomplete; их можно удалить после успешного расчёта.

Индекс принятого алгоритма зависит от накопленной уникальной длины OSM-сети,
а не от HydroRIVERS. Папки HydroRIVERS необязательны; их метаданные — в отдельном отчёте.
Каналы/канавы/дренаж сохраняются с NULL river_index, без участия в естественной сети.
Направление берётся из геометрии OSM; исправлений направлений и привязки разрывов нет.
Полигональные водоёмы не экспортируются; генерализация с берегами не сверяется.
Полный лог: pipeline.log. Числа и ограничения: process-summary.json.
Данные OSM: © OpenStreetMap contributors, https://www.openstreetmap.org/copyright
''',encoding='utf8')
                (root/'FAILED.txt').unlink(missing_ok=True)
                say('ГОТОВО. Файл для макета:',final)
                return report
            except BaseException:
                (root/'FAILED.txt').write_text(traceback.format_exc(),encoding='utf8');raise

def selftest():
    import tempfile
    from gpkg_io import Writer
    from rank_core import calculate
    merge_water_lines.selftest();simplify_water_lines.selftest()
    rows=[(1,0,1,10),(2,1,2,20),(3,2,1,30),(4,2,3,40)]
    assert calculate(rows)[0]=={1:10,2:60,3:60,4:100}
    with tempfile.TemporaryDirectory(prefix='water-print-test-') as d:
        d=Path(d);s=d/'territory.gpkg';w=Writer(s)
        w.layer('lines',[('osm_id','TEXT'),('name','TEXT'),('waterway','TEXT')])
        w.put('lines',[(58,54),(58.001,54.00001),(58.002,54),(58.003,54.00001),(58.004,54)],['11','Белая','river'])
        w.put('lines',[(58.002,54.001),(58.002,54)],['12','Ручей','stream'])
        w.put('lines',[(59,54),(59.001,54)],['13','Белая','river'])
        w.put('lines',[(59,55),(59.001,55)],['14',None,'canal']);w.close()
        r=pipeline(s,d/'results',10);final=d/'results/04-final.gpkg';h=sha(final)
        pipeline(s,d/'results',10);assert sha(final)==h
        assert r['generalization']['indices_names_types_preserved']
        c=sqlite3.connect(final);assert [x[1] for x in c.execute('pragma table_info(water_lines_merged)')]==['fid','geom','name','waterway','river_index','intermittent'];c.close()
        # Resume from completed rank/merge while final stages are not yet present.
        c=sqlite3.connect(final);baseline=list(c.execute('select fid,geom,name,waterway,river_index from water_lines_merged order by fid'));c.close()
        state=json.loads((d/'results/state.json').read_text());del state['03-generalized'];del state['04-final'];save(d/'results/state.json',state)
        pipeline(s,d/'results',10)
        c=sqlite3.connect(final);assert list(c.execute('select fid,geom,name,waterway,river_index from water_lines_merged order by fid'))==baseline;c.close()
        c=sqlite3.connect(final);c.execute('update water_lines_merged set river_index=99 where river_index is not null');c.commit();c.close()
        try:pipeline(s,d/'results',10)
        except ValueError as exc:assert 'изменён' in str(exc)
        else:raise AssertionError('Modified checkpoint was accepted')
        # CRS conversion and OGR other_tags extraction.
        p=d/'projected.gpkg';w=Writer(p);w.layer('lines',[('other_tags','TEXT')]);x,y=pyproj.Transformer.from_crs(4326,3857,always_xy=True).transform(58,54)
        w.put('lines',[(x,y),(x+50,y+1),(x+100,y)],[r'"waterway"=>"river","name"=>"Тест"']);w.close()
        c=sqlite3.connect(p);c.execute('update gpkg_geometry_columns set srs_id=3857');c.execute('insert into gpkg_spatial_ref_sys values(?,?,?,?,?,?)',('WGS84 / Pseudo-Mercator',3857,'EPSG',3857,pyproj.CRS.from_epsg(3857).to_wkt(),''));c.commit();c.close()
        sel=prepare_input.choose_layer(p);s=prepare_input.normalize(p,d/'projected-prepared',sel);assert s['reprojected'] and s['water_features']==1
        test_basin_pipeline(d)
    say('SELF-TEST PASS: цепочки, допуск, циклы, все четыре этапа, повторный запуск, восстановление, CRS, other_tags')
def test_basin_pipeline(root):
    from gpkg_io import Writer
    from shapely.geometry import box
    import struct

    boundaries = root/'basins.gpkg'
    writer = Writer(boundaries)
    writer.layer('basins',[('HYBAS_ID','INTEGER')],kind='POLYGON')
    for basin_id, polygon in [(10,box(57,53,58,55)),(20,box(58,53,59,55))]:
        blob = b'GP'+bytes((0,1))+struct.pack('<i',4326)+polygon.wkb
        writer.db.execute('INSERT INTO basins(geom,HYBAS_ID) VALUES(?,?)',(blob,basin_id))
    writer.close()
    source = root/'basin-water.gpkg'
    writer = Writer(source)
    writer.layer('waterways',[('osm_id','TEXT'),('name','TEXT'),('waterway','TEXT')])
    writer.put('waterways',[(57.9,54),(58,54)],['1','Ручей','stream'])
    writer.put('waterways',[(58,54),(58.1,54)],['2','Ручей','stream'])
    writer.put('waterways',[(57.9,54.2),(58.1,54.2)],['3','Пересечение','river'])
    writer.put('waterways',[(58,54.3),(58,54.4)],['4','Водораздел','stream'])
    writer.close()
    out = root/'basin-results'
    summary = pipeline(source,out,10,basin_paths=[boundaries])
    assert summary['input_summary']['basin_review']=={'assigned_pieces':4,'split_lines':1,'on_boundary':1}
    with contextlib.closing(sqlite3.connect(out/'01-ranked/01-ranked.gpkg')) as db:
        left, right = db.execute(
            "SELECT node_from,node_to,river_index,upstream_unique_km FROM osm_segments WHERE osm_id IN ('1','2') ORDER BY osm_id"
        )
        assert left[1]!=right[0] and left[2]==right[2] and left[3] is None and right[3] is None and left[2]==1
        split = db.execute("SELECT basin_id,node_from,node_to,geom FROM osm_segments WHERE osm_id='3' ORDER BY fid").fetchall()
        assert [row[0] for row in split]==['10','20'] and split[0][2]!=split[1][1]
        from water_geometry import parts
        assert parts(split[0][3])[0]==[(57.9,54.2),(58,54.2)]
        assert parts(split[1][3])[0]==[(58,54.2),(58.1,54.2)]
    with contextlib.closing(sqlite3.connect(out/'04-final.gpkg')) as db:
        assert db.execute('SELECT basin_id,COUNT(*) FROM water_lines_merged GROUP BY basin_id ORDER BY basin_id').fetchall()==[(None,1),('10',2),('20',2)]
    say('SELF-TEST PASS: разделение по водоразделам и независимое ранжирование')

def main():
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path);p.add_argument('--output',type=Path);p.add_argument('--layer');p.add_argument('--hydro-root',type=Path);p.add_argument('--basins',action='append',type=Path,default=[]);p.add_argument('--tolerance',type=float,default=10);p.add_argument('--self-test',action='store_true');p.add_argument('--check-only',action='store_true');p.add_argument('--rank-only',action='store_true');a=p.parse_args()
    if a.self_test:return selftest()
    if a.check_only:
        if a.basins:
            from basins import Basins
            print("Полигонов HydroBASINS:",len(Basins(a.basins).polygons))
        print('Слой:',inspect_source(a.source,a.layer));print(json.dumps(prepare_input.hydro_inventory(a.hydro_root or a.source.parent),ensure_ascii=False,indent=2));return
    if not (0<a.tolerance<=100):p.error('Допуск: 0 < tolerance <= 100 м')
    pipeline(a.source,a.output,a.tolerance,a.layer,a.hydro_root,a.basins,rank_only=a.rank_only)
if __name__=='__main__':main()
