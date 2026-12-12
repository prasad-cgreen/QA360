"""Phase 1–2: database connectivity validation + schema discovery (READ-ONLY, PII-safe).

Run from backend/ with the venv active and .env filled in (DB_PASSWORD, SSH_*):

    python -m scripts.discover_schema                     # full report
    python -m scripts.discover_schema --sample 2000       # rows sampled per candidate column
    python -m scripts.discover_schema --tables dossier customer_contacts

Writes  discovery/schema_report.json  and  discovery/schema_report.md

What it does (no writes, bounded queries only):
  * engine/version, read-only status of the session, the account's GRANTS (to confirm SELECT-only)
  * all tables: engine, estimated rows, size, UPDATE_TIME
  * all columns, indexes (with leading columns), declared foreign keys
  * inferred relationships (`<name>_id` → table), clearly marked INFERRED, not verified
  * candidate phone / loan-account / customer-key / timestamp columns by name
  * format profiling of candidate columns from the newest N rows (ORDER BY pk DESC LIMIT N):
    value SHAPES only (e.g. "+99 9999999999"), null %, length spread, duplicate ratio.
    Raw values are NEVER printed or saved.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.db.business import ReadOnlyDB, quote_ident as q  # noqa: E402

PHONE_RX = re.compile(r"phone|mobile|msisdn|contact_?no|cell|whatsapp|\bmob\b|mob_?no|tel", re.I)
LOAN_RX = re.compile(r"loan|account|acc_?no|\blan\b|agreement|contract|application_?no|app_?id", re.I)
CUST_RX = re.compile(r"customer|cust_|borrower|client_?id|cif|ucic", re.I)
TIME_RX = re.compile(r"(created|updated|modified|inserted|synced)_?(at|on|date|time)?$|timestamp", re.I)
TEXTY = {"char", "varchar", "text", "tinytext", "mediumtext", "bigint", "int", "decimal"}


def shape(v: object) -> str:
    s = str(v)
    s = re.sub(r"[0-9]", "9", s)
    s = re.sub(r"[A-Za-z]", "A", s)
    s = re.sub(r"9{4,}", lambda m: f"9{{{len(m.group())}}}", s)
    s = re.sub(r"A{4,}", lambda m: f"A{{{len(m.group())}}}", s)
    return s[:40]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=1000)
    ap.add_argument("--tables", nargs="*")
    ap.add_argument("--out", default="discovery")
    args = ap.parse_args()

    s = get_settings()
    configure_logging("INFO")
    if s.db_password is None:
        print("DB_PASSWORD is not set (see .env.example).", file=sys.stderr)
        return 2
    db = ReadOnlyDB(s)
    print(f"Connecting to {s.db_name} via {'SSH ' + s.ssh_host + ':' + str(s.ssh_port) if s.ssh_enabled else 'direct'} …")
    db.start()
    ok, latency = db.ping()
    if not ok:
        print("Could not reach the database. Check VPN/IP allow-list, SSH key, known_hosts, DB credentials.",
              file=sys.stderr)
        db.stop()
        return 1

    rep: dict = {"generated_at": datetime.now(timezone.utc).isoformat(), "database": s.db_name}
    one = lambda sql, p=None: db.select(sql, p)  # noqa: E731
    rep["server"] = {
        "version": one("SELECT VERSION() AS v")[0]["v"],
        "version_comment": one("SELECT @@version_comment AS v")[0]["v"],
        "session_read_only": one("SELECT @@transaction_read_only AS v")[0]["v"],
        "server_read_only": one("SELECT @@global.read_only AS v")[0]["v"],
        "time_zone": one("SELECT @@time_zone AS tz, @@system_time_zone AS stz")[0],
        "ping_ms": latency,
    }
    try:
        rep["grants"] = [list(r.values())[0] for r in one("SHOW GRANTS")]
    except Exception as exc:  # noqa: BLE001
        rep["grants"] = [f"unavailable: {type(exc).__name__}"]
    rep["grants_write_capable"] = any(
        re.search(r"\b(INSERT|UPDATE|DELETE|ALL PRIVILEGES|DROP|ALTER|CREATE)\b", g) for g in rep["grants"]
    )
    # Is this a replica? (needs REPLICATION CLIENT; best effort)
    for stmt in ("SHOW REPLICA STATUS", "SHOW SLAVE STATUS"):
        try:
            r = one(stmt)
            rep["replication"] = (
                {k: r[0].get(k) for k in ("Seconds_Behind_Source", "Seconds_Behind_Master",
                                          "Replica_SQL_Running", "Slave_SQL_Running") if k in r[0]}
                if r else "not a replica (or no privilege)"
            )
            break
        except Exception:  # noqa: BLE001
            rep["replication"] = "unknown (no privilege)"

    tfilter, tparams = "", {"db": s.db_name}
    if args.tables:
        tparams.update({f"t{i}": t for i, t in enumerate(args.tables)})
        tfilter = " AND TABLE_NAME IN (" + ", ".join(f":t{i}" for i in range(len(args.tables))) + ")"

    tables = one(
        "SELECT TABLE_NAME AS name, ENGINE AS engine, TABLE_ROWS AS est_rows, "
        "ROUND((DATA_LENGTH+INDEX_LENGTH)/1024/1024,1) AS size_mb, CREATE_TIME AS created, UPDATE_TIME AS updated "
        f"FROM information_schema.TABLES WHERE TABLE_SCHEMA = :db AND TABLE_TYPE='BASE TABLE'{tfilter} "
        "ORDER BY TABLE_NAME", tparams)
    cols = one(
        "SELECT TABLE_NAME AS t, COLUMN_NAME AS c, DATA_TYPE AS dt, COLUMN_TYPE AS ct, IS_NULLABLE AS n, "
        "COLUMN_KEY AS k, ORDINAL_POSITION AS pos FROM information_schema.COLUMNS "
        f"WHERE TABLE_SCHEMA = :db{tfilter} ORDER BY TABLE_NAME, ORDINAL_POSITION", tparams)
    idx = one(
        "SELECT TABLE_NAME AS t, INDEX_NAME AS i, NON_UNIQUE AS nu, SEQ_IN_INDEX AS seq, COLUMN_NAME AS c, "
        "CARDINALITY AS card FROM information_schema.STATISTICS "
        f"WHERE TABLE_SCHEMA = :db{tfilter} ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX", tparams)
    fks = one(
        "SELECT TABLE_NAME AS t, COLUMN_NAME AS c, REFERENCED_TABLE_NAME AS rt, REFERENCED_COLUMN_NAME AS rc, "
        "CONSTRAINT_NAME AS name FROM information_schema.KEY_COLUMN_USAGE "
        f"WHERE TABLE_SCHEMA = :db AND REFERENCED_TABLE_NAME IS NOT NULL{tfilter}", tparams)

    by_table: dict[str, dict] = {t["name"]: {**t, "columns": [], "indexes": {}, "pk": []} for t in tables}
    for c in cols:
        if c["t"] in by_table:
            by_table[c["t"]]["columns"].append(
                {"name": c["c"], "type": c["ct"], "nullable": c["n"] == "YES", "key": c["k"]})
            if c["k"] == "PRI":
                by_table[c["t"]]["pk"].append(c["c"])
    for i in idx:
        if i["t"] in by_table:
            by_table[i["t"]]["indexes"].setdefault(i["i"], {"unique": not i["nu"], "columns": []})["columns"].append(i["c"])
    leading = {(t, ix["columns"][0]) for t, d in by_table.items() for ix in d["indexes"].values()}

    names = set(by_table)
    inferred = []
    for t, d in by_table.items():
        for c in d["columns"]:
            m = re.fullmatch(r"(.+)_id", c["name"])
            if not m:
                continue
            base = m.group(1)
            for cand in (base, base + "s", base + "es", base[:-1] + "ies" if base.endswith("y") else None):
                if cand and cand in names and cand != t:
                    inferred.append({"from": f"{t}.{c['name']}", "to": f"{cand}.id", "status": "INFERRED",
                                     "from_indexed": (t, c["name"]) in leading})
    rep["declared_foreign_keys"] = fks
    rep["inferred_relationships"] = inferred

    candidates = []
    for t, d in by_table.items():
        for c in d["columns"]:
            base_type = c["type"].split("(")[0]
            for kind, rx in (("phone", PHONE_RX), ("loan_account", LOAN_RX), ("customer_key", CUST_RX), ("timestamp", TIME_RX)):
                if rx.search(c["name"]) and (kind == "timestamp" or base_type in TEXTY):
                    candidates.append({"table": t, "column": c["name"], "kind": kind, "type": c["type"],
                                       "index_leading": (t, c["name"]) in leading})

    # ---- PII-safe profiling of candidate columns (bounded: newest N rows via PK) -----
    profiled = 0
    for cand in candidates:
        d = by_table[cand["table"]]
        if cand["kind"] == "timestamp" or len(d["pk"]) != 1:
            continue
        try:
            rows = one(
                f"SELECT {q(cand['column'])} AS v FROM {q(cand['table'])} ORDER BY {q(d['pk'][0])} DESC LIMIT {int(args.sample)}")
        except Exception as exc:  # noqa: BLE001
            cand["profile"] = {"error": type(exc).__name__}
            continue
        vals = [r["v"] for r in rows]
        nonnull = [v for v in vals if v not in (None, "")]
        lens = Counter(len(str(v)) for v in nonnull)
        cand["profile"] = {
            "sampled": len(vals),
            "null_or_empty_pct": round(100 * (1 - len(nonnull) / len(vals)), 1) if vals else None,
            "top_shapes": Counter(shape(v) for v in nonnull).most_common(8),
            "length_spread": dict(sorted(lens.items())[:12]),
            "duplicate_ratio": round(1 - len(set(map(str, nonnull))) / len(nonnull), 3) if nonnull else None,
            "has_whitespace_or_symbols": sum(bool(re.search(r"[\s+\-()]", str(v))) for v in nonnull),
        }
        profiled += 1
    rep["candidates"] = candidates

    # ---- freshness: newest timestamp-like value per table via PK order (cheap) --------
    fresh = {}
    for cand in candidates:
        if cand["kind"] != "timestamp":
            continue
        d = by_table[cand["table"]]
        if len(d["pk"]) != 1 or cand["table"] in fresh:
            continue
        try:
            r = one(f"SELECT {q(cand['column'])} AS v FROM {q(cand['table'])} ORDER BY {q(d['pk'][0])} DESC LIMIT 1")
            fresh[cand["table"]] = {"column": cand["column"], "latest": str(r[0]["v"]) if r else None}
        except Exception:  # noqa: BLE001
            pass
    rep["freshness_hints"] = fresh
    rep["tables"] = list(by_table.values())
    db.stop()

    out = Path(args.out)
    out.mkdir(exist_ok=True)
    (out / "schema_report.json").write_text(json.dumps(rep, indent=2, default=str), encoding="utf-8")
    (out / "schema_report.md").write_text(render_md(rep), encoding="utf-8")
    print(f"Discovered {len(by_table)} tables, {len(cols)} columns, {len(fks)} declared FKs, "
          f"{len(inferred)} inferred links, {len(candidates)} candidate columns ({profiled} profiled).")
    print(f"Report: {out / 'schema_report.md'}")
    if rep["grants_write_capable"]:
        print("WARNING: this DB account has write-capable grants. Use a dedicated SELECT-only account.")
    return 0


def render_md(rep: dict) -> str:
    L = [f"# Schema discovery: `{rep['database']}`", "", f"Generated {rep['generated_at']}", "",
         "## Server", "", "```json", json.dumps(rep["server"], indent=2, default=str), "```", "",
         "## Account grants", ""]
    L += [f"- `{g}`" for g in rep["grants"]]
    L += ["", f"**Write-capable account:** {'YES, use a SELECT-only account' if rep['grants_write_capable'] else 'no'}",
          "", f"**Replication:** `{rep.get('replication')}`", "", "## Tables", "",
          "| table | est. rows | size MB | updated | PK |", "|---|---:|---:|---|---|"]
    for t in rep["tables"]:
        L.append(f"| {t['name']} | {t['est_rows']} | {t['size_mb']} | {t['updated'] or ''} | {', '.join(t['pk'])} |")
    L += ["", "## Candidate columns (verify before mapping)", "",
          "| kind | table.column | type | index-leading | null % | top shapes | dup ratio |", "|---|---|---|---|---:|---|---:|"]
    for c in rep["candidates"]:
        p = c.get("profile", {})
        shapes = "; ".join(f"`{s}`×{n}" for s, n in p.get("top_shapes", [])[:4])
        L.append(f"| {c['kind']} | {c['table']}.{c['column']} | {c['type']} | {'yes' if c['index_leading'] else '**no**'} "
                 f"| {p.get('null_or_empty_pct', '')} | {shapes} | {p.get('duplicate_ratio', '')} |")
    L += ["", "## Declared foreign keys", ""]
    L += [f"- {f['t']}.{f['c']} → {f['rt']}.{f['rc']}" for f in rep["declared_foreign_keys"]] or ["- none declared"]
    L += ["", "## Inferred relationships (NOT verified, confirm with data owners)", ""]
    L += [f"- {r['from']} → {r['to']}{'' if r['from_indexed'] else '  (from-column NOT indexed)'}"
          for r in rep["inferred_relationships"]] or ["- none"]
    L += ["", "## Freshness hints", ""]
    L += [f"- {t}: `{v['column']}` latest = {v['latest']}" for t, v in rep["freshness_hints"].items()] or ["- none"]
    L += ["", "## Columns & indexes per table", ""]
    for t in rep["tables"]:
        L.append(f"### {t['name']}")
        L.append("")
        L.append(", ".join(f"`{c['name']}` {c['type']}{'' if c['nullable'] else ' NOT NULL'}" for c in t["columns"]))
        L.append("")
        for name, ix in t["indexes"].items():
            L.append(f"- index `{name}`{' UNIQUE' if ix['unique'] else ''}: ({', '.join(ix['columns'])})")
        L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    raise SystemExit(main())
