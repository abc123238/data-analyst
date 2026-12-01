# 轻量 LLM 客户端：仅用标准库 urllib，兼容任何 OpenAI 协议网关(DeepSeek/Qwen/OpenAI 等)。
# 容错：超时 + 指数退避重试；最终失败不抛给上层（chat 返回 None，交由调用方降级）。
import os, json, time, urllib.request
from telemetry.otel import span, record_llm, incr


class LLM:
    def __init__(self):
        self.base = os.environ.get("LLM_BASE_URL", "").rstrip("/")
        self.key = os.environ.get("LLM_API_KEY", "")
        self.model = os.environ.get("LLM_MODEL", "")
        self.timeout = float(os.environ.get("LLM_TIMEOUT", "60"))
        self.max_retries = max(0, int(os.environ.get("LLM_MAX_RETRIES", "2")))

    @property
    def online(self) -> bool:
        return bool(self.base and self.key and self.model)

    def _call(self, payload: dict) -> dict:
        """带重试的请求；全部失败时抛出最后一次异常（span 会记为 error）。"""
        attempts = self.max_retries + 1
        with span("llm.chat", model=self.model or "unknown"):
            for i in range(attempts):
                try:
                    t0 = time.perf_counter()
                    body = json.dumps(payload).encode("utf-8")
                    req = urllib.request.Request(
                        f"{self.base}/chat/completions", data=body,
                        headers={"Authorization": f"Bearer {self.key}",
                                 "Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(req, timeout=self.timeout) as r:
                        data = json.load(r)
                    usage = data.get("usage") or {}
                    record_llm(self.model, usage.get("prompt_tokens", 0) or 0,
                               usage.get("completion_tokens", 0) or 0,
                               (time.perf_counter() - t0) * 1000)
                    return data
                except Exception:
                    if i < attempts - 1:
                        incr("llm_retries_total", 1, model=self.model or "unknown")
                        time.sleep(min(0.5 * (2 ** i), 4))   # 指数退避
                    else:
                        raise

    def chat(self, system: str, user: str, temperature: float = 0.2) -> str | None:
        if not self.online:
            return None
        try:
            data = self._call({
                "model": self.model, "temperature": temperature,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}],
            })
        except Exception:
            return None
        return data["choices"][0]["message"]["content"]

    def chat_multi(self, messages: list, temperature: float = 0.2) -> str | None:
        if not self.online:
            return None
        try:
            data = self._call({"model": self.model, "temperature": temperature, "messages": messages})
        except Exception:
            return None
        return data["choices"][0]["message"]["content"]
