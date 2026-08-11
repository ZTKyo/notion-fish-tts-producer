from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import shutil
import struct
import time
import urllib.error
import urllib.request
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable


DEFAULT_CONFIG: dict[str, Any] = {
    "voice": {"reference_id": "", "model": "s2.1-pro", "speed": 0.97},
    "audio": {"format": "wav", "sample_rate": 44100, "latency": "normal"},
    "enhancement": {"enabled": True, "mode": "custom", "profile": "sleep_book", "strength": 0.75},
    "internal_chunking": {
        "enabled": True,
        "max_chars_per_request": 1800,
        "api_chunk_length": 300,
        "keep_temp_files": False,
        "condition_on_previous_chunks": True,
    },
    "output": {"one_file_per_chapter": True},
    "retry": {"max_attempts": 4, "initial_backoff_seconds": 1.0, "timeout_seconds": 120},
}

ALLOWED_CUES = {
    "soft", "emphasis", "short pause", "pause", "long pause", "sad",
    "inhale", "exhale", "sigh", "calm", "whisper",
}

MANIFEST_FIELDS = [
    "sequence", "chapter_number", "chapter_title", "filename", "source_text",
    "enhanced_text", "character_count", "utf8_bytes", "voice_id", "model",
    "speed", "status", "retry_count", "duration_seconds", "internal_chunk_count",
    "output_path", "error",
]


@dataclass(frozen=True)
class Chapter:
    number: str
    title: str
    text: str


@dataclass(frozen=True)
class WavInfo:
    channels: int
    sample_width: int
    sample_rate: int
    frames: int
    duration_seconds: float
    peak: int


class PipelineError(RuntimeError):
    pass


class ValidationError(PipelineError):
    pass


class FishAPIError(PipelineError):
    def __init__(self, message: str, retry_count: int = 0):
        super().__init__(message)
        self.retry_count = retry_count


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    result = json.loads(json.dumps(base))
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _parse_scalar(value: str) -> Any:
    value = value.strip()
    if not value:
        return {}
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    lower = value.lower()
    if lower in {"true", "false"}:
        return lower == "true"
    if lower in {"null", "none", "~"}:
        return None
    try:
        return float(value) if "." in value else int(value)
    except ValueError:
        return value


