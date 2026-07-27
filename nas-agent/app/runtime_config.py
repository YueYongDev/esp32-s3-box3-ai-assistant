from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import Settings


QWEN_TTS_VOICE_DOC_URL = (
    "https://help.aliyun.com/zh/model-studio/qwen-tts-voice-list"
)


@dataclass(frozen=True)
class TTSVoice:
    id: str
    name: str
    gender: str
    locale: str
    description: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


# Alibaba Cloud Model Studio's non-real-time Qwen3-TTS-Flash voice catalog.
# Keep IDs exactly as documented because they are sent as the API `voice`.
QWEN3_TTS_FLASH_VOICES: tuple[TTSVoice, ...] = (
    TTSVoice("Cherry", "芊悦", "女声", "普通话", "阳光积极、亲切自然"),
    TTSVoice("Serena", "苏瑶", "女声", "普通话", "温柔自然的年轻女声"),
    TTSVoice("Ethan", "晨煦", "男声", "普通话", "阳光温暖，略带北方口音"),
    TTSVoice("Chelsie", "千雪", "女声", "普通话", "轻柔可爱的二次元风格"),
    TTSVoice("Momo", "茉兔", "女声", "普通话", "撒娇搞怪、活泼逗趣"),
    TTSVoice("Vivian", "十三", "女声", "普通话", "可爱中带一点小暴躁"),
    TTSVoice("Moon", "月白", "男声", "普通话", "率性、清爽、帅气"),
    TTSVoice("Maia", "四月", "女声", "普通话", "知性与温柔兼具"),
    TTSVoice("Kai", "凯", "男声", "普通话", "舒缓、放松、耐听"),
    TTSVoice("Nofish", "不吃鱼", "男声", "普通话", "自然随性，带个性化咬字"),
    TTSVoice("Bella", "萌宝", "女声", "普通话", "甜美活泼的小萝莉风格"),
    TTSVoice("Jennifer", "詹妮弗", "女声", "普通话", "品牌级、电影质感"),
    TTSVoice("Ryan", "甜茶", "男声", "普通话", "节奏鲜明、富有戏感和张力"),
    TTSVoice("Katerina", "卡捷琳娜", "女声", "普通话", "成熟御姐、韵律感强"),
    TTSVoice("Aiden", "艾登", "男声", "普通话", "明朗自然的年轻男声"),
    TTSVoice("Eldric Sage", "沧明子", "男声", "普通话", "沉稳睿智、沧桑通透"),
    TTSVoice("Mia", "乖小妹", "女声", "普通话", "温顺、乖巧、柔和"),
    TTSVoice("Mochi", "沙小弥", "男声", "普通话", "聪明伶俐、童真早慧"),
    TTSVoice("Bellona", "燕铮莺", "女声", "普通话", "洪亮清晰、人物感鲜活"),
    TTSVoice("Vincent", "田叔", "男声", "普通话", "沙哑烟嗓、豪迈有故事感"),
    TTSVoice("Bunny", "萌小姬", "女声", "普通话", "萌系、轻快的小萝莉风格"),
    TTSVoice("Neil", "阿闻", "男声", "普通话", "字正腔圆的新闻主持风格"),
    TTSVoice("Elias", "墨讲师", "女声", "普通话", "严谨清晰、擅长知识讲解"),
    TTSVoice("Arthur", "徐大爷", "男声", "普通话", "质朴沧桑、从容讲故事"),
    TTSVoice("Nini", "邻家妹妹", "女声", "普通话", "软糯甜美、亲近感强"),
    TTSVoice("Seren", "小婉", "女声", "普通话", "温和舒缓、助眠感"),
    TTSVoice("Pip", "顽屁小孩", "男声", "普通话", "调皮捣蛋、童真活泼"),
    TTSVoice("Stella", "少女阿月", "女声", "普通话", "甜美迷糊、充满元气"),
    TTSVoice("Bodega", "博德加", "男声", "多语种", "热情爽朗的西班牙大叔"),
    TTSVoice("Sonrisa", "索尼莎", "女声", "多语种", "热情开朗的拉美女声"),
    TTSVoice("Alek", "阿列克", "男声", "多语种", "冷峻中带温暖的俄式风格"),
    TTSVoice("Dolce", "多尔切", "男声", "多语种", "慵懒松弛的意大利风格"),
    TTSVoice("Sohee", "素熙", "女声", "多语种", "温柔开朗、情绪丰富"),
    TTSVoice("Ono Anna", "小野杏", "女声", "多语种", "鬼灵精怪、青梅竹马感"),
    TTSVoice("Lenn", "莱恩", "男声", "多语种", "理性克制、略带叛逆"),
    TTSVoice("Emilien", "埃米尔安", "男声", "多语种", "浪漫温柔的法式男声"),
    TTSVoice("Andre", "安德雷", "男声", "多语种", "磁性自然、沉稳舒服"),
    TTSVoice("Radio Gol", "拉迪奥·戈尔", "男声", "多语种", "热血足球解说风格"),
    TTSVoice("Jada", "上海-阿珍", "女声", "上海话", "风风火火的沪上阿姐"),
    TTSVoice("Dylan", "北京-晓东", "男声", "北京话", "北京胡同少年"),
    TTSVoice("Li", "南京-老李", "男声", "南京话", "耐心平和的瑜伽老师"),
    TTSVoice("Marcus", "陕西-秦川", "男声", "陕西话", "话短声沉、质朴可靠"),
    TTSVoice("Roy", "闽南-阿杰", "男声", "闽南语", "诙谐直爽、市井活泼"),
    TTSVoice("Peter", "天津-李彼得", "男声", "天津话", "天津相声、专业捧哏"),
    TTSVoice("Sunny", "四川-晴儿", "女声", "四川话", "甜美亲切的川妹子"),
    TTSVoice("Eric", "四川-程川", "男声", "四川话", "跳脱市井的成都男声"),
    TTSVoice("Rocky", "粤语-阿强", "男声", "粤语", "幽默风趣、自然陪聊"),
    TTSVoice("Kiki", "粤语-阿清", "女声", "粤语", "甜美亲切的港风女声"),
)

