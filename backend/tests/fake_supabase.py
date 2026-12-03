"""An in-memory stand-in for the Supabase Storage HTTP API, for tests.

SupabaseStorage is driven through the real storage3 client (the official SDK); only the HTTP
transport is replaced, so request building and error parsing are the SDK's own. Error bodies
follow Supabase's shape: {"statusCode": "404", "error": "not_found", "message": "Object not found"}.
"""

from __future__ import annotations

import json
from typing import Dict, Optional, Tuple
from urllib.parse import unquote

import httpx
from storage3 import SyncStorageClient

from app.storage import SupabaseStorage, storage_headers

URL = "https://example-ref.supabase.co"
BUCKET = "student-mindmap-files"
SECRET = "sb_secret_test-only-not-a-real-key"  # hyphens: not a real key format


def _err(http: int, status: str, error: str, message: str) -> httpx.Response:
    return httpx.Response(http, json={"statusCode": status, "error": error, "message": message})


class FakeSupabaseStorage:
    def __init__(self, bucket: str = BUCKET, key: str = SECRET):
        self.bucket = bucket
        self.key = key
        self.objects: Dict[str, Tuple[bytes, str]] = {}  # key -> (data, content type)
        self.down = False  # True: every request fails at the network level
        self.requests = []

    # -- transport -------------------------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if request.headers.get("apikey") != self.key:
            return _err(400, "403", "Unauthorized", "Invalid Compact JWS")
        if self.key.startswith("sb_") and "authorization" in request.headers:
            return _err(401, "401", "InvalidJWT", "Invalid JWT")  # sb_ keys must not be sent as Bearer
        parts = [unquote(p) for p in request.url.path.split("/")[3:]]  # after /storage/v1/
        route, rest = parts[0], parts[1:]
        if route == "object" and rest and rest[0] in ("info", "list"):
            action, bucket, path = rest[0], rest[1], "/".join(rest[2:])
        else:
            action, bucket, path = None, rest[0], "/".join(rest[1:])
        if bucket != self.bucket:
            return _err(400, "404", "Bucket not found", "Bucket not found")
        m = request.method
        if action == "info":
            return self._info(path)
        if action == "list":
            return self._list(json.loads(request.content))
        if m == "POST":
            return self._upload(request, path)
        if m == "GET":
            if path not in self.objects:
                return _err(400, "404", "not_found", "Object not found")
            data, ctype = self.objects[path]
            return httpx.Response(200, content=data, headers={"content-type": ctype})
        if m == "DELETE":
            gone = [p for p in json.loads(request.content)["prefixes"] if self.objects.pop(p, None) is not None]
            return httpx.Response(200, json=[{"name": p} for p in gone])
        return _err(400, "405", "invalid", f"unsupported {m}")

    def _upload(self, request: httpx.Request, path: str) -> httpx.Response:
        if path in self.objects and request.headers.get("x-upsert") != "true":
            return _err(400, "409", "Duplicate", "The resource already exists")
        body = request.content
        # multipart: the file part carries its own Content-Type header
        boundary = body.split(b"\r\n", 1)[0]
        ctype = "application/octet-stream"
        for chunk in body.split(boundary):
            if b'name="file"' in chunk:
                h, _, data = chunk.partition(b"\r\n\r\n")
                for line in h.split(b"\r\n"):
                    if line.lower().startswith(b"content-type:"):
                        ctype = line.split(b":", 1)[1].strip().decode()
                self.objects[path] = (data[:-2], ctype)  # strip the trailing CRLF
        return httpx.Response(200, json={"Key": f"{self.bucket}/{path}", "Id": "x"})

    def _info(self, path: str) -> httpx.Response:
        if path not in self.objects:
            return _err(400, "404", "not_found", "Object not found")
        data, ctype = self.objects[path]
        return httpx.Response(200, json={"name": path, "size": len(data), "content_type": ctype})

    def _list(self, body: dict) -> httpx.Response:
        prefix = body["prefix"].rstrip("/") + "/"
        limit, offset = body.get("limit", 100), body.get("offset", 0)
        names = {}
        for key in sorted(self.objects):
            if key.startswith(prefix):
                head, sep, _ = key[len(prefix):].partition("/")
                names.setdefault(head, None if sep else key)
        rows = [{"name": n, "id": ("id-" + k) if k else None} for n, k in sorted(names.items())]
        return httpx.Response(200, json=rows[offset:offset + limit])

    # -- helpers ---------------------------------------------------------------------------
    def storage(self, key: Optional[str] = None, bucket: Optional[str] = None) -> SupabaseStorage:
        http = httpx.Client(transport=httpx.MockTransport(self.handler))
        client = SyncStorageClient(f"{URL}/storage/v1/", storage_headers(key or self.key), http_client=http)
        name = bucket or self.bucket
        return SupabaseStorage(client.from_(name), name)
