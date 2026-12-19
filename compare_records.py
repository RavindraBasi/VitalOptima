import sqlite3

files = {
    "LOCAL": "db/vitaloptima-local.db",
    "REMOTE": "db/vitaloptima-remote.db",
    "BACKUP": "db/vitaloptima-safety-backup.db",
}

tables = ["active_sessions", "audit_logs", "login_attempts"]

for table in tables:
    print("\n" + "=" * 60)
    print("TABLE:", table)

    results = {}

    for label, path in files.items():
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)

        info = con.execute(f'PRAGMA table_info("{table}")').fetchall()
        pk = [row[1] for row in sorted(info, key=lambda r: r[5]) if row[5]]

        print(f"{label} primary key: {pk if pk else 'NONE'}")

        rows = con.execute(f'SELECT * FROM "{table}"').fetchall()
        results[label] = (pk, rows, [r[1] for r in info])

        con.close()

    for a, b in [("LOCAL", "REMOTE"), ("LOCAL", "BACKUP"), ("REMOTE", "BACKUP")]:
        pka, rowsa, colsa = results[a]
        pkb, rowsb, colsb = results[b]

        if pka and pka == pkb:
            ia = [colsa.index(k) for k in pka]
            ib = [colsb.index(k) for k in pkb]

            ka = {tuple(row[i] for i in ia) for row in rowsa}
            kb = {tuple(row[i] for i in ib) for row in rowsb}

            print(f"{a} vs {b}: only {a}={len(ka-kb)}, only {b}={len(kb-ka)}")
        else:
            sa = {tuple(row) for row in rowsa}
            sb = {tuple(row) for row in rowsb}

            print(f"{a} vs {b}: only {a}={len(sa-sb)}, only {b}={len(sb-sa)}")
