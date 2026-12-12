"""Unified DeepSeek ActionNode client with strict ledger accounting and budget-safe formatting."""
import fcntl
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from openai import OpenAI
from civstudy.common import append_json, now, plain


PRICING = {
    "peak": {"input": 0.30, "cached_input": 0.006, "output": 1.20},
    "off_peak": {"input": 0.15, "cached_input": 0.003, "output": 0.60},
}


def estimate_cost_usd(usage, started_ts):
    if not usage:
        return 0.0, "unknown"
    utc = datetime.fromtimestamp(started_ts, timezone.utc)
    peak = utc.weekday() < 5 and (1 <= utc.hour < 4 or 6 <= utc.hour < 10)
    rates = PRICING["peak" if peak else "off_peak"]
    prompt_toks = usage.get("prompt_tokens") or 0
    comp_toks = usage.get("completion_tokens") or 0
    cached = usage.get("prompt_cache_hit_tokens")
    if cached is None:
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    cost = ((prompt_toks - cached) * rates["input"] + cached * rates["cached_input"] + comp_toks * rates["output"]) / 1e6
    return cost, ("peak" if peak else "off_peak")


def query_balance_cny(api_key=None):
    key = api_key or os.environ.get("DEEPSEEK_API_KEY", "")
    if not key:
        return None
    req = urllib.request.Request("https://api.deepseek.com/user/balance", headers={"Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.load(r)
        for info in data.get("balance_infos", []):
            if info.get("currency") == "CNY":
                return float(info.get("total_balance", 0.0))
        if data.get("balance_infos"):
            return float(data["balance_infos"][0].get("total_balance", 0.0))
    except Exception:
        return None
    return None


def extract_json_object(raw_text):
    """Extract a JSON object from raw model output, tolerating markdown fences or trailing prose."""
    if not raw_text:
        raise ValueError("empty response content")
    text = raw_text.strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    for block in fenced:
        try:
            obj = json.loads(block)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = decoder.raw_decode(text, idx)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                continue
    # Last-resort regex extraction for truncated JSON containing action_id
    m = re.search(r'"action_id"\s*:\s*(\d+)', text)
    if m:
        reason_m = re.search(r'"reason"\s*:\s*"([^"]{0,300})', text)
        return {
            "action_id": int(m.group(1)),
            "reason": (reason_m.group(1) if reason_m else "recovered from partial JSON"),
            "recovered_partial": True,
        }
    raise ValueError("no valid JSON object found in content")


def validate_action_decision(obj, action_count, legal_menu=None):
    if not isinstance(obj, dict):
        raise ValueError("decision must be a JSON object")
    idx = obj.get("action_id")
    if isinstance(idx, str):
        s_idx = idx.strip()
        if s_idx.isdigit():
            idx = int(s_idx)
            obj["action_id"] = idx
        elif legal_menu:
            matches = [a["id"] for a in legal_menu if str(a.get("action_key", "")).strip() == s_idx and isinstance(a.get("id"), int)]
            if len(matches) == 1:
                idx = int(matches[0])
                obj["action_id"] = idx
    if isinstance(idx, bool) or not isinstance(idx, int) or not (0 <= idx < action_count):
        raise ValueError(f"action_id must be integer in 0..{action_count - 1}, got {idx!r}")
    if not isinstance(obj.get("reason"), str) or not obj["reason"].strip():
        obj["reason"] = str(obj.get("reason") or "selected legal action")[:200]
    if obj.get("chat") is not None:
        chat = str(obj["chat"]).strip()
        if chat.startswith("/"):
            chat = chat.lstrip("/")
        obj["chat"] = chat[:240]
    return obj


class LLMNodeClient:
    """AFlow-style parameterized LLM Node executor fixed to deepseek-flash with KV-cache telemetry."""

    def __init__(self, ledger_path, identity, shared_ledger_path=None, timeout_s=180, cache_aligned=True):
        self.ledger_path = Path(ledger_path)
        self.shared_ledger_path = Path(shared_ledger_path) if shared_ledger_path else None
        self.identity = dict(identity)
        self.model = "deepseek-flash"
        self.cache_aligned = bool(cache_aligned)
        self.episode_memory = None
        self.raw_context = None
        self.client = OpenAI(
            api_key=os.environ["DEEPSEEK_API_KEY"],
            base_url="https://api.deepseek.com",
            timeout=timeout_s,
            max_retries=1,
        )
        self.calls = []

    def invoke_node(
        self,
        node_name,
        system_prompt,
        user_payload,
        *,
        thinking=True,
        reasoning_effort="low",
        max_tokens=4096,
        json_mode=True,
        decision_id="step",
    ):
        user_str = user_payload if isinstance(user_payload, str) else json.dumps(plain(user_payload), ensure_ascii=False)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_str},
        ]
        return self.invoke_messages(
            node_name=node_name,
            messages=messages,
            thinking=thinking,
            reasoning_effort=reasoning_effort,
            max_tokens=max_tokens,
            json_mode=json_mode,
            decision_id=decision_id,
        )

    def invoke_messages(
        self,
        node_name,
        messages,
        *,
        thinking=True,
        reasoning_effort="low",
        max_tokens=4096,
        json_mode=True,
        decision_id="step",
    ):
        started = time.time()
        call_idx = len(self.calls)
        call_id = f"{decision_id}-{node_name}-c{call_idx}"
        kwargs = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "top_p": 1.0,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if thinking:
            kwargs["reasoning_effort"] = reasoning_effort
            kwargs["extra_body"] = {"thinking": {"type": "enabled"}}
        else:
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}

        rec = dict(
            self.identity,
            decision_id=decision_id,
            call_id=call_id,
            node_name=node_name,
            started_at=now(),
            request_model=self.model,
            thinking=thinking,
            reasoning_effort=reasoning_effort if thinking else "disabled",
            max_tokens=max_tokens,
            content="",
            finish_reason=None,
            usage=None,
            cost_usd=0.0,
            actual_model=None,
        )
        try:
            for wait_try in range(45):
                try:
                    reply = self.client.chat.completions.create(**kwargs)
                    break
                except BaseException as api_err:
                    sc = getattr(api_err, "status_code", None)
                    if sc in (402, 429, 502, 503) and wait_try < 44:
                        time.sleep(15)
                        continue
                    raise
            msg = reply.choices[0].message
            usage = reply.usage.model_dump() if reply.usage else None
            cost_usd, period = estimate_cost_usd(usage, started)
            p_toks = (usage or {}).get("prompt_tokens") or 0
            c_toks = (usage or {}).get("prompt_cache_hit_tokens")
            if c_toks is None:
                c_toks = ((usage or {}).get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            rec.update(
                actual_model=reply.model,
                content=msg.content or "",
                finish_reason=reply.choices[0].finish_reason,
                usage=usage,
                prompt_tokens=p_toks,
                cache_hit_tokens=c_toks,
                cache_hit_rate=round(c_toks / p_toks, 4) if p_toks > 0 else 0.0,
                cost_usd=cost_usd,
                price_period=period,
            )
            return rec
        except BaseException as exc:
            rec.update(error_type=type(exc).__name__, http_status=getattr(exc, "status_code", None))
            raise
        finally:
            rec.update(latency_s=time.time() - started, ended_at=now())
            append_json(self.ledger_path, rec)
            if self.shared_ledger_path:
                self.shared_ledger_path.parent.mkdir(parents=True, exist_ok=True)
                with self.shared_ledger_path.open("a") as f:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                    f.write(json.dumps(plain({k: v for k, v in rec.items() if k != "content"}), ensure_ascii=False) + "\n")
                    f.flush()
            self.calls.append(rec)
