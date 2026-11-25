"""Domain core: the DeltaError contract, shared primitives (now/log),
and the rule engine that plans every delta against live ES state.

plan() validates the WHOLE delta and returns the write list; if anything
fails it raises DeltaError and nothing is written. apply() then executes
the planned writes. Same rules, same checks and same semantics as the
docker era; the whole vocabulary (ops, fields, statuses, document ids)
is English — slugs, titles and index names are content and stay as
their authors coined them.
"""

import re
from datetime import datetime, timezone


class DeltaError(Exception):
    """Delta rejected. Nothing has been written."""


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg):
    stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{stamp}] {msg}", flush=True)


# Level metadata: id_field None for db (its _id is just "db").
LEVELS = {
    "db": {
        "id_field": None,
        "editable": {"db", "description"},
        "required_on_create": {"db"},
    },
    "collection": {
        "id_field": "collection_id",
        "editable": {"collection", "notes", "order", "status"},
        "required_on_create": {"collection_id", "collection"},
    },
    "doc": {
        "id_field": "doc_id",
        "editable": {"doc", "concept", "date", "order", "status", "collection_id"},
        "required_on_create": {"doc_id", "doc", "collection_id"},
    },
    "block": {
        "id_field": "block_id",
        "editable": {"block", "content", "date", "order", "status",
                     "collection_id", "doc_id"},
        "required_on_create": {"block_id", "block", "content",
                               "collection_id", "doc_id"},
    },
}

OPS = {
    "create_db":          ("db", "create"),
    "edit_db":            ("db", "edit"),
    "create_collection":  ("collection", "create"),
    "edit_collection":    ("collection", "edit"),
    "create_doc":         ("doc", "create"),
    "edit_doc":           ("doc", "edit"),
    "create_block":       ("block", "create"),
    "edit_block":         ("block", "edit"),
    "retire_block":       ("block", "retire"),
    "restore_block":      ("block", "restore"),
    "move_block":         ("block", "move"),
}

META = {"op", "index", "version"}

RE_SLUG = re.compile(r"^[a-z0-9_]+$")
RE_INDEX = re.compile(r"^codex-[a-z0-9_]+$")
STATES = {"active", "retired"}


def key_for(kind, op):
    if kind == "db":
        return "db"
    return f"{kind}:{op[LEVELS[kind]['id_field']]}"


def plan(delta, es):
    """Validate the WHOLE delta against current ES state and return the
    write list. Raises DeltaError on any failure; nothing is written.

    Returns (writes, indexes_to_create, indexes_touched)."""

    if not isinstance(delta, dict):
        raise DeltaError("delta must be a JSON object")
    delta_id = delta.get("delta_id")
    if not delta_id or not isinstance(delta_id, str):
        raise DeltaError("missing delta_id")
    ops = delta.get("ops")
    if not isinstance(ops, list) or not ops:
        raise DeltaError("missing or empty 'ops' list")

    writes = []
    to_create = []
    touched = set()
    # simulated state: what would already exist if previous ops of this
    # same delta had been applied. Allows creating a doc and its blocks
    # in one delta without the validator complaining.
    simulated = {}

    def read(index, doc_id):
        if (index, doc_id) in simulated:
            return simulated[(index, doc_id)]
        if not es.index_exists(index):
            return None
        return es.get(index, doc_id)

    for i, op in enumerate(ops, 1):
        pos = f"op {i} ({op.get('op', '?')})"
        try:
            _validate_op(op, delta_id, es, read, simulated, writes,
                         to_create, touched)
        except DeltaError as e:
            raise DeltaError(f"{pos}: {e}")

    return writes, to_create, sorted(touched)


