import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlparse

LOCAL = {"127.0.0.1", "localhost", "::1"}


class ModelError(Exception):
    pass


SQLITE_MODEL = "hf.co/mradermacher/flash-sqlite-4b-GGUF:Q4_K_M"
OTHER_MODEL = "qwen2.5-coder:7b"
THINKS_FIRST = ("flash-sqlite", "arctic-text2sql")


def usual_model(target):
    return OTHER_MODEL if "://" in str(target or "") else SQLITE_MODEL


def only_sql(text):
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    blocks = re.findall(r"```(?:sql|sqlite)\b\s*(.*?)```", text, re.S | re.I) or re.findall(r"```(.*?)```", text, re.S)
    if not blocks and "```sql" in text:
        blocks = [text.rsplit("```sql", 1)[1]]
    return (blocks[-1] if blocks else text).strip()


class Ollama:
    def __init__(self, name=OTHER_MODEL, embed_name="", address="http://127.0.0.1:11434", timeout=300, room=0):
        parts = urlparse(address)
        if parts.scheme != "http" or parts.hostname not in LOCAL:
            raise ModelError("the model address must be on this computer")
        if "cloud" in name.lower() or "cloud" in embed_name.lower():
            raise ModelError("cloud models cost money and send data away, pick a local one")
        self.name, self.embed_name = name, embed_name
        self.address, self.timeout = address.rstrip("/"), timeout
        self.steps = any(part in name.lower() for part in THINKS_FIRST)
        self.room = room or (2048 if self.steps else 600)
        self.memory = 16384 if self.steps else 8192
        self.written = {}
        self.open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def _post(self, path, body):
        req = urllib.request.Request(self.address + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        try:
            with self.open(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 400 and "think" in body:
                return self._post(path, {k: v for k, v in body.items() if k != "think"})
            raise ModelError(f"Ollama answered {e.code}, is {body['model']} installed? If not, write this in a terminal: ollama pull {body['model']}") from e
        except (OSError, ValueError) as e:
            raise ModelError("Ollama is not running on this computer") from e

    def missing(self):
        try:
            with self.open(self.address + "/api/tags", timeout=3) as r:
                have = {str(m.get("name", "")).lower() for m in json.loads(r.read()).get("models", [])}
        except (OSError, ValueError, AttributeError):
            return "Ollama is not running. It is free, get it from ollama.com, start it and reload this page."
        for name in filter(None, (self.name, self.embed_name)):
            if (name if ":" in name.split("/")[-1] else name + ":latest").lower() not in have:
                return f"One model is not on this computer yet. Write this in a terminal and reload the page: ollama pull {name}"
        return ""

    def warm(self):
        try:
            self._post("/api/chat", {"model": self.name, "messages": [], "stream": False, "keep_alive": "30m", "options": {"num_ctx": self.memory}})
        except ModelError:
            pass

    def write(self, prompt):
        if prompt not in self.written:
            if len(self.written) >= 200:
                self.written.pop(next(iter(self.written)))
            self.written[prompt] = self.write_new(prompt)
        return self.written[prompt]

    def write_new(self, prompt):
        body = {"model": self.name, "stream": False, "keep_alive": "30m", "think": False, "messages": [{"role": "user", "content": prompt}],
                "options": {"temperature": 0, "seed": 1, "num_ctx": self.memory, "num_predict": self.room}}
        got = self._post("/api/chat", body)
        text = got.get("message", {}).get("content", "")
        if not text.strip() and got.get("done_reason") == "length":
            body["options"]["num_predict"] = self.room * 4
            text = self._post("/api/chat", body).get("message", {}).get("content", "")
        return text

    def write_sql(self, prompt):
        return only_sql(self.write(prompt))

    def embed(self, texts):
        out = []
        for i in range(0, len(texts), 64):
            out += self._post("/api/embed", {"model": self.embed_name, "input": texts[i:i + 64]})["embeddings"]
        return out
