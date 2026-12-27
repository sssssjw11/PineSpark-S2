"""MAP（ModelBest）直连 HTTP 客户端。

安全约束（对齐板端 `map_demos/map_http.py`）：
1. 仅允许白名单 HTTPS origin（默认 `api.modelbest.cn`），发起 socket 前拒绝非白名单 URL。
2. 禁止跟随 HTTP 3xx 重定向，防止 `Authorization` 请求头被转发至第三方域名。
3. 使用系统 CA 校验 TLS 证书，限制响应体大小上限防 CAPTIVE portal / OOM。
4. 绝不向日志打印 API Key、请求头或请求体。
5. `MiniCPM-V-4.7-35B-A3B` 等多模态对话默认强制携带
   `"chat_template_kwargs": {"enable_thinking": False}`，保障低延迟。
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import ssl
import struct
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit
from urllib.request import Request

from .config import MAP_MODELS, RuntimeConfig

DEFAULT_TIMEOUT_SEC = 30.0
DEFAULT_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_JPEG_BYTES = 4 * 1024 * 1024
MAX_REF_WAV_BYTES = 5 * 1024 * 1024
MAX_SPEECH_OUTPUT_BYTES = 32 * 1024 * 1024
MAX_SSE_LINE_BYTES = 4 * 1024 * 1024

DEFAULT_OCR_PROMPT = "请识别并输出图片中的所有文字，保持原有排版。"


class MapTransportError(OSError):
    """MAP HTTP 请求错误（kind: refused | network | tls | size | http | format）。"""

    def __init__(self, kind: str, message: str = "", status: Optional[int] = None) -> None:
        detail = f"{kind}: {message}" if message else kind
        super().__init__(detail)
        self.kind = kind
        self.status = status


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁用自动重定向，避免携带 Authorization 的请求被 3xx 导流。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


DEFAULT_CA_BUNDLE_CANDIDATES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
)


def _create_verified_ssl_context() -> ssl.SSLContext:
    """创建严格校验证书的 SSLContext，兼容嵌入式 Python 默认未指向系统 CA bundle。"""
    verify_paths = ssl.get_default_verify_paths()
    if not verify_paths.cafile:
        for candidate in DEFAULT_CA_BUNDLE_CANDIDATES:
            if Path(candidate).is_file():
                return ssl.create_default_context(cafile=candidate)
    return ssl.create_default_context()


def open_https_no_redirect(request: Request, timeout: float = DEFAULT_TIMEOUT_SEC):
    context = _create_verified_ssl_context()
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), _NoRedirectHandler)
    return opener.open(request, timeout=timeout)


def validate_map_url(url: str, allowed_hosts: Iterable[str]) -> str:
    """校验 URL 为 HTTPS 且 host 处于环境白名单中。"""
    parts = urlsplit(url)
    allowed = {h.lower() for h in allowed_hosts if h}
    if parts.scheme != "https":
        raise MapTransportError("refused", f"仅允许 HTTPS 协议，拒绝 {parts.scheme!r}")
    if parts.netloc.lower() not in allowed:
        raise MapTransportError("refused", f"拒绝访问非白名单主机: {parts.netloc!r}")
    return url


def _validate_jpeg(jpeg: bytes) -> None:
    if (
        not isinstance(jpeg, (bytes, bytearray))
        or len(jpeg) < 4
        or len(jpeg) > MAX_JPEG_BYTES
        or not jpeg.startswith(b"\xff\xd8")
        or not jpeg.endswith(b"\xff\xd9")
    ):
        raise ValueError("输入必须为合法 JPEG 字节串（FF D8 ... FF D9 且 <= 4 MiB）")


def _validate_wav(wav_bytes: bytes) -> None:
    if (
        not isinstance(wav_bytes, (bytes, bytearray))
        or len(wav_bytes) < 12
        or len(wav_bytes) > MAX_REF_WAV_BYTES
        or not wav_bytes.startswith(b"RIFF")
        or wav_bytes[8:12] != b"WAVE"
    ):
        raise ValueError("参考音频必须为合法 WAV 字节串（RIFF...WAVE 且 <= 5 MiB）")


def build_vision_payload(
    jpeg: bytes,
    prompt: str,
    *,
    model: str = MAP_MODELS["vision_pro"],
    enable_thinking: bool = False,
    max_tokens: Optional[int] = 512,
    temperature: Optional[float] = None,
    system_prompt: Optional[str] = None,
) -> Dict[str, Any]:
    """构造 MiniCPM-V 多模态对话 JSON payload（默认关思考保低延迟）。"""
    _validate_jpeg(jpeg)
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt 不能为空")

    messages: List[Dict[str, Any]] = []
    if system_prompt and system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt.strip()})

    b64_jpeg = base64.b64encode(bytes(jpeg)).decode("ascii")
    messages.append(
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt.strip()},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_jpeg}"}},
            ],
        }
    )

    payload: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": bool(enable_thinking)},
    }
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)
    if temperature is not None:
        payload["temperature"] = float(temperature)
    return payload


def build_ocr_payload(
    jpeg: bytes,
    prompt: str = DEFAULT_OCR_PROMPT,
    *,
    model: str = MAP_MODELS["ocr"],
    enable_thinking: bool = False,
    max_tokens: Optional[int] = 1024,
) -> Dict[str, Any]:
    """构造 MiniCPM-OCR payload（真机 /v1/models 实测小写 ID: minicpm-v-ocr-1.0）。"""
    return build_vision_payload(
        jpeg,
        prompt,
        model=model,
        enable_thinking=enable_thinking,
        max_tokens=max_tokens,
    )


def build_speech_payload(
    text: str,
    *,
    model: str = MAP_MODELS["speech"],
    reference_wav: Optional[bytes] = None,
) -> Dict[str, Any]:
    """构造 VoxCPM2 语音合成 payload。"""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("合成文本不能为空")
    payload: Dict[str, Any] = {
        "model": model,
        "input": text.strip(),
        "response_format": "wav",
    }
    if reference_wav is not None:
        _validate_wav(reference_wav)
        payload["ref_audio"] = "data:audio/wav;base64," + base64.b64encode(bytes(reference_wav)).decode("ascii")
    return payload


def extract_chat_text(data: Dict[str, Any]) -> str:
    """从 Chat Completions 响应字典中安全提取回复文本。"""
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise MapTransportError("format", "MAP 响应缺少 choices[0].message.content") from exc
    if isinstance(content, str):
        text = content.strip()
    elif isinstance(content, list):
        parts = [str(item.get("text", "")) for item in content if isinstance(item, dict) and item.get("type") == "text"]
        text = "".join(parts).strip()
    else:
        raise MapTransportError("format", f"未知的 content 类型: {type(content).__name__}")
    if not text:
        raise MapTransportError("format", "MAP 返回了空文本")
    return text


def _fix_streaming_wav_header(wav_path: Path) -> None:
    """回填 VoxCPM2 流式 WAV 的 `0xFFFFFFFF` 占位 chunk 长度。

    松果真机实测 `VoxCPM2` SSE 输出首帧 WAV 头中 `riff_size` 与 `data_size` 均为 `0xFFFFFFFF`，
    会导致 `wave.open()` 或严格播放器误判音频长度；此处原地回填真实长度。
    """
    file_size = wav_path.stat().st_size
    if file_size < 12 or file_size > 0xFFFFFFFF:
        return
    with wav_path.open("r+b") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise MapTransportError("format", "VoxCPM2 输出不是有效 WAV 文件")
        riff_size = struct.unpack("<I", head[4:8])[0]
        if riff_size == 0xFFFFFFFF:
            f.seek(4)
            f.write(struct.pack("<I", file_size - 8))
        # 遍历 subchunk 定位 `data` 块
        offset = 12
        while offset + 8 <= file_size:
            f.seek(offset)
            sub_hdr = f.read(8)
            if len(sub_hdr) < 8:
                break
            chunk_id, chunk_size = struct.unpack("<4sI", sub_hdr)
            if chunk_id == b"data":
                if chunk_size == 0xFFFFFFFF:
                    f.seek(offset + 4)
                    f.write(struct.pack("<I", file_size - (offset + 8)))
                break
            if chunk_size == 0xFFFFFFFF:
                break
            # RIFF chunk 按偶数字节对齐
            offset += 8 + chunk_size + (chunk_size & 1)


def _read_bounded(response: Any, max_bytes: int) -> bytes:
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = response.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise MapTransportError("size", f"响应体超过上限 {max_bytes} 字节")
        chunks.append(chunk)
    return b"".join(chunks)


class MapClient:
    """面向松果应用的统一 MAP API 客户端（支持注入 opener / signer 供测试与设备绑定）。"""

    def __init__(
        self,
        config: RuntimeConfig,
        *,
        opener: Callable[..., Any] = open_https_no_redirect,
        signer: Optional[Callable[[str, str, Dict[str, Any], str], Tuple[str, bytes, Dict[str, str]]]] = None,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ) -> None:
        self.config = config
        self._opener = opener
        self._signer = signer
        self.timeout_sec = timeout_sec
        self.max_response_bytes = max_response_bytes

    @property
    def chat_url(self) -> str:
        return self.config.map_api_origin.rstrip("/") + "/v1/chat/completions"

    @property
    def speech_url(self) -> str:
        return self.config.map_api_origin.rstrip("/") + "/v1/audio/speech"

    @property
    def models_url(self) -> str:
        return self.config.map_api_origin.rstrip("/") + "/v1/models"

    def _require_key(self) -> str:
        key = self.config.map_api_key.strip()
        if not key:
            raise ValueError("未配置 MAP API Key（请设置 MODELBEST_API_KEY 或确保 /root/pinea-one/.pinea_app.json 可读）")
        return key

    def _build_json_request(self, method: str, url: str, payload: Optional[Dict[str, Any]] = None) -> Request:
        validate_map_url(url, self.config.allowed_map_hosts)
        key = self._require_key()
        if payload is None:
            return Request(url, method=method, headers={"Authorization": f"Bearer {key}"})
        if self._signer is not None:
            signed_url, body_bytes, headers = self._signer(method, url, payload, key)
            validate_map_url(signed_url, self.config.allowed_map_hosts)
            return Request(signed_url, data=body_bytes, method=method, headers=headers)
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        }
        return Request(url, data=body_bytes, method=method, headers=headers)

    def _send_json(self, request: Request, *, timeout: Optional[float] = None, retries: int = 1) -> Dict[str, Any]:
        eff_timeout = self.timeout_sec if timeout is None else timeout
        last_err: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                with self._opener(request, timeout=eff_timeout) as resp:
                    raw = _read_bounded(resp, self.max_response_bytes)
                return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                raise MapTransportError("http", f"HTTP {exc.code}", status=exc.code) from exc
            except ssl.SSLError as exc:
                raise MapTransportError("tls", str(exc)) from exc
            except MapTransportError:
                raise
            except ValueError as exc:
                raise MapTransportError("format", f"JSON 解析失败: {exc}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, ssl.SSLError):
                    raise MapTransportError("tls", str(exc.reason)) from exc
                last_err = exc
                if attempt >= retries:
                    raise MapTransportError("network", str(exc)) from exc
                time.sleep(0.5)
        raise MapTransportError("network", str(last_err))

    def list_models(self) -> List[str]:
        req = self._build_json_request("GET", self.models_url, payload=None)
        data = self._send_json(req, retries=0)
        items = data.get("data") or []
        return [str(m.get("id")) for m in items if isinstance(m, dict) and m.get("id")]

    def chat_vision(
        self,
        jpeg: bytes,
        prompt: str,
        *,
        model: str = MAP_MODELS["vision_pro"],
        enable_thinking: bool = False,
        max_tokens: Optional[int] = 512,
        temperature: Optional[float] = None,
        system_prompt: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> str:
        payload = build_vision_payload(
            jpeg,
            prompt,
            model=model,
            enable_thinking=enable_thinking,
            max_tokens=max_tokens,
            temperature=temperature,
            system_prompt=system_prompt,
        )
        req = self._build_json_request("POST", self.chat_url, payload)
        data = self._send_json(req, timeout=timeout, retries=1)
        return extract_chat_text(data)

    def ocr_jpeg(
        self,
        jpeg: bytes,
        prompt: str = DEFAULT_OCR_PROMPT,
        *,
        model: str = MAP_MODELS["ocr"],
        enable_thinking: bool = False,
        max_tokens: Optional[int] = 1024,
        timeout: Optional[float] = None,
    ) -> str:
        payload = build_ocr_payload(
            jpeg,
            prompt,
            model=model,
            enable_thinking=enable_thinking,
            max_tokens=max_tokens,
        )
        req = self._build_json_request("POST", self.chat_url, payload)
        data = self._send_json(req, timeout=timeout, retries=1)
        return extract_chat_text(data)

    def synthesize_speech_wav(
        self,
        text: str,
        output_path: str | Path,
        *,
        reference_wav: Optional[bytes] = None,
        timeout: float = 120.0,
        retries: int = 1,
    ) -> Path:
        """调用 VoxCPM2 SSE 接口并将 WAV 原子写入目标路径（支持瞬态网络错误有限重试）。

        注意：板端 `map_demos/speech.py` 实测设备绑定 Key 对该端点可能返回 401，
        使用普通账户 API Key 可正常鉴权。
        """
        payload = build_speech_payload(text, reference_wav=reference_wav)
        req = self._build_json_request("POST", self.speech_url, payload)
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)

        max_retries = max(0, int(retries))
        temp_path: Optional[Path] = None
        last_err: Optional[Exception] = None
        try:
            for attempt in range(max_retries + 1):
                completed = False
                total = 0
                if temp_path is not None and temp_path.exists():
                    temp_path.unlink()
                    temp_path = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="wb",
                        prefix=".voxcpm-",
                        suffix=".wav",
                        dir=target.parent,
                        delete=False,
                    ) as tmp:
                        temp_path = Path(tmp.name)
                        with self._opener(req, timeout=timeout) as resp:
                            for raw_line in resp:
                                if len(raw_line) > MAX_SSE_LINE_BYTES:
                                    raise MapTransportError("size", "SSE 单行超过上限")
                                line = raw_line.decode("utf-8").strip() if isinstance(raw_line, bytes) else str(raw_line).strip()
                                if not line.startswith("data:"):
                                    continue
                                data_str = line[5:].strip()
                                if not data_str or data_str == "[DONE]":
                                    if data_str == "[DONE]":
                                        completed = True
                                        break
                                    continue
                                event = json.loads(data_str)
                                etype = event.get("type")
                                if etype == "speech.audio.done":
                                    completed = True
                                    break
                                if etype == "speech.audio.delta":
                                    encoded = event.get("audio") or event.get("delta")
                                    if not isinstance(encoded, str):
                                        raise MapTransportError("format", "speech.audio.delta 缺少 audio 字段")
                                    try:
                                        chunk = base64.b64decode(encoded, validate=True)
                                    except binascii.Error as exc:
                                        raise MapTransportError("format", "speech.audio.delta Base64 非法") from exc
                                    total += len(chunk)
                                    if total > MAX_SPEECH_OUTPUT_BYTES:
                                        raise MapTransportError("size", "合成音频超过 32 MiB 上限")
                                    tmp.write(chunk)
                                elif etype == "error":
                                    err_msg = event.get("message") or (event.get("error") or {}).get("message") if isinstance(event.get("error"), dict) else event.get("error")
                                    raise MapTransportError("http", str(err_msg or "MAP 语音合成返回错误事件"))
                except urllib.error.HTTPError as exc:
                    raise MapTransportError("http", f"HTTP {exc.code}", status=exc.code) from exc
                except ssl.SSLError as exc:
                    raise MapTransportError("tls", str(exc)) from exc
                except MapTransportError:
                    raise
                except ValueError as exc:
                    raise MapTransportError("format", f"SSE JSON 解析失败: {exc}") from exc
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, ssl.SSLError):
                        raise MapTransportError("tls", str(exc.reason)) from exc
                    last_err = exc
                    if attempt >= max_retries:
                        raise MapTransportError("network", str(exc)) from exc
                    time.sleep(0.5)
                    continue

                if not completed or total < 12:
                    raise MapTransportError("format", "VoxCPM2 SSE 流未正常完成")
                _fix_streaming_wav_header(temp_path)
                os.replace(temp_path, target)
                temp_path = None
                return target
            raise MapTransportError("network", str(last_err))
        finally:
            if temp_path is not None and temp_path.exists():
                temp_path.unlink()
