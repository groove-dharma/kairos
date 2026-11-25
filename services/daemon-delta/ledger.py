"""Ledger: the applied-deltas memory, bound to the ES cluster_uuid.

A different cluster_uuid means a fresh deployment of this stack: log
loudly, reset the ledger, keep running. Idempotency by cluster.
"""

import json
from datetime import datetime, timezone

from storage import PREFIXES
from validation import log

MAX_LEDGER = 1000


def load_ledger(storage):
    key = PREFIXES["state"] + "ledger.json"
    if storage.exists(key):
        try:
            return json.loads(storage.read(key))
        except json.JSONDecodeError:
            log("ledger.json corrupt, starting from scratch")
    return {"applied": {}, "cluster_uuid": None}


def save_ledger(storage, led):
    if len(led["applied"]) > MAX_LEDGER:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        old = dict(sorted(led["applied"].items(),
                          key=lambda kv: kv[1]["when"])[:-MAX_LEDGER // 2])
        storage.write(f"{PREFIXES['state']}ledger-{stamp}.json",
                      json.dumps(old, indent=2, ensure_ascii=False))
        for k in old:
            del led["applied"][k]
        log(f"ledger rotated: {len(old)} entries to ledger-{stamp}.json")
    storage.write(f"{PREFIXES['state']}ledger.json",
                  json.dumps(led, indent=2, ensure_ascii=False))


def bind_cluster(led, es):
    """Bind the ledger to this ES cluster. A different cluster_uuid means
    a fresh deployment: log loudly, reset the ledger, keep running."""
    uuid = es.cluster_uuid()
    if led.get("cluster_uuid") == uuid:
        return
    if led.get("cluster_uuid") is not None:
        log(f"*** ledger belongs to another cluster ({led['cluster_uuid']}) ***")
        log(f"*** re-anchored to {uuid}; ledger reset ***")
        log("deltas from the previous ledger are not recorded here: "
            "rebuild from applied/ if needed")
    led["applied"] = {}
    led["cluster_uuid"] = uuid