"""AI 助答客户端(OpenAI 兼容接口)与离线素材生成器(标准 Word .docx / Windows 原生英文语音 .wav)。"""
from __future__ import annotations

import io
import json
import math
import os
import re
import struct
import subprocess
import tempfile
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as xml_escape
import zipfile


AI_PROVIDER_PRESETS: Dict[str, Dict[str, str]] = {
    "deepseek": {
        "name": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
    },
    "qwen": {
        "name": "通义千问 (DashScope)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
    },
    "kimi": {
        "name": "Kimi (Moonshot)",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
    },
    "zhipu": {
        "name": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
    },
    "openai": {
        "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
    "ollama": {
        "name": "本地 Ollama (免 Key)",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
    },
    "custom": {
        "name": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "model": "",
    },
}


@dataclass
class AIAssistantConfig:
    """扩展老师作业助答与素材策略配置（API Key 默认仅驻留内存不落盘明文）。"""

    enabled: bool = False
    provider: str = "deepseek"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str = ""
    model: str = "deepseek-chat"
    timeout_seconds: int = 45
    auto_submit_exam: bool = True
    auto_generate_assets: bool = True

    def is_ready(self) -> bool:
        if not self.enabled:
            return False
        base = (self.base_url or "").strip()
        mdl = (self.model or "").strip()
        if not base or not mdl:
            return False
        if self.provider == "ollama" or base.startswith(("http://127.0.0.1", "http://localhost")):
            return True
        return bool((self.api_key or "").strip())

    def chat_endpoint(self) -> str:
        base = (self.base_url or "").strip().rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def to_safe_dict(self) -> Dict[str, Any]:
        """导出可持久化配置（严禁将 api_key 写入本地配置文件）。"""
        return {
            "enabled": bool(self.enabled),
            "provider": str(self.provider or "deepseek"),
            "base_url": str(self.base_url or "").strip(),
            "model": str(self.model or "").strip(),
            "timeout_seconds": int(self.timeout_seconds or 45),
            "auto_submit_exam": bool(self.auto_submit_exam),
            "auto_generate_assets": bool(self.auto_generate_assets),
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "AIAssistantConfig":
        if not isinstance(data, dict):
            return cls()
        try:
            timeout = max(10, min(180, int(data.get("timeout_seconds") or 45)))
        except (TypeError, ValueError, OverflowError):
            timeout = 45
        return cls(
            enabled=data.get("enabled", False) is True,
            provider=str(data.get("provider", "deepseek") or "deepseek"),
            base_url=str(data.get("base_url", "https://api.deepseek.com/v1") or ""),
            api_key=str(data.get("api_key", "") or ""),
            model=str(data.get("model", "deepseek-chat") or ""),
            timeout_seconds=timeout,
            auto_submit_exam=data.get("auto_submit_exam", True) is True,
            auto_generate_assets=data.get("auto_generate_assets", True) is True,
        )


def _extract_json_block(text: str) -> Any:
    raw = (text or "").strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.I)
    if m:
        raw = m.group(1).strip()
    try:
        return json.loads(raw)
    except Exception:
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        return json.loads(raw[start : end + 1])
    raise ValueError("无法从模型返回内容解析 JSON 结构")


class AIAssistant:
    """OpenAI 兼容接口调用器，服务于试卷作答、英文写作、讨论回帖与口语稿生成。"""

    def __init__(self, config: Optional[AIAssistantConfig] = None):
        self.config = config or AIAssistantConfig()

    def is_ready(self) -> bool:
        return self.config.is_ready()

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.35,
        max_tokens: int = 1800,
    ) -> str:
        if not self.is_ready():
            raise RuntimeError("AI 助答未启用或缺少接口地址/API Key/模型配置")

        payload = {
            "model": self.config.model.strip(),
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "WelearnDesktopAssistant/1.1",
        }
        key = (self.config.api_key or "").strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"

        req = urllib.request.Request(
            self.config.chat_endpoint(),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore")
            if key:
                detail = detail.replace(key, "[已隐藏]")
            detail = detail[:240]
            raise RuntimeError(f"AI 接口返回 HTTP {e.code}: {detail}") from e
        except Exception as e:
            raise RuntimeError(f"AI 接口调用失败: {e}") from e

        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("AI 接口未返回有效候选内容")
        msg = choices[0].get("message") or {}
        content = str(msg.get("content") or "").strip()
        if not content:
            raise RuntimeError("AI 接口返回内容为空")
        return content

    def test_connection(self) -> Tuple[bool, str]:
        try:
            reply = self.chat(
                "You are a connectivity check helper.",
                "Reply with OK only.",
                temperature=0.0,
                max_tokens=16,
            )
            return True, f"连接成功，模型响应: {reply[:40]}"
        except Exception as e:
            return False, str(e)

    def solve_exam_questions(
        self,
        questions: List[dict],
        page_context: str = "",
        batch_size: int = 12,
    ) -> Dict[str, Any]:
        """对解析出的试卷题目逐批给出结构化答案映射 {qid: answer}。"""
        answers: Dict[str, Any] = {}
        pending: List[dict] = []

        for q in questions:
            qid = str(q.get("qid") or "")
            if not qid:
                continue
            sol = q.get("solution")
            if sol not in (None, "", []):
                answers[qid] = sol
            else:
                pending.append(q)

        if not pending or not self.is_ready():
            return answers

        sys_prompt = (
            "You are an experienced university English exam assistant. "
            "Given exam questions in JSON, return ONLY a valid JSON object mapping each question's 'qid' "
            "to its best answer. "
            "For 'radio' or 'select', return the exact option 'value' string from options. "
            "For 'checkbox', return a JSON array of exact option 'value' strings. "
            "For 'text' or 'textarea', return a concise, grammatically accurate answer string. "
            "Do not add explanations outside the JSON object."
        )

        ctx_snip = (page_context or "").strip()[:1800]
        for start in range(0, len(pending), max(1, batch_size)):
            chunk = pending[start : start + batch_size]
            compact = []
            for q in chunk:
                compact.append({
                    "qid": q.get("qid"),
                    "qtype": q.get("qtype"),
                    "stem": (q.get("stem") or "")[:600],
                    "options": q.get("options") or [],
                })
            user_prompt = json.dumps(
                {"context": ctx_snip, "questions": compact},
                ensure_ascii=False,
            )
            raw = self.chat(sys_prompt, user_prompt, temperature=0.15, max_tokens=2000)
            parsed = _extract_json_block(raw)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    if k and v not in (None, ""):
                        answers[str(k)] = v

        return answers

    def generate_writing(
        self,
        title: str,
        prompt_text: str,
        min_words: int = 120,
    ) -> Tuple[str, str]:
        """生成主观写作/作文/翻译内容，返回 (正文, 来源 ai|fallback)。"""
        clean_title = (title or "English Writing Assignment").strip()
        clean_prompt = (prompt_text or "").strip()[:2200]
        target_words = max(60, min(600, int(min_words or 120)))

        if self.is_ready():
            sys_prompt = (
                "You are a conscientious college student completing an English writing or translation assignment. "
                "Write naturally, clearly, and directly addressing the prompt without markdown formatting or headings."
            )
            user_prompt = (
                f"Task Title: {clean_title}\n"
                f"Requirements / Prompt:\n{clean_prompt or 'Write a clear academic reflection on this unit topic.'}\n"
                f"Target length: around {target_words} words (or follow any specific word-count or translation rule in the prompt). "
                "Output only the final submission text."
            )
            text = self.chat(sys_prompt, user_prompt, temperature=0.55, max_tokens=1600)
            return text.strip(), "ai"

        # 离线兜底模板：紧扣题目标题，结构完整，并由上层日志如实提示来源
        topic = re.sub(r"[\[\]【】()（）]", " ", clean_title).strip() or "this course topic"
        fallback = (
            f"In modern university study, reflecting carefully on {topic} helps students build both practical skills "
            f"and critical thinking. First, understanding the core ideas behind {topic} enables us to connect classroom "
            f"knowledge with real-world communication rather than memorizing isolated rules. Second, regular practice "
            f"and self-review make it much easier to notice subtle details, organize arguments logically, and express "
            f"ideas accurately. Moreover, discussing different perspectives with classmates broadens our horizon and "
            f"encourages independent judgment. In conclusion, approaching {topic} with patience, clear structure, and "
            f"consistent effort leads to steady and meaningful progress in language learning."
        )
        return fallback, "fallback"

    def generate_discussion_reply(
        self,
        title: str,
        topic_text: str,
        existing_replies: Optional[List[str]] = None,
    ) -> Tuple[str, str]:
        """生成讨论区发帖/回帖/同伴互评内容，返回 (正文, 来源 ai|fallback)。"""
        clean_title = (title or "Course Discussion").strip()
        clean_topic = (topic_text or "").strip()[:1600]
        sample_replies = [r.strip()[:240] for r in (existing_replies or [])[:4] if (r or "").strip()]

        if self.is_ready():
            sys_prompt = (
                "You are a college student participating thoughtfully in an online course discussion or peer review. "
                "Write a natural, respectful, and specific response in 3 to 5 sentences. Match the language of the prompt "
                "(default English if English course). Output only the reply text."
            )
            user_prompt = (
                f"Discussion Title: {clean_title}\n"
                f"Topic: {clean_topic or clean_title}\n"
                + (
                    "Existing peer posts for context:\n- " + "\n- ".join(sample_replies)
                    if sample_replies
                    else ""
                )
            )
            text = self.chat(sys_prompt, user_prompt, temperature=0.6, max_tokens=500)
            return text.strip(), "ai"

        topic = re.sub(r"[\[\]【】()（）]", " ", clean_title).strip() or "this topic"
        fallback = (
            f"I find the discussion on {topic} very insightful. From my perspective, combining clear examples with "
            f"structured reasoning makes the main idea much easier to appreciate in everyday contexts. It is also "
            f"helpful to compare different viewpoints and reflect on how these ideas apply to our own study habits."
        )
        return fallback, "fallback"

    def generate_oral_script(self, title: str, prompt_text: str) -> Tuple[str, str]:
        """提取或生成适合朗读合成的英文口语稿，返回 (文本, 来源 prompt|ai|fallback)。"""
        clean_prompt = (prompt_text or "").strip()
        # 若题干中直接给出大段英文朗读文本，优先抽取朗读句
        en_sentences = re.findall(r"[A-Za-z][A-Za-z0-9 ,;:'\"-]{20,}[.!?]", clean_prompt)
        if en_sentences and any(k in (title + clean_prompt).lower() for k in ("read aloud", "朗读", "跟读", "复述")):
            script = " ".join(en_sentences[:6]).strip()
            if len(script) >= 25:
                return script, "prompt"

        if self.is_ready():
            sys_prompt = (
                "You are an English learner preparing a short spoken response for a speaking task. "
                "Write 3 to 5 clear, natural spoken English sentences suitable for reading aloud. "
                "Output plain English text only without bullet points."
            )
            user_prompt = f"Task Title: {title}\nPrompt: {clean_prompt[:1200]}"
            text = self.chat(sys_prompt, user_prompt, temperature=0.5, max_tokens=300)
            return text.strip(), "ai"

        topic = re.sub(r"[^\x20-\x7E]", " ", title or "").strip()
        topic = " ".join(topic.split()) or "today's topic"
        fallback = (
            f"Hello everyone. Today I would like to briefly share my thoughts on {topic}. "
            f"I believe steady practice, active listening, and clear organization are the keys to effective communication. "
            f"Thank you for listening."
        )
        return fallback, "fallback"


# =============================================================================
# 零依赖离线素材生成器: 标准 Word (.docx) 与 英文语音 (.wav)
# =============================================================================

def build_docx_bytes(title: str, body_text: str) -> bytes:
    """用 Python 标准库生成 100% 合规的 OOXML Word (.docx) 二进制内容，Word/WPS 均可直接打开。"""
    paragraphs = [p.strip() for p in re.split(r"\r?\n+", body_text or "") if p.strip()]
    if not paragraphs:
        paragraphs = ["Submitted via desktop study workspace."]

    p_xml_parts: List[str] = []
    if (title or "").strip():
        t_esc = xml_escape(title.strip())
        p_xml_parts.append(
            f'<w:p><w:r><w:rPr><w:b/><w:sz w:val="28"/></w:rPr><w:t xml:space="preserve">{t_esc}</w:t></w:r></w:p>'
        )
    for para in paragraphs:
        esc = xml_escape(para)
        p_xml_parts.append(
            f'<w:p><w:r><w:rPr><w:sz w:val="24"/></w:rPr><w:t xml:space="preserve">{esc}</w:t></w:r></w:p>'
        )

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        + "".join(p_xml_parts)
        + "<w:sectPr/></w:body></w:document>"
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml.encode("utf-8"))
        zf.writestr("_rels/.rels", rels_xml.encode("utf-8"))
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
    return buf.getvalue()