QWEN3_TTS_FLASH_VOICE_BY_ID = {
    voice.id: voice for voice in QWEN3_TTS_FLASH_VOICES
}

RUNTIME_MODEL_FIELDS: tuple[str, ...] = (
    "asr_provider",
    "asr_base_url",
    "asr_api_key",
    "asr_model",
    "asr_language",
    "asr_enable_itn",
    "llm_base_url",
    "llm_api_key",
    "llm_model",
    "tts_provider",
    "tts_base_url",
    "tts_api_key",
    "tts_model",
    "tts_voice",
    "tts_language_type",
    "tts_response_format",
)
SECRET_FIELDS = frozenset({"asr_api_key", "llm_api_key", "tts_api_key"})
SUPPORTED_PROVIDERS = frozenset({"aliyun_model_studio", "openai_compatible"})


class RuntimePreferences:
    """Persist admin-editable runtime settings in the protected data volume."""

    def __init__(self, data_dir: Path):
        self.path = data_dir / "runtime-preferences.json"

    def _read(self) -> dict[str, Any]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def apply(self, settings: Settings) -> None:
        payload = self._read()
        for field in RUNTIME_MODEL_FIELDS:
            value = payload.get(field)
            if value is not None:
                setattr(settings, field, value)

    def _write(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.path)

    def save_tts_voice(self, voice: str) -> None:
        if voice not in QWEN3_TTS_FLASH_VOICE_BY_ID:
            raise ValueError("不支持的 Qwen3-TTS-Flash 音色")
        payload = self._read()
        payload["tts_voice"] = voice
        self._write(payload)

    @staticmethod
    def _validate_url(name: str, value: str) -> str:
        normalized = value.strip().rstrip("/")
        parsed = urlsplit(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(f"{name} 必须是有效的 HTTP(S) 地址")
        return normalized

    def save_model_config(
        self,
        settings: Settings,
        updates: dict[str, Any],
    ) -> dict[str, Any]:
        current = {
            field: getattr(settings, field)
            for field in RUNTIME_MODEL_FIELDS
        }
        for field, value in updates.items():
            if field not in RUNTIME_MODEL_FIELDS:
                continue
            if field in SECRET_FIELDS and (
                value is None or not str(value).strip()
            ):
                continue
            if isinstance(value, str):
                value = value.strip()
            current[field] = value

        for field in ("asr_base_url", "llm_base_url", "tts_base_url"):
            current[field] = self._validate_url(field, str(current[field]))
        for field in ("asr_provider", "tts_provider"):
            if current[field] not in SUPPORTED_PROVIDERS:
                raise ValueError(f"{field} 使用了不支持的 Provider")
        for field in ("asr_model", "llm_model", "tts_model"):
            if not current[field]:
                raise ValueError(f"{field} 不能为空")
        if (
            current["tts_provider"] == "aliyun_model_studio"
            and current["tts_model"].startswith("qwen3-tts-flash")
            and current["tts_voice"] not in QWEN3_TTS_FLASH_VOICE_BY_ID
        ):
            raise ValueError("不支持的 Qwen3-TTS-Flash 音色")

        effective_asr_key = current["asr_api_key"]
        if (
            not effective_asr_key
            and current["asr_provider"] == "aliyun_model_studio"
        ):
            effective_asr_key = settings.dashscope_api_key
        effective_tts_key = current["tts_api_key"]
        if (
            not effective_tts_key
            and current["tts_provider"] == "aliyun_model_studio"
        ):
            effective_tts_key = settings.dashscope_api_key
        missing = []
        if not effective_asr_key:
            missing.append("ASR_API_KEY")
        if not current["llm_api_key"]:
            missing.append("LLM_API_KEY")
        if not effective_tts_key:
            missing.append("TTS_API_KEY")
        if missing:
            raise ValueError("真实模式缺少密钥：" + "、".join(missing))

        payload = self._read()
        payload.update(current)
        self._write(payload)
        for field, value in current.items():
            setattr(settings, field, value)
        return self.public_model_config(settings)

    @staticmethod
    def public_model_config(settings: Settings) -> dict[str, Any]:
        return {
            "mock_mode": settings.mock_mode,
            "asr": {
                "provider": settings.asr_provider,
                "base_url": settings.asr_base_url,
                "model": settings.asr_model,
                "language": settings.asr_language,
                "enable_itn": settings.asr_enable_itn,
                "api_key_configured": bool(settings.effective_asr_api_key),
            },
            "llm": {
                "provider": "openai_compatible",
                "base_url": settings.llm_base_url,
                "model": settings.llm_model,
                "api_key_configured": bool(settings.llm_api_key),
            },
            "tts": {
                "provider": settings.tts_provider,
                "base_url": settings.tts_base_url,
                "model": settings.tts_model,
                "voice": settings.tts_voice,
                "language_type": settings.tts_language_type,
                "response_format": settings.tts_response_format,
                "api_key_configured": bool(settings.effective_tts_api_key),
            },
        }
