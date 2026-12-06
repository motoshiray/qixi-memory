"""栖息（Qixi）：栖是记忆，息是感情。"""
import os


def setting(key, default=""):
    return os.environ.get("QIXI_" + key, default)


__version__ = "0.1.0"
