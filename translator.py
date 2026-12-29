"""批量歌词翻译模块（M3）。

支持任意 OpenAI Chat Completions 兼容接口（从本地 .env 读取配置）：
- LLM_API_KEY
- LLM_BASE_URL（默认 https://api.openai.com/v1）
- LLM_MODEL（默认 gpt-4o-mini）

对整首歌词做一次性批量翻译，返回与原文行数严格对齐的中文译文列表。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None  # type: ignore[assignment]

_ENV_PATH = Path(__file__).resolve().parent / ".env"
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


@dataclass
class TranslatorConfig:
    api_key: str
    base_url: str
    model: str
    timeout: float = 45.0

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key.strip() and self.base_url.strip() and self.model.strip())


def load_translator_config(env_path: Path = _ENV_PATH) -> TranslatorConfig:
    if load_dotenv is not None and env_path.exists():
        load_dotenv(dotenv_path=env_path, override=False)

    api_key = os.getenv("LLM_API_KEY", "").strip()
    base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
    model = os.getenv("LLM_MODEL", "gpt-4o-mini").strip()
    timeout_raw = os.getenv("LLM_TIMEOUT", "45").strip()
    try:
        timeout = max(5.0, float(timeout_raw))
    except ValueError:
        timeout = 45.0

    return TranslatorConfig(
        api_key=api_key,
        base_url=base_url,
        model=model,
        timeout=timeout,
    )


def _extract_json_array(text: str) -> Optional[list[str]]:
    """从 LLM 回复中鲁棒地提取 JSON 字符串数组。"""
    raw = text.strip()
    # 去掉可能的 ```json ... ``` 代码块标记
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)

    # 优先直接解析
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed]
        if isinstance(parsed, dict):
            for key in ("translations", "lines", "lyrics", "data"):
                if isinstance(parsed.get(key), list):
                    return [str(item).strip() for item in parsed[key]]
    except json.JSONDecodeError:
        pass

    # 回退：截取最外层 [ ... ]
    start = raw.find("[")
    end = raw.rfind("]")
    if 0 <= start < end:
        try:
            parsed = json.loads(raw[start : end + 1])
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed]
        except json.JSONDecodeError:
            pass
    return None


def looks_like_chinese(lines: list[str], threshold: float = 0.5) -> bool:
    """简单判断歌词本身是否已经主要是中文，避免多余翻译。"""
    non_empty = [line.strip() for line in lines if line.strip()]
    if not non_empty:
        return True
    cjk_count = sum(1 for line in non_empty if _CJK_RE.search(line))
    return (cjk_count / len(non_empty)) >= threshold


class BatchTranslator:
    """整首批量歌词翻译器（OpenAI 兼容 Chat Completions）。"""

    def __init__(self, config: Optional[TranslatorConfig] = None) -> None:
        self.config = config or load_translator_config()

    @property
    def is_available(self) -> bool:
        return self.config.is_configured

    def translate_lines(
        self,
        lines: list[str],
        title: str = "",
        artist: str = "",
    ) -> Optional[list[str]]:
        """将整首歌词按行批量翻译为中文。

        返回长度与 lines 完全相同的列表；未配置或失败时返回 None。
        """
        if not self.is_available or not lines:
            return None

        if looks_like_chinese(lines):
            return None

        indexed_input = [{"i": idx, "text": text} for idx, text in enumerate(lines)]
        song_ctx = f"《{title}》 - {artist}" if title else "未知曲目"

        system_prompt = (
            "你是一位专业的歌词翻译者。请将输入的每行歌词准确、自然地翻译为简体中文，"
            "保留节奏感与意境。对于纯语气词、空白或无需翻译的重复拟声词，可保留简洁译法或留空。"
            "严格只返回一个 JSON 字符串数组，数组长度必须与输入行数完全一致，不要输出任何额外说明或 Markdown。"
        )
        user_prompt = (
            f"歌曲：{song_ctx}\n"
            f"总行数：{len(lines)}\n"
            f"待翻译歌词（JSON）：\n{json.dumps(indexed_input, ensure_ascii=False)}"
        )

        payload = {
            "model": self.config.model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        endpoint = f"{self.config.base_url}/chat/completions"

        try:
            with httpx.Client(timeout=self.config.timeout) as client:
                resp = client.post(endpoint, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
            content = data["choices"][0]["message"]["content"]
            translated = _extract_json_array(str(content))
            if translated is None or len(translated) != len(lines):
                return None
            return translated
        except Exception:
            return None