def _validate_op(op, delta_id, es, read, simulated, writes, to_create, touched):
    if not isinstance(op, dict):
        raise DeltaError("not an object")
    name = op.get("op")
    if name not in OPS:
        raise DeltaError(f"unknown operation '{name}'. "
                         f"Valid: {', '.join(sorted(OPS))}")
    kind, mode = OPS[name]
    level = LEVELS[kind]

    index = op.get("index")
    if not index or not RE_INDEX.match(index):
        raise DeltaError(f"invalid 'index': {index!r}. "
                         "Must be codex-<slug>: lowercase, digits and _")
    hist = index + "-hist"

    version = op.get("version")
    if not isinstance(version, int) or version < 1:
        raise DeltaError("'version' must be an integer >= 1")

    # --- the index exists, or this very operation is creating it
    if name == "create_db":
        if es.index_exists(index) or index in to_create:
            raise DeltaError(f"index {index} already exists. "
                             "create_db only creates new DBs")
        to_create.append(index)
    else:
        if not es.index_exists(index) and index not in to_create:
            raise DeltaError(f"index {index} does not exist. "
                             "Only create_db can create indexes")

    # --- allowed fields
    fields = set(op) - META
    unknown = fields - level["editable"] - {level["id_field"]}
    unknown.discard(None)
    if unknown:
        raise DeltaError(f"fields not allowed for {kind}: {sorted(unknown)}")

    # --- slugs
    for c in ("collection_id", "doc_id", "block_id"):
        if c in op and not RE_SLUG.match(str(op[c])):
            raise DeltaError(f"{c}={op[c]!r} is not a valid slug "
                             "(lowercase, digits and _)")

    if "status" in op and op["status"] not in STATES:
        raise DeltaError(f"invalid status {op['status']!r}. "
                         f"Valid: {sorted(STATES)}")

    if "order" in op and not isinstance(op["order"], int):
        raise DeltaError("'order' must be an integer")

    if kind != "db" and level["id_field"] not in op:
        raise DeltaError(f"missing '{level['id_field']}'")

    doc_id = key_for(kind, op)
    current = read(index, doc_id)

    # --- existence and version
    if mode == "create":
        if current is not None:
            raise DeltaError(f"{doc_id} already exists (at version "
                             f"{current['version']}). Use edit_{kind}")
        if version != 1:
            raise DeltaError(f"on create, version must be 1 (got {version})")
        missing = level["required_on_create"] - set(op)
        if missing:
            raise DeltaError(f"missing required fields: {sorted(missing)}")
        base = {}
    else:
        if current is None:
            raise DeltaError(f"{doc_id} does not exist in {index}")
        expected = current["version"] + 1
        if version != expected:
            raise DeltaError(f"version jump: {doc_id} is at "
                             f"{current['version']}, expected {expected}, "
                             f"got {version}")
        base = dict(current)

    # --- per-mode rules
    if mode == "retire":
        if base.get("status") != "active":
            raise DeltaError(f"only active items can be retired "
                             f"(currently {base.get('status')})")
        op = dict(op, status="retired")
    elif mode == "restore":
        if base.get("status") != "retired":
            raise DeltaError(f"only retired items can be restored "
                             f"(currently {base.get('status')})")
        op = dict(op, status="active")
    elif mode == "move":
        if "collection_id" not in op and "doc_id" not in op:
            raise DeltaError("move_block requires collection_id and/or doc_id")

    # --- referential integrity: the parent must exist
    if kind in ("doc", "block"):
        cid = op.get("collection_id", base.get("collection_id"))
        parent = read(index, f"collection:{cid}")
        if parent is None:
            raise DeltaError(f"collection '{cid}' does not exist in {index}")
    if kind == "block":
        did = op.get("doc_id", base.get("doc_id"))
        parent = read(index, f"doc:{did}")
        if parent is None:
            raise DeltaError(f"doc '{did}' does not exist in {index}")
        if parent.get("collection_id") != op.get("collection_id",
                                                 base.get("collection_id")):
            raise DeltaError(
                f"doc '{did}' lives in collection "
                f"'{parent.get('collection_id')}', not in "
                f"'{op.get('collection_id', base.get('collection_id'))}'")

    # --- build the full document
    new = dict(base)
    for c, v in op.items():
        if c not in META:
            new[c] = v
    new["type"] = kind
    new["version"] = version
    new["origin"] = delta_id
    new["created_at"] = now()
    if kind != "db":
        new.setdefault("status", "active")
        new.setdefault("order", 10)

    # --- a container with active children cannot be retired: they would
    #     vanish from the .md without anyone having retired them.
    if (kind in ("collection", "doc")
            and new.get("status") == "retired"
            and base.get("status") != "retired"):
        alive = _all_with_simulated(index, es, simulated)
        if kind == "collection":
            children = [d for d in alive if d.get("type") == "doc"
                        and d.get("collection_id") == op[level["id_field"]]
                        and d.get("status") == "active"]
            what = "docs"
        else:
            children = [b for b in alive if b.get("type") == "block"
                         and b.get("doc_id") == op[level["id_field"]]
                         and b.get("status") == "active"]
            what = "blocks"
        if children:
            raise DeltaError(
                f"cannot retire: {len(children)} active {what} remain "
                "inside. Retire them first, in this same delta if you want")

    simulated[(index, doc_id)] = new
    writes.append((index, doc_id, new))
    writes.append((hist, f"{doc_id}@v{version}", new))
    touched.add(index)


def _all_with_simulated(index, es, simulated):
    """The index contents as they would look if previous ops of this
    same delta had already been applied."""
    base = {}
    if es.index_exists(index):
        for d in es.get_all(index):
            k = key_for(d["type"], d) if d["type"] != "db" else "db"
            base[k] = d
    for (ix, doc_id), doc in simulated.items():
        if ix == index:
            base[doc_id] = doc
    return list(base.values())


def apply(writes, to_create, es):
    for index in to_create:
        es.create_index(index)
        es.create_index(index + "-hist")
    done = []
    for index, doc_id, body in writes:
        try:
            es.put(index, doc_id, body)
            done.append((index, doc_id))
        except DeltaError as e:
            raise DeltaError(
                f"write failed midway at {index}/{doc_id}: {e}\n"
                f"  WRITTEN BEFORE THE FAILURE: {done}\n"
                f"  This does not roll back by itself. "
                "Review manually before retrying.")
    return done