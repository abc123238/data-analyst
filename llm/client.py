# 轻量 LLM 客户端：仅用标准库 urllib，兼容任何 OpenAI 协议网关(DeepSeek/Qwen/OpenAI 等)。
# 每次调用记录延迟/ token / 成本 到 telemetry；未配置 API Key 时 online=False，走离线确定性策略。
import os, json, time, urllib.request
from telemetry.otel import span, record_llm


class LLM:
    def __init__(self):
        self.base = os.environ.get("LLM_BASE_URL", "").rstrip("/")
        self.key = os.environ.get("LLM_API_KEY", "")
        self.model = os.environ.get("LLM_MODEL", "")

    @property
    def online(self) -> bool:
        return bool(self.base and self.key and self.model)

    def _call(self, payload: dict) -> dict:
        with span("llm.chat", model=self.model or "unknown"):
            t0 = time.perf_counter()
            body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base}/chat/completions", data=body,
                headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.load(r)
            latency_ms = (time.perf_counter() - t0) * 1000
            usage = data.get("usage") or {}
            record_llm(self.model, usage.get("prompt_tokens", 0) or 0,
                       usage.get("completion_tokens", 0) or 0, latency_ms)
        return data

    def chat(self, system: str, user: str, temperature: float = 0.2) -> str | None:
        if not self.online:
            return None
        data = self._call({
            "model": self.model, "temperature": temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        })
        return data["choices"][0]["message"]["content"]

    def chat_multi(self, messages: list, temperature: float = 0.2) -> str | None:
        if not self.online:
            return None
        data = self._call({"model": self.model, "temperature": temperature, "messages": messages})
        return data["choices"][0]["message"]["content"]
