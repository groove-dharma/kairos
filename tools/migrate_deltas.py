#!/usr/bin/env python3
"""Migrate old-format codex deltas (docker era) to the new English format.

Same format, renamed vocabulary: op names, field names and status
values. Content stays untouched: slugs, titles, index names, delta_id
and every text value are identity, not format, and are copied verbatim.

Non-destructive: reads --in, writes only to --out, and refuses to run
if both resolve to the same directory. Validates the WHOLE input
directory first; writes only if every file parses. Fail-closed, like
the daemon.

Usage:
  python3 migrate_deltas.py --in <dir> --out <dir>          run
  python3 migrate_deltas.py --in <dir> --out <dir> --dry-run
"""

import argparse
import json
import sys
from pathlib import Path

OP_RENAME = {
    "crear_db": "create_db",
    "editar_db": "edit_db",
    "crear_collection": "create_collection",
    "editar_collection": "edit_collection",
    "crear_doc": "create_doc",
    "editar_doc": "edit_doc",
    "crear_bloque": "create_block",
    "editar_bloque": "edit_block",
    "retirar_bloque": "retire_block",
    "restaurar_bloque": "restore_block",
    "mover_bloque": "move_block",
}

FIELD_RENAME = {
    "descripcion": "description",
    "notas": "notes",
    "concepto": "concept",
    "fecha": "date",
    "bloque_id": "block_id",
    "bloque": "block",
    "contenido": "content",
    "orden": "order",
    "estado": "status",
}

STATUS_RENAME = {
    "activo": "active",
    "retirado": "retired",
}

# Keys allowed in an op: meta + renamed + the ones that stay.
KNOWN_OP_KEYS = ({"op", "index", "version", "db", "collection", "collection_id",
                  "doc", "doc_id"} | set(FIELD_RENAME))
KNOWN_ROOT_KEYS = {"delta_id", "descripcion", "ops"}


class MigrationError(Exception):
    """Migration rejected. Nothing has been written."""


def migrate_op(op, where):
    if not isinstance(op, dict):
        raise MigrationError(f"{where}: op is not an object")
    unknown = set(op) - KNOWN_OP_KEYS
    if unknown:
        raise MigrationError(f"{where}: unknown fields {sorted(unknown)}")
    name = op.get("op")
    if name not in OP_RENAME:
        raise MigrationError(f"{where}: unknown op '{name}'")
    if "estado" in op and op["estado"] not in STATUS_RENAME:
        raise MigrationError(f"{where}: unknown estado '{op['estado']}'")

    new = {}
    for k, v in op.items():
        if k == "op":
            new["op"] = OP_RENAME[name]
        elif k == "estado":
            new["status"] = STATUS_RENAME[v]
        else:
            new[FIELD_RENAME.get(k, k)] = v
    return new


def migrate_delta(delta, filename):
    if not isinstance(delta, dict):
        raise MigrationError(f"{filename}: delta is not a JSON object")
    unknown = set(delta) - KNOWN_ROOT_KEYS
    if unknown:
        raise MigrationError(f"{filename}: unknown root fields {sorted(unknown)}")
    if not delta.get("delta_id"):
        raise MigrationError(f"{filename}: missing delta_id")
    ops = delta.get("ops")
    if not isinstance(ops, list) or not ops:
        raise MigrationError(f"{filename}: missing or empty 'ops'")

    new = {}
    for k, v in delta.items():
        if k == "descripcion":
            new["description"] = v
        elif k == "ops":
            new["ops"] = [migrate_op(op, f"{filename}: op {i}")
                          for i, op in enumerate(v, 1)]
        else:
            new[k] = v
    return new


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--in", dest="in_dir", required=True, help="directory with old deltas")
    p.add_argument("--out", dest="out_dir", required=True, help="output directory")
    p.add_argument("--dry-run", action="store_true",
                   help="validate everything, write nothing, print first file")
    a = p.parse_args()

    in_dir = Path(a.in_dir)
    out_dir = Path(a.out_dir)
    if in_dir.resolve() == out_dir.resolve():
        print("ERROR: --out must differ from --in (non-destructive migration)")
        return 1

    files = sorted(in_dir.glob("*.json"))
    if not files:
        print(f"no .json files in {in_dir}")
        return 1

    # pass 1: parse and migrate everything in memory
    migrated = []
    total_ops = 0
    for f in files:
        try:
            delta = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            print(f"ERROR {f.name}: invalid JSON: {e}")
            return 1
        try:
            migrated.append((f.name, migrate_delta(delta, f.name)))
            total_ops += len(delta["ops"])
        except MigrationError as e:
            print(f"ERROR {e}")
            return 1
        print(f"  ok {f.name}: {len(delta['ops'])} ops")

    print(f"validated: {len(migrated)} files, {total_ops} ops, 0 errors")
    if a.dry_run:
        name, first = migrated[0]
        print(f"--- {name} (migrated) ---")
        print(json.dumps(first, indent=2, ensure_ascii=False))
        return 0

    # pass 2: write everything
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, delta in migrated:
        (out_dir / name).write_text(
            json.dumps(delta, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
    print(f"written: {len(migrated)} files to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)