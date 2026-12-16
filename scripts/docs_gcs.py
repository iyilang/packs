#!/usr/bin/env python3
"""Minimal GCS JSON API client for immutable objects and conditional pointers."""
import base64
import hashlib
import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request


class GcsError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MetadataToken:
    def __init__(self, url="http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"):
        self.url = url
        self.value = None
        self.until = 0

    def __call__(self):
        if self.value is None or time.monotonic() >= self.until:
            request = urllib.request.Request(self.url, headers={"Metadata-Flavor": "Google"})
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=10) as response:
                payload = json.load(response)
            self.value = payload["access_token"]
            self.until = time.monotonic() + max(0, int(payload["expires_in"]) - 60)
        return self.value


class GCS:
    def __init__(self, bucket, *, endpoint="https://storage.googleapis.com", token=None, timeout=60):
        if not bucket or "/" in bucket:
            raise ValueError("invalid bucket")
        self.bucket = bucket
        self.endpoint = endpoint.rstrip("/")
        self.token = token if token is not None else MetadataToken()
        self.timeout = timeout
        self.opener = urllib.request.build_opener(_NoRedirect())

    def _request(self, method, path, *, data=None, content_type=None, retry=True, max_bytes=None):
        url = self.endpoint + path
        for attempt in range(3 if retry else 1):
            headers = {"Authorization": "Bearer " + self.token()}
            if content_type:
                headers["Content-Type"] = content_type
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with self.opener.open(req, timeout=self.timeout) as response:
                    raw = response.read(max_bytes + 1) if max_bytes is not None else response.read()
                    if max_bytes is not None and len(raw) > max_bytes:
                        raise ValueError("GCS object exceeds read limit")
                    return raw
            except urllib.error.HTTPError as error:
                status = error.code
                error.close()
                if retry and attempt < 2 and (status == 429 or 500 <= status <= 599):
                    time.sleep(0.1 * (2 ** attempt))
                    continue
                raise GcsError(status, f"GCS {method} failed: HTTP {status}") from error
            except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
                if retry and attempt < 2:
                    time.sleep(0.1 * (2 ** attempt))
                    continue
                raise GcsError(None, f"GCS {method} transport failed") from error
        raise AssertionError("unreachable")

    def _object(self, name):
        if not name:
            raise ValueError("empty object name")
        return "/storage/v1/b/" + urllib.parse.quote(self.bucket, safe="") + "/o/" + urllib.parse.quote(name, safe="")

    def metadata(self, name):
        try:
            return json.loads(self._request("GET", self._object(name), max_bytes=1024 * 1024))
        except GcsError as error:
            if error.status == 404:
                return None
            raise

    def get(self, name, max_bytes=64 * 1024 * 1024):
        metadata = self.metadata(name)
        if metadata is None:
            return None
        if max_bytes is not None and (int(metadata["size"]) < 0 or int(metadata["size"]) > max_bytes):
            raise ValueError("GCS object exceeds read limit")
        generation = int(metadata["generation"])
        raw = self._request("GET", self._object(name) + "?alt=media&generation=" + str(generation),
                            max_bytes=max_bytes)
        if max_bytes is not None and len(raw) != int(metadata["size"]):
            raise ValueError("GCS object size mismatch")
        return raw, generation

    def _upload(self, name, data, generation, *, retry):
        query = urllib.parse.urlencode({"uploadType": "media", "name": name, "ifGenerationMatch": generation})
        path = "/upload/storage/v1/b/" + urllib.parse.quote(self.bucket, safe="") + "/o?" + query
        return json.loads(self._request("POST", path, data=data, content_type="application/octet-stream", retry=retry))

    def create(self, name, data):
        try:
            return self._upload(name, data, 0, retry=True)
        except GcsError as error:
            if error.status not in (403, 412):
                raise
            existing = self.metadata(name)
            md5 = base64.b64encode(hashlib.md5(data).digest()).decode("ascii")
            if existing is None or int(existing["size"]) != len(data) or existing.get("md5Hash") != md5:
                raise GcsError(error.status, f"immutable object conflict: {name}") from error
            return existing

    def cas(self, name, data, generation):
        return self._upload(name, data, generation, retry=False)
