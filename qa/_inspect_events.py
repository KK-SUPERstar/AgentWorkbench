import json
import sqlite3
import sys

db = sys.argv[1]
conn = sqlite3.connect(db)
conn.row_factory = sqlite3.Row
tables = [r["name"] for r in conn.execute(
    "select name from sqlite_master where type='table' order by name")]
print("tables:", tables)
for table in tables:
    if "event" not in table:
        continue
    cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
    print(table, cols)
    rows = conn.execute(f"select * from {table} order by rowid desc limit 8").fetchall()
    for row in rows:
        data = {k: row[k] for k in row.keys()}
        text = json.dumps(data, ensure_ascii=False, default=str)
        if "tool" in text:
            print(text[:900])
