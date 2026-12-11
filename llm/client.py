# 轻量 LLM 客户端：仅用标准库 urllib，兼容任何 OpenAI 协议网关(DeepSeek/Qwen/OpenAI 等)。
# 容错：超时 + 指数退避重试；最终失败不抛给上层（chat 返回 None，交由调用方降级）。
import json
import os
import time
import urllib.error
import urllib.request

from telemetry.otel import incr, record_llm, span

try:
    from enterprise.quota import QuotaExceeded
except Exception:                      # 企业模块缺失时保持零依赖可跑
    class QuotaExceeded(Exception):    # type: ignore[no-redef]
        pass

# 只对这些状态码重试：请求格式/鉴权类 4xx 重试无意义，只会白等
_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


def _backoff(attempt: int, retry_after=None) -> float:
    """指数退避；服务端给了 Retry-After 就按它来（上限 30s）。"""
    if retry_after:
        try:
            return min(float(retry_after), 30.0)
        except (TypeError, ValueError):
            pass
    return min(0.5 * (2 ** attempt), 4)


class LLM:
    def __init__(self, budget=None):
        self.base = os.environ.get("LLM_BASE_URL", "").rstrip("/")
        self.key = os.environ.get("LLM_API_KEY", "")
        self.model = os.environ.get("LLM_MODEL", "")
        self.timeout = float(os.environ.get("LLM_TIMEOUT", "60"))
        # 采样温度：默认 0.2 保留一点表达多样性；评测跑分请设 LLM_TEMPERATURE=0 保证可复现
        self.temperature = float(os.environ.get("LLM_TEMPERATURE", "0.2"))
        self.max_retries = max(0, int(os.environ.get("LLM_MAX_RETRIES", "2")))
        self.budget = budget          # 每租户配额守卫（企业模式）

    @property
    def online(self) -> bool:
        return bool(self.base and self.key and self.model)

    def _charge(self, usage: dict) -> None:
        if not self.budget:
            return
        pt = int(usage.get("prompt_tokens", 0) or 0)
        ct = int(usage.get("completion_tokens", 0) or 0)
        pin = float(os.environ.get("LLM_PRICE_IN_PER_1K", "0"))
        pout = float(os.environ.get("LLM_PRICE_OUT_PER_1K", "0"))
        self.budget.charge(pt, ct, pt / 1000 * pin + ct / 1000 * pout)

    def _call(self, payload: dict) -> dict:
        """带重试的请求；全部失败时抛出最后一次异常（span 会记为 error）。"""
        try:
            from enterprise.redact import redact_payload
            payload = redact_payload(payload)      # PII 出网前脱敏
        except Exception:
            pass
        attempts = self.max_retries + 1
        with span("llm.chat", model=self.model or "unknown"):
            for i in range(attempts):
                if self.budget:
                    self.budget.before_call()      # 超限抛 QuotaExceeded，不重试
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
                    self._charge(usage)
                    return data
                except urllib.error.HTTPError as e:
                    # 4xx 多为请求/鉴权问题，重试无意义；只对限流与 5xx 退避
                    if e.code not in _RETRYABLE_STATUS or i >= attempts - 1:
                        raise
                    incr("llm_retries_total", 1, model=self.model or "unknown")
                    time.sleep(_backoff(i, e.headers.get("Retry-After")))
                except (urllib.error.URLError, TimeoutError, ConnectionError):
                    if i >= attempts - 1:
                        raise
                    incr("llm_retries_total", 1, model=self.model or "unknown")
                    time.sleep(_backoff(i))
        raise RuntimeError("LLM 重试耗尽")     # 循环内非抛即返回，此处不可达

    def chat(self, system: str, user: str, temperature: float | None = None) -> str | None:
        if not self.online:
            return None
        try:
            data = self._call({
                "model": self.model,
                "temperature": self.temperature if temperature is None else temperature,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}],
            })
        except QuotaExceeded:
            raise
        except Exception:
            return None
        return data["choices"][0]["message"]["content"]

    def chat_multi(self, messages: list, temperature: float | None = None) -> str | None:
        if not self.online:
            return None
        try:
            data = self._call({"model": self.model,
                               "temperature": self.temperature if temperature is None else temperature,
                               "messages": messages})
        except QuotaExceeded:
            raise
        except Exception:
            return None
        return data["choices"][0]["message"]["content"]

    def chat_tools(self, messages: list, tools: list,
                   temperature: float | None = None) -> dict | None:
        """原生 function calling：返回 assistant message（可能含 tool_calls）。

        与 chat_multi 同一套重试/计量/脱敏；失败返回 None，由策略降级。
        """
        if not self.online:
            return None
        try:
            data = self._call({"model": self.model,
                               "temperature": self.temperature if temperature is None else temperature,
                               "messages": messages, "tools": tools,
                               "tool_choice": "auto"})
        except QuotaExceeded:
            raise
        except Exception:
            return None
        try:
            return data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            return None
