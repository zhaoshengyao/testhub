# -*- coding: utf-8 -*-
"""只读勘查：从 MySQL binlog 中提取被 DELETE 的行，用于评估误删范围。

绝不执行任何写操作，只解析 binlog 并打印摘要。

用法:
    python debug_scripts/binlog_scan_deletes.py                # 扫今天，摘要
    python debug_scripts/binlog_scan_deletes.py --table ui_projects   # 看某表明细
"""
import argparse
import os
import re
import subprocess
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402

MYSQLBINLOG = r'C:\Program Files\MySQL\MySQL Server 8.4\bin\mysqlbinlog.exe'


def column_map(db_name):
    """返回 {table: {ordinal(1-based): column_name}}，用于把 @1/@2 还原成列名。"""
    cur = connection.cursor()
    cur.execute(
        "SELECT TABLE_NAME, ORDINAL_POSITION, COLUMN_NAME FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=%s", [db_name])
    m = defaultdict(dict)
    for t, pos, col in cur.fetchall():
        m[t][int(pos)] = col
    return m


def iter_binlog(binlog_files, start_datetime, db_name):
    d = settings.DATABASES['default']
    env = dict(os.environ)
    env['MYSQL_PWD'] = d.get('PASSWORD') or ''
    cmd = [
        MYSQLBINLOG,
        '--read-from-remote-server',
        '--host', d.get('HOST') or '127.0.0.1',
        '--port', str(d.get('PORT') or 3306),
        '--user', d.get('USER') or 'root',
        '--base64-output=DECODE-ROWS',
        '--verbose',
        '--database', db_name,
    ]
    if start_datetime:
        cmd += ['--start-datetime', start_datetime]
    cmd += list(binlog_files)

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env, bufsize=1024 * 1024)
    for raw in proc.stdout:
        yield raw.decode('utf-8', errors='replace').rstrip('\r\n')
    proc.stdout.close()
    err = proc.stderr.read().decode('utf-8', errors='replace')
    proc.wait()
    if proc.returncode != 0:
        sys.stderr.write('[mysqlbinlog 退出码 %s]\n%s\n' % (proc.returncode, err[-2000:]))


DEL_RE = re.compile(r'^### DELETE FROM `([^`]+)`\.`([^`]+)`')
FIELD_RE = re.compile(r'^###   @(\d+)=(.*)$')
AT_RE = re.compile(r'^#(\d{6})\s+(\d+:\d+:\d+)\s')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--table', help='只看该表的删除明细')
    ap.add_argument('--since', default=None, help='起始时间 YYYY-MM-DD HH:MM:SS')
    ap.add_argument('--files', nargs='*', help='binlog 文件名，默认最后一个')
    ap.add_argument('--fields', default='', help='明细中展示的列名，逗号分隔')
    args = ap.parse_args()

    db_name = settings.DATABASES['default']['NAME']
    colmap = column_map(db_name)

    if args.files:
        files = args.files
    else:
        cur = connection.cursor()
        cur.execute('SHOW BINARY LOGS')
        files = [r[0] for r in cur.fetchall()][-1:]
    print('解析 binlog: %s  (since=%s)' % (files, args.since))

    counts = defaultdict(int)
    details = []
    cur_table = None
    cur_row = {}
    cur_ts = None
    last_ts = None

    for line in iter_binlog(files, args.since, db_name):
        mts = AT_RE.match(line)
        if mts:
            last_ts = '20%s-%s-%s %s' % (mts.group(1)[0:2], mts.group(1)[2:4],
                                         mts.group(1)[4:6], mts.group(2))
        m = DEL_RE.match(line)
        if m:
            if cur_table and cur_row:
                counts[cur_table] += 1
                if args.table and cur_table == args.table:
                    details.append((cur_ts, cur_row))
            cur_table = m.group(2)
            cur_row = {}
            cur_ts = last_ts
            continue
        if cur_table:
            mf = FIELD_RE.match(line)
            if mf:
                pos = int(mf.group(1))
                col = colmap.get(cur_table, {}).get(pos, '@%d' % pos)
                cur_row[col] = mf.group(2)
            elif line.startswith('### ') and not line.startswith('###   '):
                if 'WHERE' in line or 'SET' in line:
                    continue
                if cur_row:
                    counts[cur_table] += 1
                    if args.table and cur_table == args.table:
                        details.append((cur_ts, cur_row))
                cur_table, cur_row = None, {}

    if cur_table and cur_row:
        counts[cur_table] += 1
        if args.table and cur_table == args.table:
            details.append((cur_ts, cur_row))

    print('\n===== 被 DELETE 的行数（按表） =====')
    for t in sorted(counts, key=lambda x: -counts[x]):
        print('%6d  %s' % (counts[t], t))
    if not counts:
        print('(无)')

    if args.table:
        show = [f.strip() for f in args.fields.split(',') if f.strip()]
        print('\n===== %s 明细 (%d 行) =====' % (args.table, len(details)))
        for ts, row in details:
            if show:
                out = '  '.join('%s=%s' % (k, row.get(k)) for k in show)
            else:
                out = '  '.join('%s=%s' % (k, v) for k, v in list(row.items())[:6])
            print('[%s] %s' % (ts, out))


if __name__ == '__main__':
    main()
