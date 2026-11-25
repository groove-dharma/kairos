"""Elasticsearch client for daemon-delta: plain urllib, no external deps."""

import json
import urllib.error
import urllib.parse
import urllib.request

from validation import DeltaError


class EsClient:
    def __init__(self, url):
        self.url = url.rstrip("/")

    def _request(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"{self.url}{path}", data=data, method=method,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read().decode()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            err_body = e.read().decode()
            if e.code == 404:
                return None
            raise DeltaError(
                f"ES {e.code} on {method} {path}: {err_body[:400]}")
        except urllib.error.URLError as e:
            raise DeltaError(f"cannot reach ES at {self.url}: {e.reason}")

    def cluster_uuid(self):
        r = self._request("GET", "/")
        return (r or {}).get("cluster_uuid", "unknown")

    def index_exists(self, index):
        return self._request("GET", f"/{index}") is not None

    def create_index(self, index):
        self._request("PUT", f"/{index}", {})

    def get(self, index, doc_id):
        quoted = urllib.parse.quote(doc_id, safe="")
        r = self._request("GET", f"/{index}/_doc/{quoted}")
        return r["_source"] if r and r.get("found") else None

    def put(self, index, doc_id, body):
        quoted = urllib.parse.quote(doc_id, safe="")
        self._request("PUT", f"/{index}/_doc/{quoted}", body)

    def refresh(self, index):
        self._request("POST", f"/{index}/_refresh")

    def get_all(self, index):
        r = self._request("POST", f"/{index}/_search",
                          {"query": {"match_all": {}}, "size": 10000})
        if not r:
            return []
        return [h["_source"] for h in r["hits"]["hits"]]