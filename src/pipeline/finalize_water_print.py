#!/usr/bin/env python3
"""Export only print geometry and styling fields; Python 3 standard library."""
import argparse
from itertools import zip_longest
from pathlib import Path
import os
import sqlite3
import tempfile

LAYER = 'water_lines_merged'
COLUMNS = 'fid,geom,name,waterway,river_index'

def run(source, output):
    source, output = Path(source).resolve(), Path(output).resolve()
    if not source.is_file():
        raise ValueError('Нет исходника: ' + str(source))
    if output == source or output.exists():
        raise ValueError('Выходной файл уже существует. Задайте другой путь через --output.')
    if not output.parent.is_dir():
        raise ValueError('Папка результата не существует: ' + str(output.parent))
    src = sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)
    src.execute('BEGIN')
    dst = None
    tmp = None
    try:
        meta = src.execute('SELECT column_name,geometry_type_name,srs_id,z,m FROM gpkg_geometry_columns WHERE table_name=?', (LAYER,)).fetchone()
        if meta != ('geom','LINESTRING',4326,0,0):
            raise ValueError('Ожидается слой water_lines_merged: 2D LINESTRING, EPSG:4326. Найдено: ' + repr(meta))
        fields = {r[1] for r in src.execute('PRAGMA table_info(water_lines_merged)')}
        if not set(COLUMNS.split(',')).issubset(fields):
            raise ValueError('Не найдены нужные поля исходного слоя')
        if 'simplify_status' not in fields:
            raise ValueError('Ожидается готовый результат simplify_water_lines.py')
        basin_ddl = ',basin_id TEXT' if 'basin_id' in fields else ''
        intermittent_ddl = ',intermittent TEXT' if 'intermittent' in fields else ''
        columns = COLUMNS + (',intermittent' if intermittent_ddl else '') + (',basin_id' if basin_ddl else '')
        total = src.execute('SELECT count(*) FROM water_lines_merged').fetchone()[0]
        if not total:
            raise ValueError('Исходный слой пуст')
        fd, name = tempfile.mkstemp(prefix=output.stem + '-', suffix='.partial.gpkg', dir=output.parent)
        os.close(fd)
        tmp = Path(name)
        dst = sqlite3.connect(tmp)
        dst.executescript(f'''
        PRAGMA application_id=1196444487;
        PRAGMA user_version=10300;
        CREATE TABLE gpkg_spatial_ref_sys(
          srs_name TEXT NOT NULL,srs_id INTEGER PRIMARY KEY,
          organization TEXT NOT NULL,organization_coordsys_id INTEGER NOT NULL,
          definition TEXT NOT NULL,description TEXT);
        CREATE TABLE gpkg_contents(
          table_name TEXT PRIMARY KEY,data_type TEXT NOT NULL,identifier TEXT UNIQUE,
          description TEXT DEFAULT '',last_change DATETIME NOT NULL,
          min_x DOUBLE,min_y DOUBLE,max_x DOUBLE,max_y DOUBLE,srs_id INTEGER);
        CREATE TABLE gpkg_geometry_columns(
          table_name TEXT NOT NULL,column_name TEXT NOT NULL,geometry_type_name TEXT NOT NULL,
          srs_id INTEGER NOT NULL,z TINYINT NOT NULL,m TINYINT NOT NULL,
          PRIMARY KEY(table_name,column_name));
        CREATE TABLE water_lines_merged(
          fid INTEGER PRIMARY KEY,geom LINESTRING,name TEXT,waterway TEXT,river_index INTEGER{intermittent_ddl}{basin_ddl});
        ''')
        dst.executemany('INSERT INTO gpkg_spatial_ref_sys VALUES(?,?,?,?,?,?)',
            src.execute('SELECT srs_name,srs_id,organization,organization_coordsys_id,definition,description FROM gpkg_spatial_ref_sys WHERE srs_id IN (-1,0,4326)'))
        content = src.execute('SELECT min_x,min_y,max_x,max_y FROM gpkg_contents WHERE table_name=?', (LAYER,)).fetchone()
        if content is None:
            raise ValueError('Нет метаданных слоя')
        dst.execute("INSERT INTO gpkg_contents VALUES(?,?,?,'',strftime('%Y-%m-%dT%H:%M:%fZ','now'),?,?,?,?,4326)",
                    (LAYER,'features',LAYER,*content))
        dst.execute('INSERT INTO gpkg_geometry_columns VALUES(?,?,?,?,?,?)', (LAYER,*meta))
        print('Копирование геометрии и полей оформления:', total, 'линий', flush=True)
        cur = src.execute('SELECT ' + columns + ' FROM water_lines_merged ORDER BY fid')
        done = 0
        while True:
            batch = cur.fetchmany(5000)
            if not batch:
                break
            dst.executemany('INSERT INTO water_lines_merged VALUES(' + ','.join('?' for _ in columns.split(',')) + ')', batch)
            done += len(batch)
            if done % 25000 == 0:
                print('Скопировано:', done, '/', total, flush=True)
        dst.commit()
        print('Проверка точного совпадения геометрии, индексов и названий…', flush=True)
        sentinel = object()
        count = 0
        sql = 'SELECT ' + columns + ' FROM water_lines_merged ORDER BY fid'
        for a,b in zip_longest(src.execute(sql), dst.execute(sql), fillvalue=sentinel):
            if a != b:
                raise ValueError('Проверка данных не прошла')
            count += 1
        if count != total or dst.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('Проверка целостности не прошла')
        dst.close()
        dst = None
        src.close()
        if output.exists():
            raise ValueError('Выходной файл появился во время работы; он не будет перезаписан')
        tmp.replace(output)
        print('Готово:', output)
        print('Линий:', count, '; все геометрии и значения совпадают побайтово.')
        print('Размер: %.1f → %.1f МиБ' % (source.stat().st_size/1048576, output.stat().st_size/1048576))
        print('Поля:', columns.replace(',', ', ') + '. Служебных таблиц расчёта нет.')
    finally:
        if dst is not None:
            dst.close()
        src.close()
        if tmp is not None and tmp.exists():
            tmp.unlink()

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, default=Path('ural-water-generalized-10m/ural-water-print-10m.gpkg'))
    p.add_argument('--output', type=Path, default=Path('ural-water-print-final.gpkg'))
    a = p.parse_args()
    try:
        run(a.source, a.output)
    except (ValueError, OSError, sqlite3.Error) as e:
        p.exit(1, 'Ошибка: ' + str(e) + '\n')

if __name__ == '__main__':
    main()
