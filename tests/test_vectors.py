"""向量这一路。默认用假的后端；本机回环地址上有 Ollama 和 bge-m3 时多跑一条真的。

缓存一律放临时目录，不碰用户的 ~/.cache。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from qixi.search import Hit, fuse, vector_text  # noqa: E402
from qixi.library import load_library  # noqa: E402
from qixi.service import LAZY_EMBED_LIMIT, Service  # noqa: E402
from qixi.vectors import (OllamaEmbedder, VectorCache, VectorSettings, VectorUnavailable,  # noqa: E402
                              normalize, text_key)

EXAMPLES = os.path.join(REPO, "examples", "cards")
CARD = """---
id: {id}
title: 第 {id} 张
date: 2025-01-{day:02d}
---
## 摘要
{summary}
"""


class FakeEmbedder:
    """按「概念」给向量：文字里出现哪个概念的任何一个说法，对应那一维就是 1。

    这样「发动机」和「舷外机」字面不同、向量相同，可以测出向量一路确实起了作用。
    """
    CONCEPTS = (("舷外机", "发动机", "马达"), ("船漆", "涂料", "颜色"), ("台风", "大风"), ("龙骨",), ("名字", "起名"))

    def __init__(self):
        self.calls = []
        self.fail = None

    def embed(self, texts, timeout=0):
        if self.fail:
            raise VectorUnavailable(self.fail)
        self.calls.append(list(texts))
        vectors = []
        for text in texts:
            vector = [1.0 if any(word in text for word in words) else 0.0 for words in self.CONCEPTS]
            vectors.append(normalize(vector + [0.05]))
        return vectors


class Base(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="qixi-vec-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.cache = os.path.join(self.directory, "cache", "vectors.json")
        self.fake = FakeEmbedder()

    def service(self, root=EXAMPLES, embedder=None, model="fake-model"):
        return Service(root, VectorSettings(model=model, cache=self.cache), embedder=embedder or self.fake)


class Hybrid(Base):
    def test_vector_finds_what_words_cannot(self):
        lexical_only = Service(EXAMPLES).search("涂料")
        self.assertIn("没找到", lexical_only)
        output = self.service().search("涂料", k=1, why=True)
        self.assertIn("[1] #8｜", output)
        self.assertIn("词面没对上；向量第 1", output)
        self.assertIn("全是靠向量排上来的", output)

    def test_agreement_of_both_routes_wins(self):
        output = self.service().search("龙骨", k=2, why=True)
        lines = output.splitlines()
        self.assertTrue(lines[0].startswith("[1] #3｜") or lines[0].startswith("[1] #9｜"), output)
        self.assertIn("词面第 1", output)
        self.assertNotIn("全是靠向量", output)

    def test_fuse_is_rank_based(self):
        cards = load_library(EXAMPLES).cards
        lexical = [Hit(card=cards[1], score=99.0, matched=1, asked=1), Hit(card=cards[2], score=0.1, matched=1, asked=1)]
        vector = [Hit(card=cards[2], cosine=0.9), Hit(card=cards[3], cosine=0.8)]
        self.assertEqual([hit.card.id for hit in fuse(lexical, vector, 3)], [2, 1, 3])

    def test_held_card_is_never_embedded_or_returned(self):
        service = self.service()
        output = service.search("信", k=20, mode="vector")
        self.assertNotIn("#10", output)
        sent = [text for call in self.fake.calls for text in call]
        self.assertFalse(any("没寄出" in text for text in sent))
        self.assertIn("扣住的 1 张没有送去算", service.embed_all(out=open(os.devnull, "w")))

    def test_feel_and_body_are_not_embedded(self):
        card = load_library(EXAMPLES).cards[5]
        self.assertNotIn("高兴", vector_text(card))
        self.assertNotIn("青蒲", vector_text(card))

    def test_cache_has_no_card_text_and_is_private(self):
        self.service().search("龙骨")
        with open(self.cache, encoding="utf-8") as handle:
            raw = handle.read()
        self.assertNotIn("老周", raw)
        self.assertEqual(set(json.loads(raw)), {"model", "items"})
        self.assertEqual(os.stat(self.cache).st_mode & 0o777, 0o600)

    def test_vectors_are_cached_by_text(self):
        self.service().search("龙骨")
        second = FakeEmbedder()
        self.service(embedder=second).search("龙骨")
        self.assertEqual(second.calls, [["龙骨"]])


class Degrading(Base):
    def test_unreachable_says_so_and_still_answers(self):
        self.fake.fail = "连不上假的后端"
        output = self.service().search("龙骨")
        self.assertEqual(output.splitlines()[0], "⚠ 向量未启用：连不上假的后端。这次只按词找。")
        self.assertIn("#3｜", output)

    def test_vector_mode_falls_back_loudly(self):
        self.fake.fail = "坏了"
        output = self.service().search("龙骨", mode="vector")
        self.assertIn("⚠ 向量未启用：坏了", output)
        self.assertIn("#3｜", output)

    def test_non_loopback_address_is_refused(self):
        for url in ("http://example.com:11434", "https://127.0.0.1:11434", "http://10.0.0.5:11434"):
            with self.assertRaises(VectorUnavailable):
                OllamaEmbedder(url)
            service = Service(EXAMPLES, VectorSettings(url=url, cache=self.cache))
            self.assertIn("只接受本机回环地址", service.search("龙骨"))
            self.assertIn("只接受本机回环地址", service.stats())

    def test_many_missing_vectors_are_not_computed_inside_a_query(self):
        root = os.path.join(self.directory, "cards")
        os.mkdir(root)
        for number in range(1, LAZY_EMBED_LIMIT + 3):
            with open(os.path.join(root, f"card-{number}.md"), "w", encoding="utf-8") as handle:
                handle.write(CARD.format(id=number, day=number, summary="台风" if number == 2 else "平常的一天"))
        service = self.service(root=root)
        output = service.search("台风")
        self.assertIn("卡库还没有算过向量", output)
        self.assertEqual(self.fake.calls, [])
        self.assertIn("#2｜", output)
        self.assertIn(f"新算 {LAZY_EMBED_LIMIT + 2} 张", service.embed_all(out=open(os.devnull, "w")))
        self.assertNotIn("还没有向量", service.search("大风", k=1))
        self.assertIn("#2｜", service.search("大风", k=1))

    def test_edited_card_is_reembedded_and_old_vector_pruned(self):
        root = os.path.join(self.directory, "cards")
        os.mkdir(root)
        path = os.path.join(root, "a.md")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(CARD.format(id=1, day=1, summary="平常的一天"))
        service = self.service(root=root)
        service.search("马达")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(CARD.format(id=1, day=1, summary="装上了舷外机"))
        os.utime(path, None)
        self.assertIn("向量第 1（相似度 1.00）", service.search("马达", why=True))
        self.assertIn("清掉旧向量 1 条", service.embed_all(out=open(os.devnull, "w")))

    def test_model_change_discards_cache(self):
        self.service(model="model-a").search("龙骨")
        other = FakeEmbedder()
        output = self.service(embedder=other, model="model-b").search("龙骨")
        self.assertIn("另一个模型（model-a）算的，已作废", output)
        self.assertEqual(sum(len(call) for call in other.calls[:-1]), 9)   # 9 张卡分批重算，最后一次是问句
        self.assertNotIn("已作废", self.service(embedder=other, model="model-b").search("龙骨"))

    def test_corrupt_cache_is_rebuilt(self):
        os.makedirs(os.path.dirname(self.cache))
        with open(self.cache, "w", encoding="utf-8") as handle:
            handle.write("{不是 JSON")
        self.assertIn("#3｜", self.service().search("龙骨"))
        self.assertEqual(len(VectorCache(self.cache, "fake-model").items), 9)

    def test_cache_key_is_text_hash(self):
        self.assertEqual(len(text_key("甲")), 64)
        self.assertNotEqual(text_key("甲"), text_key("乙"))


def live_ollama_has(model):
    if os.environ.get("QIXI_SKIP_LIVE"):
        return False
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:11434/api/tags", timeout=1) as response:
            names = [item.get("name", "") for item in json.loads(response.read()).get("models", [])]
    except Exception:
        return False
    return any(name.split(":")[0] == model for name in names)


@unittest.skipUnless(live_ollama_has("bge-m3"), "本机没有 Ollama 或没有 bge-m3（或设了 QIXI_SKIP_LIVE）")
class LiveOllama(Base):
    def test_real_vectors_rank_a_paraphrase_first(self):
        service = Service(EXAMPLES, VectorSettings(cache=self.cache))
        self.assertIn("新算 9 张", service.embed_all(out=open(os.devnull, "w")))
        output = service.search("涂料选哪种色调", k=3, why=True)
        self.assertIn("[1] #8｜", output)
        self.assertIn("词面没对上；向量第 1", output)


if __name__ == "__main__":
    unittest.main()