def parse_simple_yaml(text: str) -> dict[str, Any]:
    """Parse the nested scalar subset used by config.example.yaml."""
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for line_no, raw in enumerate(text.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise ValueError(f"YAML line {line_no}: tabs are not supported")
        indent = len(raw) - len(raw.lstrip(" "))
        stripped = raw.strip()
        if ":" not in stripped:
            raise ValueError(f"YAML line {line_no}: expected key: value")
        key, value = stripped.split(":", 1)
        key = key.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        if not stack:
            raise ValueError(f"YAML line {line_no}: invalid indentation")
        parent = stack[-1][1]
        parsed = _parse_scalar(value)
        parent[key] = parsed
        if parsed == {}:
            stack.append((indent, parsed))
    return root


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    if path is None:
        return _deep_merge(DEFAULT_CONFIG, {})
    config_path = Path(path)
    text = config_path.read_text(encoding="utf-8-sig")
    if config_path.suffix.lower() == ".json":
        overlay = json.loads(text)
    else:
        try:
            import yaml  # type: ignore
        except ImportError:
            overlay = parse_simple_yaml(text)
        else:
            overlay = yaml.safe_load(text) or {}
    config = _deep_merge(DEFAULT_CONFIG, overlay)
    validate_config(config)
    return config


def validate_config(config: dict[str, Any]) -> None:
    if config["audio"]["format"] != "wav":
        raise ValueError("v1 production requires audio.format: wav")
    if int(config["audio"]["sample_rate"]) not in {8000, 16000, 24000, 32000, 44100}:
        raise ValueError("unsupported WAV sample_rate")
    speed = float(config["voice"]["speed"])
    if not 0.5 <= speed <= 2.0:
        raise ValueError("voice.speed must be between 0.5 and 2.0")
    attempts = int(config["retry"]["max_attempts"])
    if not 1 <= attempts <= 5:
        raise ValueError("retry.max_attempts must be between 1 and 5")
    api_chunk = int(config["internal_chunking"]["api_chunk_length"])
    if not 100 <= api_chunk <= 300:
        raise ValueError("internal_chunking.api_chunk_length must be 100..300")
    if not config["output"].get("one_file_per_chapter", True):
        raise ValueError("one_file_per_chapter cannot be disabled")


CHINESE_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
                  "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def chinese_number(value: str) -> int:
    value = value.strip()
    if value.isdigit():
        return int(value)
    if value == "十":
        return 10
    if "十" in value:
        left, right = value.split("十", 1)
        tens = CHINESE_DIGITS.get(left, 1) if left else 1
        ones = CHINESE_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    if len(value) == 1 and value in CHINESE_DIGITS:
        return CHINESE_DIGITS[value]
    raise ValueError(f"unsupported chapter number: {value}")


IGNORE_HEADING = re.compile(r"^(配音方向|剪辑说明|技术说明|制作说明|制作备注|备注|封面|素材|字幕|提示词|metadata)$", re.I)
NOTE_LINE = re.compile(r"^(配音方向|剪辑说明|技术说明|制作说明|制作备注|备注)\s*[：:]", re.I)
TIMESTAMP = re.compile(r"[（(]?\b\d{1,2}:\d{2}(?:\s*[-–—~至]\s*\d{1,2}:\d{2})?\b[）)]?")


def _strip_heading_time(title: str) -> str:
    title = TIMESTAMP.sub("", title)
    return re.sub(r"\s*[｜|]\s*$", "", title).strip(" \t｜|—-:：")


def classify_heading(raw_title: str) -> tuple[str, str] | None:
    title = _strip_heading_time(raw_title.strip())
    if IGNORE_HEADING.match(title):
        return None
    if re.match(r"^(开场|序言|引言)$", title):
        return "00", "开场"
    if re.match(r"^(结尾|尾声|结束语)$", title):
        return "99", "结尾"
    match = re.match(r"^第([零〇一二两三四五六七八九十\d]+)章(?:\s*[｜|:：—-]\s*(.+))?$", title)
    if match:
        number = chinese_number(match.group(1))
        chapter_title = (match.group(2) or f"第{match.group(1)}章").strip()
        return f"{number:02d}", chapter_title
    match = re.match(r"^(\d{1,2})\s*[_.、｜|:：—-]+\s*(.+)$", title)
    if match:
        number = int(match.group(1))
        return f"{number:02d}", match.group(2).strip()
    return None


def _clean_markdown_line(line: str) -> str | None:
    stripped = line.strip()
    if not stripped:
        return ""
    if re.match(r"^[-*+]\s+\[[ xX]\]\s*", stripped):
        return None
    if re.match(r"^>\s*(\[!\w+\]|[💡📌⚠️ℹ️])", stripped):
        return None
    if NOTE_LINE.match(stripped):
        return None
    stripped = TIMESTAMP.sub("", stripped).strip()
    if not stripped:
        return None
    stripped = re.sub(r"^[-*+]\s+", "", stripped)
    stripped = re.sub(r"!\[([^\]]*)\]\([^)]*\)", "", stripped)
    stripped = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", stripped)
    stripped = re.sub(r"(?<!\*)\*{1,2}([^*]+)\*{1,2}", r"\1", stripped)
    stripped = re.sub(r"_{1,2}([^_]+)_{1,2}", r"\1", stripped)
    stripped = stripped.replace("`", "")
    return stripped.strip()


def parse_chapters(markdown: str) -> list[Chapter]:
    chapters: list[Chapter] = []
    current: tuple[str, str] | None = None
    body: list[str] = []
    ignore_section = False
    in_code = False

    def flush() -> None:
        nonlocal body
        if current is None:
            body = []
            return
        text = "\n".join(body)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if text:
            chapters.append(Chapter(current[0], current[1], text))
        body = []

    for raw_line in markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw_line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        heading = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", raw_line)
        if heading:
            flush()
            heading_text = _strip_heading_time(heading.group(1))
            if IGNORE_HEADING.match(heading_text):
                current = None
                ignore_section = True
            else:
                classified = classify_heading(heading.group(1))
                current = classified
                ignore_section = classified is None
            continue
        if current is None or ignore_section:
            continue
        cleaned = _clean_markdown_line(raw_line)
        if cleaned is not None:
            body.append(cleaned)
    flush()
    if not chapters:
        raise ValueError("no chapter headings found; expected 开场/第X章/结尾 Markdown headings")
    numbers = [chapter.number for chapter in chapters]
    if len(numbers) != len(set(numbers)):
        raise ValueError("duplicate chapter numbers found")
    return chapters


def infer_project_name(markdown: str, input_path: str | Path) -> str:
    for line in markdown.splitlines():
        match = re.match(r"^\s*#\s+(.+?)\s*$", line)
        if not match:
            continue
        title = _strip_heading_time(match.group(1))
        if classify_heading(title) is None and not IGNORE_HEADING.match(title):
            return title.strip("《》 ")
    return Path(input_path).stem


def sanitize_filename(value: str) -> str:
    value = re.sub(r"[<>:\"/\\|?*]", "", value)
    value = re.sub(r"[，。！？；：、,.!?;:'‘’“”()（）\[\]【】{}]", "", value)
    value = re.sub(r"\s+", "", value).strip("._ ")
    return (value or "未命名")[:80]


def _insert_before_first(text: str, pattern: str, cue: str) -> str:
    match = re.search(pattern, text)
    if not match:
        return text
    return text[: match.start()] + cue + " " + text[match.start():]


def enhance_sleep_book(text: str, strength: float = 0.75) -> str:
    """Conservative semantic fallback; a host model may supply reviewed overrides."""
    if strength <= 0:
        return text
    paragraphs = re.split(r"\n\s*\n", text.strip())
    enhanced: list[str] = []
    long_pause_used = False
    sad_used = False
    for index, paragraph in enumerate(paragraphs):
        value = paragraph.strip()
        if not value:
            continue
        loss = bool(re.search(r"死亡|去世|离世|永别|葬礼|失去(?:了)?(?:亲人|父亲|母亲|孩子|爱人)", value))
        reflection = bool(re.search(r"回头看|多年以后|也许|后来才明白|我们不妨|真正重要|到最后|原来", value))
        question = value.rstrip().endswith(("？", "?"))
        if loss and strength >= 0.65 and not sad_used:
            value = "[sad] " + value
            sad_used = True
        elif reflection:
            value = "[soft] " + value
        elif question and index > 0:
            value = "[pause] " + value
        if strength >= 0.55:
            value = _insert_before_first(value, r"(?<!\[)(但是|不过|可是|然而|换句话说|回头看)", "[short pause]")
        if strength >= 0.7:
            value = _insert_before_first(value, r"(?<!\[)(真正重要的是|关键在于|最重要的不是|最重要的是)", "[emphasis]")
        if loss and not long_pause_used and strength >= 0.8:
            value = value.rstrip() + "\n[long pause]"
            long_pause_used = True
        enhanced.append(value)
    result = "\n\n".join(enhanced)
    validate_content(text, result)
    return result


def _canonical_content(text: str) -> str:
    cue_pattern = r"\[(?:" + "|".join(re.escape(x) for x in sorted(ALLOWED_CUES, key=len, reverse=True)) + r")\]"
    text = re.sub(cue_pattern, "", text, flags=re.I)
    text = re.sub(r"[\s，。！？；：、,.!?;:'‘’“”\"()（）\-—–…·]", "", text)
    return text


def validate_content(source: str, enhanced: str) -> None:
    unknown = [tag for tag in re.findall(r"\[([^\]\n]+)\]", enhanced) if tag.lower() not in ALLOWED_CUES]
    if unknown:
        raise ValidationError(f"unsupported cue(s): {', '.join(sorted(set(unknown)))}")
    expected = _canonical_content(source)
    actual = _canonical_content(enhanced)
    if expected != actual:
        limit = min(len(expected), len(actual))
        position = next((i for i in range(limit) if expected[i] != actual[i]), limit)
        raise ValidationError(f"substantive text changed near canonical character {position}")


QUOTE_PAIRS = {"“": "”", "「": "」", "『": "』", "《": "》"}


def _sentence_units(text: str) -> list[str]:
    units: list[str] = []
    current: list[str] = []
    stack: list[str] = []
    ascii_quote = False
    for char in text:
        current.append(char)
        if char in QUOTE_PAIRS:
            stack.append(QUOTE_PAIRS[char])
        elif stack and char == stack[-1]:
            stack.pop()
        elif char == '"':
            ascii_quote = not ascii_quote
        if not stack and not ascii_quote and char in "。！？!?；;\n":
            unit = "".join(current).strip()
            if unit:
                units.append(unit)
            current = []
    tail = "".join(current).strip()
    if tail:
        units.append(tail)
    if stack or ascii_quote:
        raise ValidationError("unclosed direct quote; refusing unsafe chunking")
    return units


def split_semantic(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    units = _sentence_units(text)
    chunks: list[str] = []
    current = ""
    for unit in units:
        candidate = unit if not current else current + "\n" + unit
        if len(candidate) <= max_chars:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        if len(unit) > max_chars:
            raise ValidationError("a sentence or direct quotation exceeds max_chars_per_request")
        current = unit
    if current:
        chunks.append(current)
    return chunks


def wav_info(data_or_path: bytes | str | Path) -> WavInfo:
    stream: Any = io.BytesIO(data_or_path) if isinstance(data_or_path, bytes) else str(data_or_path)
    try:
        with wave.open(stream, "rb") as wav:
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            rate = wav.getframerate()
            frames = wav.getnframes()
            payload = wav.readframes(frames)
    except (wave.Error, EOFError) as exc:
        raise ValidationError(f"invalid WAV: {exc}") from exc
    peak = 0
    if width == 2 and payload:
        count = len(payload) // 2
        peak = max(abs(sample) for sample in struct.unpack(f"<{count}h", payload))
    duration = frames / rate if rate else 0.0
    return WavInfo(channels, width, rate, frames, duration, peak)


def validate_wav(data_or_path: bytes | str | Path, expected_rate: int | None = None) -> WavInfo:
    info = wav_info(data_or_path)
    if info.channels != 1 or info.sample_width != 2:
        raise ValidationError("WAV must be 16-bit mono")
    if expected_rate and info.sample_rate != expected_rate:
        raise ValidationError(f"WAV sample rate {info.sample_rate} != {expected_rate}")
    if info.duration_seconds <= 0.02 or info.frames <= 0:
        raise ValidationError("WAV duration is empty or unreasonable")
    if info.peak == 0:
        raise ValidationError("WAV contains only digital silence")
    return info


def merge_wav_files(parts: Iterable[str | Path], destination: str | Path, expected_rate: int) -> WavInfo:
    part_paths = [Path(item) for item in parts]
    if not part_paths:
        raise ValidationError("no WAV chunks to merge")
    params: tuple[int, int, int] | None = None
    frames: list[bytes] = []
    for path in part_paths:
        validate_wav(path, expected_rate)
        with wave.open(str(path), "rb") as wav:
            current = (wav.getnchannels(), wav.getsampwidth(), wav.getframerate())
            if params is None:
                params = current
            elif current != params:
                raise ValidationError("WAV chunk parameters do not match")
            frames.append(wav.readframes(wav.getnframes()))
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    assert params is not None
    with wave.open(str(destination), "wb") as out:
        out.setnchannels(params[0])
        out.setsampwidth(params[1])
        out.setframerate(params[2])
        for payload in frames:
            out.writeframes(payload)
    return validate_wav(destination, expected_rate)


def make_mock_wav(text: str, sample_rate: int = 44100) -> bytes:
    duration = min(0.8, max(0.08, len(_canonical_content(text)) / 800.0))
    frame_count = max(1, int(sample_rate * duration))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        payload = bytearray()
        for index in range(frame_count):
            sample = int(1200 * math.sin(2 * math.pi * 220 * index / sample_rate))
            payload.extend(struct.pack("<h", sample))
        wav.writeframes(bytes(payload))
    return buffer.getvalue()


class MockFishAudioClient:
    def __init__(self, sample_rate: int = 44100):
        self.sample_rate = sample_rate
        self.calls: list[str] = []

    def synthesize(self, text: str) -> tuple[bytes, int]:
        self.calls.append(text)
        return make_mock_wav(text, self.sample_rate), 0


class FishAudioClient:
    endpoint = "https://api.fish.audio/v1/tts"

    def __init__(self, config: dict[str, Any], api_key: str | None = None, sleep_fn=time.sleep):
        self.config = config
        self.api_key = api_key or os.environ.get("FISH_AUDIO_API_KEY")
        self.sleep_fn = sleep_fn
        if not self.api_key:
            raise FishAPIError("FISH_AUDIO_API_KEY is not set")
        if not config["voice"].get("reference_id"):
            raise FishAPIError("voice.reference_id is required; refusing to choose a voice")

    def _payload(self, text: str) -> bytes:
        chunking = self.config["internal_chunking"]
        body = {
            "text": text,
            "reference_id": self.config["voice"]["reference_id"],
            "prosody": {"speed": float(self.config["voice"]["speed"]), "volume": 0, "normalize_loudness": True},
            "chunk_length": int(chunking["api_chunk_length"]),
            "normalize": True,
            "format": "wav",
            "sample_rate": int(self.config["audio"]["sample_rate"]),
            "latency": self.config["audio"].get("latency", "normal"),
            "condition_on_previous_chunks": bool(chunking.get("condition_on_previous_chunks", True)),
        }
        return json.dumps(body, ensure_ascii=False).encode("utf-8")

    def synthesize(self, text: str) -> tuple[bytes, int]:
        retry = self.config["retry"]
        attempts = int(retry["max_attempts"])
        backoff = float(retry["initial_backoff_seconds"])
        timeout = float(retry["timeout_seconds"])
        last_error = "unknown error"
        for attempt in range(1, attempts + 1):
            request = urllib.request.Request(
                self.endpoint,
                data=self._payload(text),
                method="POST",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                    "Accept": "audio/wav",
                    "model": str(self.config["voice"]["model"]),
                    "User-Agent": "notion-fish-tts-producer/1.0",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    data = response.read()
                validate_wav(data, int(self.config["audio"]["sample_rate"]))
                return data, attempt - 1
            except urllib.error.HTTPError as exc:
                last_error = f"Fish API HTTP {exc.code}"
                if exc.code not in {429, 500, 502, 503, 504}:
                    raise FishAPIError(last_error, attempt - 1) from exc
            except (urllib.error.URLError, TimeoutError, OSError, ValidationError) as exc:
                last_error = f"Fish API response/network error: {type(exc).__name__}: {exc}"
            if attempt < attempts:
                self.sleep_fn(backoff * (2 ** (attempt - 1)))
        raise FishAPIError(last_error, attempts - 1)


def _load_manifest(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return {row["chapter_number"]: row for row in csv.DictReader(handle)}


def _write_manifest(path: Path, rows: dict[str, dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=MANIFEST_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for number in sorted(rows, key=lambda value: int(value)):
            writer.writerow(rows[number])


def _enhanced_override(chapter: Chapter, enhanced_dir: Path | None) -> str | None:
    if enhanced_dir is None or not enhanced_dir.exists():
        return None
    matches = sorted(enhanced_dir.glob(f"{chapter.number}_*.md")) + sorted(enhanced_dir.glob(f"{chapter.number}.md"))
    if len(matches) > 1:
        raise ValidationError(f"multiple enhanced files found for chapter {chapter.number}")
    return matches[0].read_text(encoding="utf-8-sig").strip() if matches else None


def _selected_chapters(chapters: list[Chapter], chapter: str | None, test_mode: bool) -> list[Chapter]:
    if chapter is not None:
        normalized = f"{int(chapter):02d}"
        selected = [item for item in chapters if item.number == normalized]
        if not selected:
            raise ValueError(f"chapter {normalized} not found")
        return selected
    if test_mode:
        opening = [item for item in chapters if item.number == "00"]
        return opening or chapters[:1]
    return chapters


def produce_project(
    chapters: list[Chapter],
    project_name: str,
    output_root: str | Path,
    config: dict[str, Any],
    *,
    dry_run: bool = False,
    test_mode: bool = False,
    chapter: str | None = None,
    resume: bool = False,
    mock: bool = False,
    enhanced_dir: str | Path | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    validate_config(config)
    safe_project = sanitize_filename(project_name)
    output_dir = Path(output_root) / f"{safe_project}_TTS"
    output_dir.mkdir(parents=True, exist_ok=True)
    enhanced_output = output_dir / "enhanced_text"
    enhanced_output.mkdir(exist_ok=True)
    manifest_path = output_dir / "manifest.csv"
    manifest_rows = _load_manifest(manifest_path)
    selected = _selected_chapters(chapters, chapter, test_mode)
    override_dir = Path(enhanced_dir) if enhanced_dir else None
    if client is None and not dry_run:
        client = MockFishAudioClient(int(config["audio"]["sample_rate"])) if mock else FishAudioClient(config)

    successes: list[str] = []
    failures: list[dict[str, str]] = []
    skipped: list[str] = []
    generated_files: list[str] = []

    for item in selected:
        filename = f"{item.number}_{sanitize_filename(item.title)}.wav"
        output_path = output_dir / filename
        previous = manifest_rows.get(item.number, {})
        if resume and previous.get("status") == "success" and output_path.exists():
            try:
                validate_wav(output_path, int(config["audio"]["sample_rate"]))
            except ValidationError:
                pass
            else:
                skipped.append(item.number)
                generated_files.append(filename)
                continue

        row: dict[str, Any] = {
            "sequence": item.number,
            "chapter_number": item.number,
            "chapter_title": item.title,
            "filename": filename,
            "source_text": item.text,
            "enhanced_text": "",
            "character_count": len(item.text),
            "utf8_bytes": len(item.text.encode("utf-8")),
            "voice_id": config["voice"].get("reference_id", ""),
            "model": config["voice"].get("model", ""),
            "speed": config["voice"].get("speed", ""),
            "status": "pending",
            "retry_count": 0,
            "duration_seconds": 0,
            "internal_chunk_count": 0,
            "output_path": str(output_path.resolve()),
            "error": "",
        }
        try:
            override = _enhanced_override(item, override_dir)
            if override is not None:
                enhanced = override
            elif config["enhancement"].get("enabled", True):
                enhanced = enhance_sleep_book(item.text, float(config["enhancement"].get("strength", 0.75)))
            else:
                enhanced = item.text
            validate_content(item.text, enhanced)
            row["enhanced_text"] = enhanced
            enhanced_path = enhanced_output / f"{item.number}_{sanitize_filename(item.title)}.md"
            enhanced_path.write_text(enhanced + "\n", encoding="utf-8")
            if dry_run:
                row["status"] = "dry_run"
                successes.append(item.number)
                manifest_rows[item.number] = row
                _write_manifest(manifest_path, manifest_rows)
                continue

            chunk_cfg = config["internal_chunking"]
            chunks = split_semantic(enhanced, int(chunk_cfg["max_chars_per_request"])) if chunk_cfg.get("enabled", True) else [enhanced]
            row["internal_chunk_count"] = len(chunks)
            temp_dir = output_dir / ".tmp" / item.number
            temp_dir.mkdir(parents=True, exist_ok=True)
            temp_paths: list[Path] = []
            retry_count = 0
            for chunk_index, chunk_text in enumerate(chunks, 1):
                audio_bytes, retries = client.synthesize(chunk_text)
                retry_count += retries
                validate_wav(audio_bytes, int(config["audio"]["sample_rate"]))
                chunk_path = temp_dir / f"chunk-{chunk_index:03d}.wav"
                chunk_path.write_bytes(audio_bytes)
                temp_paths.append(chunk_path)
            info = merge_wav_files(temp_paths, output_path, int(config["audio"]["sample_rate"]))
            row["retry_count"] = retry_count
            row["duration_seconds"] = round(info.duration_seconds, 3)
            row["status"] = "success"
            successes.append(item.number)
            generated_files.append(filename)
            if not chunk_cfg.get("keep_temp_files", False):
                shutil.rmtree(temp_dir, ignore_errors=True)
                temp_root = output_dir / ".tmp"
                if temp_root.exists() and not any(temp_root.iterdir()):
                    temp_root.rmdir()
        except ValidationError as exc:
            row["status"] = "validation_failed"
            row["error"] = str(exc)
            failures.append({"chapter": item.number, "reason": str(exc)})
        except FishAPIError as exc:
            row["status"] = "failed"
            row["retry_count"] = exc.retry_count
            row["error"] = str(exc)
            failures.append({"chapter": item.number, "reason": str(exc)})
        except Exception as exc:  # Preserve other chapters while surfacing exact layer.
            row["status"] = "failed"
            row["error"] = f"{type(exc).__name__}: {exc}"
            failures.append({"chapter": item.number, "reason": row["error"]})
        manifest_rows[item.number] = row
        _write_manifest(manifest_path, manifest_rows)

    total_duration = sum(float(row.get("duration_seconds") or 0) for row in manifest_rows.values() if row.get("status") == "success")
    summary = {
        "project": project_name,
        "mode": "dry_run" if dry_run else ("mock" if mock else "production"),
        "chapter_count": len(chapters),
        "selected_chapter_count": len(selected),
        "successful_chapters": successes,
        "failed_chapters": failures,
        "skipped_chapters": skipped,
        "success_count": len(successes),
        "failure_count": len(failures),
        "total_duration_seconds": round(total_duration, 3),
        "voice": config["voice"].get("reference_id", ""),
        "model": config["voice"].get("model", ""),
        "speed": config["voice"].get("speed", ""),
        "enhancement": f"{config['enhancement'].get('profile', 'none')} {config['enhancement'].get('strength', 0)}",
        "outputs": generated_files,
        "output_directory": str(output_dir.resolve()),
    }
    (output_dir / "project_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary
