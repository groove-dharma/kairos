"""S3 transport for daemon-delta: one bucket (MinIO), one prefix per role.

S3 PUTs are atomic per object: an object is either fully visible or not
there at all, so there is no transfer-settling heuristic.
"""

import io
import os
import urllib.parse

from minio import Minio
from minio.commonconfig import CopySource
from minio.error import S3Error

BUCKET = os.environ.get("S3_BUCKET", "deltas")

PREFIXES = {
    "inbox": "inbox/",
    "applied": "applied/",
    "failed": "failed/",
    "acks": "acks/",
    "out": "out/",
    "state": "state/",
}


class Storage:
    """Thin S3 wrapper. Every path the daemon uses is bucket + prefix."""

    def __init__(self):
        u = urllib.parse.urlparse(os.environ.get(
            "S3_ENDPOINT", "http://minio:9000"))
        self.client = Minio(
            u.netloc,
            access_key=os.environ["S3_ACCESS_KEY"],
            secret_key=os.environ["S3_SECRET_KEY"],
            secure=(u.scheme == "https"),
        )

    def list_json(self, prefix):
        return sorted(o.object_name for o in self.client.list_objects(
            BUCKET, prefix=prefix, recursive=True)
            if o.object_name.endswith(".json"))

    def read(self, key):
        r = self.client.get_object(BUCKET, key)
        try:
            return r.read().decode()
        finally:
            r.close()
            r.release_conn()

    def write(self, key, text):
        data = text.encode()
        self.client.put_object(BUCKET, key, io.BytesIO(data), len(data))

    def exists(self, key):
        try:
            self.client.stat_object(BUCKET, key)
            return True
        except S3Error:
            return False

    def move(self, key, dest):
        # S3 has no rename: copy then delete. If the daemon dies in between,
        # the delta_id idempotency in the ledger absorbs the duplicate.
        self.client.copy_object(BUCKET, dest, CopySource(BUCKET, key))
        self.client.remove_object(BUCKET, key)