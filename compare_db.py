import sqlite3

files = [
    "db/vitaloptima-local.db",
    "db/vitaloptima-remote.db",
    "db/vitaloptima-safety-backup.db",
]

for path in files:
    print("\n" + "=" * 55)
    print(path)

    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    print("Integrity:", conn.execute("PRAGMA integrity_check").fetchone()[0])

    tables = conn.execute("""
        SELECT name FROM sqlite_master
        WHERE type='table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name
    """).fetchall()

    for (table,) in tables:
        count = conn.execute(
            f'SELECT COUNT(*) FROM "{table}"'
        ).fetchone()[0]
        print(f"{table}: {count} rows")

    conn.close()