def _build_fallback_pcm_wav(duration_sec: float = 3.0, sample_rate: int = 16000) -> Tuple[bytes, float]:
    """当系统无可用 TTS 语音包时，生成标准 16kHz 16-bit 单声道 PCM WAV 兜底音频。"""
    dur = max(1.5, min(12.0, float(duration_sec)))
    total_frames = int(dur * sample_rate)
    frames = bytearray()
    for i in range(total_frames):
        t = i / sample_rate
        # 柔和低幅包络，避免刺耳纯正弦波
        env = 0.5 * (1.0 - math.cos(2.0 * math.pi * (t % 0.65) / 0.65))
        sample = int(900 * env * math.sin(2.0 * math.pi * 220.0 * t))
        frames.extend(struct.pack("<h", max(-32767, min(32767, sample))))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return buf.getvalue(), dur


def synthesize_english_wav(text: str, use_system_tts: bool = True) -> Tuple[bytes, float, str]:
    """优先调用 Windows 原生 SAPI 英文人声离线合成 .wav；不可用时退回合法 PCM .wav。"""
    spoken = " ".join((text or "").split()).strip()
    if not spoken:
        spoken = "Hello, this is my spoken English practice submission."
    spoken = spoken[:1500]

    if use_system_tts and os.name == "nt":
        tmp_txt = ""
        tmp_wav = ""
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as tf:
                tf.write(spoken)
                tmp_txt = tf.name
            with tempfile.NamedTemporaryFile("wb", suffix=".wav", delete=False) as wf:
                tmp_wav = wf.name

            ps_script = (
                "Add-Type -AssemblyName System.Speech;"
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
                "$en = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'en*' } | Select-Object -First 1;"
                "if ($en) { $s.SelectVoice($en.VoiceInfo.Name) };"
                "$s.Rate = 0;"
                f"$txt = Get-Content -Raw -Encoding UTF8 -LiteralPath '{tmp_txt.replace(chr(39), chr(39)*2)}';"
                f"$s.SetOutputToWaveFile('{tmp_wav.replace(chr(39), chr(39)*2)}');"
                "$s.Speak($txt);"
                "$s.Dispose();"
            )
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=35,
                creationflags=creation_flags,
            )
            if proc.returncode == 0 and os.path.isfile(tmp_wav) and os.path.getsize(tmp_wav) > 100:
                with open(tmp_wav, "rb") as audio_file:
                    wav_bytes = audio_file.read()
                with wave.open(io.BytesIO(wav_bytes), "rb") as w:
                    dur = w.getnframes() / float(w.getframerate() or 16000)
                return wav_bytes, round(dur, 2), "Windows SAPI 英文语音合成"
        except Exception:
            pass
        finally:
            for p in (tmp_txt, tmp_wav):
                if p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

    est_sec = max(2.0, min(8.0, len(spoken.split()) * 0.35))
    wav_bytes, dur = _build_fallback_pcm_wav(est_sec)
    return wav_bytes, round(dur, 2), "标准 PCM 音频兜底"
