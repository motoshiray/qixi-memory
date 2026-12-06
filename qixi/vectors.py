"""向量：可选的第二路。

只走本机回环地址上的 Ollama。任何一步不通，都抛 VectorUnavailable 并带上原因，
由上层写进输出；不许悄悄退回只按词找。

向量缓存放在卡目录之外，里面只有「文字的 sha256 → 向量」，没有卡的原文。
"""
from __future__ import annotations

import array
import base64
import hashlib
import json
import math
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "bge-m3"
LOOPBACK = ("127.0.0.1", "localhost", "::1")
QUERY_TIMEOUT_S = 8.0
BUILD_TIMEOUT_S = 60.0
BATCH = 8


class VectorUnavailable(Exception):
    """向量这一路用不了。str() 是给人看的原因。"""


@dataclass
class VectorSettings:
    url: str = DEFAULT_URL
    model: str = DEFAULT_MODEL
    cache: str = ""          # 空 = 按卡目录算一个默认位置


def text_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize(vector: Sequence[float]) -> List[float]:
    length = math.sqrt(sum(value * value for value in vector))
    if not length:
        raise VectorUnavailable("模型返回了全零向量")
    return [value / length for value in vector]


def dot(left: Sequence[float], right: Sequence[float]) -> float:
    return sum(a * b for a, b in zip(left, right))


class OllamaEmbedder:
    """本机 Ollama 的 /api/embed。只接受回环地址，不走代理。"""

    def __init__(self, url: str = DEFAULT_URL, model: str = DEFAULT_MODEL):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "http" or (parsed.hostname or "") not in LOOPBACK:
            raise VectorUnavailable(f"向量服务地址只接受本机回环地址，{url!r} 不是")
        self.url = url.rstrip("/")
        self.model = model
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def embed(self, texts: Sequence[str], timeout: float = QUERY_TIMEOUT_S) -> List[List[float]]:
        request = urllib.request.Request(
            self.url + "/api/embed",
            data=json.dumps({"model": self.model, "input": list(texts)}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with self._opener.open(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise VectorUnavailable(f"Ollama 里没有模型 {self.model}（要自己先 ollama pull）") from None
            raise VectorUnavailable(f"Ollama 返回 HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise VectorUnavailable(f"连不上 {self.url} 的 Ollama（{type(exc).__name__}）") from None
        vectors = payload.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise VectorUnavailable("Ollama 返回的向量条数和请求的不一样")
        return [normalize(vector) for vector in vectors]


def default_cache_path(card_root: str) -> str:
    from . import setting
    base = setting("CACHE") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"), "qixi")
    name = hashlib.sha256(os.path.abspath(card_root).encode("utf-8")).hexdigest()[:16]
    return os.path.join(base, f"vectors-{name}.json")


class VectorCache:
    """「文字 sha256 → 归一化向量」。换了模型就整个作废，不拿旧向量凑合。"""

    def __init__(self, path: str, model: str):
        self.path = path
        self.model = model
        self.items: Dict[str, List[float]] = {}
        self.discarded_model: Optional[str] = None
        self.dirty = False
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            # 缓存坏了：当作没有，下次保存时覆盖。向量可以重算，不值得为它停下来。
            self.dirty = True
            return
        if data.get("model") != self.model:
            self.discarded_model = str(data.get("model"))
            self.dirty = True
            return
        for key, encoded in (data.get("items") or {}).items():
            values = array.array("f")
            try:
                values.frombytes(base64.b64decode(encoded))
            except (ValueError, TypeError):
                continue
            self.items[key] = list(values)

    def get(self, key: str) -> Optional[List[float]]:
        return self.items.get(key)

    def put(self, key: str, vector: Sequence[float]) -> None:
        self.items[key] = list(vector)
        self.dirty = True

    def keep_only(self, keys: Iterable[str]) -> int:
        wanted = set(keys)
        stale = [key for key in self.items if key not in wanted]
        for key in stale:
            del self.items[key]
        self.dirty = self.dirty or bool(stale)
        return len(stale)

    def save(self) -> None:
        if not self.dirty:
            return
        directory = os.path.dirname(self.path)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        payload = {"model": self.model, "items": {
            key: base64.b64encode(array.array("f", vector).tobytes()).decode("ascii")
            for key, vector in self.items.items()}}
        descriptor, temporary = tempfile.mkstemp(prefix=".vectors-", dir=directory)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        self.dirty = False
        self.discarded_model = None   # 已经按新模型重写，不用再提醒
