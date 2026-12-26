"""Canonical records, legacy import, and deterministic queries."""
from __future__ import annotations
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, asdict
from functools import cached_property
from operator import attrgetter
from pathlib import Path
import json
import math
import os
import re
from typing import Any

class SpeechlogError(ValueError):
    def __init__(self, message: str, code: str = "invalid_input"):
        super().__init__(message)
        self.code = code

def seconds(value: str | float | None, *, field: str = "시간") -> float | None:
    if value is None:
        return None
    try:
        parts = str(value).split(":")
        if len(parts) not in (1, 3):
            raise ValueError()
        components = [float(part) for part in parts]
        if any(not math.isfinite(part) or part < 0 for part in components):
            raise ValueError()
        if len(parts) == 3 and (not components[0].is_integer() or not components[1].is_integer()):
            raise ValueError()
        result = components[0] if len(parts) == 1 else components[0]*3600+components[1]*60+components[2]
        if not math.isfinite(result) or result < 0:
            raise ValueError()
        if len(parts) == 3 and (components[1] >= 60 or components[2] >= 60):
            raise ValueError()
        return result
    except (ValueError, TypeError):
        raise SpeechlogError(
            f"{field} 값은 0 이상인 초 또는 HH:MM:SS로 입력하세요(예: 90.5 또는 00:01:30.5). "
            "시와 분은 정수이고 분과 초는 60 미만이어야 합니다"
        ) from None

def compile_regex(text: str, flags: int = 0) -> re.Pattern:
    try:
        return re.compile(text, flags)
    except re.error as error:
        where = f" (위치 {error.pos}, 0부터 시작)" if error.pos is not None else ""
        raise SpeechlogError(f"정규식 문법을 확인하세요{where}. {error.msg}", "invalid_regex") from error
    except (OverflowError, RecursionError, ValueError) as error:
        raise SpeechlogError("정규식의 반복 횟수나 괄호 중첩을 줄이세요", "invalid_regex") from error

def _valid_text(value) -> bool:
    if not isinstance(value, str):
        return False
    # JSON의 짝이 없는 서로게이트 이스케이프는 파싱 후에도 UTF-8로 출력할 수 없다.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True

def _valid_id(value) -> bool:
    return (isinstance(value, int) and not isinstance(value, bool)) or _valid_text(value)

def _time_field(record, key, array=None, index=None) -> float:
    value = record.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:
            pass
        else:
            if math.isfinite(number) and number >= 0:
                return number
    path = f"{array}[{index}].{key}" if array else key
    if key not in record:
        raise ValueError(f"필수 항목 {path}에 초 단위 시간을 입력하세요")
    raise ValueError(f"{path} 값은 0 이상의 유한한 숫자(초)여야 합니다")

@dataclass(frozen=True)
class Speaker:
    id: int | str
    label: str

@dataclass(frozen=True)
class Segment:
    id: int | str
    start: float
    end: float
    speaker: int | str | None
    text: str
    overlap: bool = False
    uncertain: bool = False

def _segment_dict(segment: Segment) -> dict:
    # 구간 필드는 모두 스칼라이므로 재귀 복사 없이 새 사전만 만든다.
    return {"id": segment.id, "start": segment.start, "end": segment.end,
            "speaker": segment.speaker, "text": segment.text,
            "overlap": segment.overlap, "uncertain": segment.uncertain}

@dataclass(frozen=True)
class QueryResult:
    segments: tuple[Segment, ...]
    matched_ids: tuple[int | str, ...]
    total: int
    offset: int
    limit: int | None
    next_offset: int | None

    def to_dict(self) -> dict:
        matched = set(self.matched_ids)
        rows = []
        for segment in self.segments:
            row = _segment_dict(segment)
            row["matched"] = segment.id in matched
            row["context"] = not row["matched"]
            rows.append(row)
        return {"segments": rows, "matched_ids": list(self.matched_ids), "total": self.total,
                "offset": self.offset, "limit": self.limit, "next_offset": self.next_offset,
                "truncated": self.next_offset is not None}

    def to_json(self, **kwargs) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, **kwargs)

@dataclass(frozen=True)
class Transcript:
    source_id: str
    duration: float
    speakers: tuple[Speaker, ...]
    segments: tuple[Segment, ...]
    metadata: dict[str, Any]
    schema_version: int = 1
    declared_speaker_ids: tuple[int | str, ...] | None = None

    @classmethod
    def load(cls, path: str | Path) -> Transcript:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except UnicodeError as error:
            raise SpeechlogError("입력 파일을 UTF-8로 저장하세요", "read_error") from error
        except json.JSONDecodeError as error:
            raise SpeechlogError(
                f"JSON {error.lineno}행 {error.colno}열을 확인하세요. JSON 객체 하나가 필요합니다. {error.msg}",
                "read_error",
            ) from error
        except (ValueError, RecursionError) as error:
            raise SpeechlogError("JSON 숫자의 자릿수와 배열·객체의 중첩 깊이를 확인하세요", "read_error") from error
        except OSError as error:
            raise SpeechlogError(f"입력 파일을 읽을 수 없습니다. {error}", "read_error") from error
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: dict) -> Transcript:
        try:
            if not isinstance(data, dict):
                raise ValueError("JSON 객체가 필요합니다")
            if type(data.get("schema_version", 1)) is not int or data.get("schema_version", 1) != 1:
                raise ValueError("지원하지 않는 schema_version")
            array = next((key for key in ("segments", "turns", "words") if key in data), None)
            if array is None:
                raise ValueError("segments/turns/words 배열이 필요합니다")
            rows = data[array]
            if not isinstance(rows, list):
                raise ValueError(f"{array} 값은 배열이어야 합니다")
            duration = _time_field(data, "duration") if "duration" in data else None
            segments = []
            ids = set()
            for i, row in enumerate(rows):
                if not isinstance(row, dict):
                    raise ValueError(f"{array}[{i}] 항목은 JSON 객체여야 합니다")
                ident = row.get("id", i + 1)
                if not _valid_id(ident):
                    raise ValueError(f"{array}[{i}].id 값은 UTF-8 문자열 또는 정수여야 합니다")
                if ident in ids:
                    raise ValueError(f"{array}[{i}].id 값이 중복됩니다. 파일 안에서 고유한 ID를 지정하세요")
                ids.add(ident)
                start = _time_field(row, "start", array, i)
                end = _time_field(row, "end", array, i)
                if end < start:
                    raise ValueError(f"{array}[{i}].end 값은 start 이상이어야 합니다")
                if duration is not None and end > duration:
                    raise ValueError(f"{array}[{i}].end 값은 duration 이하여야 합니다")
                speaker = row.get("speaker")
                if speaker is not None and not _valid_id(speaker):
                    raise ValueError(f"{array}[{i}].speaker 값은 UTF-8 문자열, 정수 또는 null이어야 합니다")
                text = row.get("text", row.get("word", ""))
                if not _valid_text(text):
                    key = "text" if "text" in row else "word"
                    raise ValueError(f"{array}[{i}].{key} 값은 UTF-8 문자열이어야 합니다")
                overlap = row.get("overlap", row.get("has_overlap", bool(row.get("overlap_speakers"))))
                uncertain = row.get("uncertain", speaker is None)
                if not isinstance(overlap, bool):
                    key = "overlap" if "overlap" in row else "has_overlap"
                    raise ValueError(f"{array}[{i}].{key} 값은 boolean(true 또는 false)이어야 합니다")
                if not isinstance(uncertain, bool):
                    raise ValueError(f"{array}[{i}].uncertain 값은 boolean(true 또는 false)이어야 합니다")
                segments.append(Segment(ident, start, end, speaker, text, overlap, uncertain))
            if duration is None:
                duration = max((s.end for s in segments), default=0.0)
            supplied = data.get("speakers", [])
            if not isinstance(supplied, list):
                raise ValueError("speakers는 배열이어야 합니다")
            speakers = []
            known = set()
            for i, supplied_speaker in enumerate(supplied):
                if not isinstance(supplied_speaker, dict):
                    raise ValueError(f"speakers[{i}] 항목은 JSON 객체여야 합니다")
                if "id" not in supplied_speaker:
                    raise ValueError(f"필수 항목 speakers[{i}].id에 화자 ID를 입력하세요")
                ident = supplied_speaker["id"]
                if not _valid_id(ident):
                    raise ValueError(f"speakers[{i}].id 값은 UTF-8 문자열 또는 정수여야 합니다")
                if ident in known:
                    raise ValueError(f"speakers[{i}].id 값이 중복됩니다. 화자마다 고유한 ID를 지정하세요")
                known.add(ident)
                label = supplied_speaker.get("label", f"화자 {ident}")
                if not _valid_text(label):
                    raise ValueError(f"speakers[{i}].label 값은 UTF-8 문자열이어야 합니다")
                speakers.append(Speaker(ident, label))
            for s in segments:
                if s.speaker is not None and s.speaker not in known:
                    speakers.append(Speaker(s.speaker, f"화자 {s.speaker}")); known.add(s.speaker)
            source_id = data.get("source_id", "legacy")
            if not _valid_text(source_id):
                raise ValueError("source_id는 UTF-8 문자열이어야 합니다")
            metadata = data.get("metadata", {})
            if not isinstance(metadata, dict) or any(not isinstance(key, str) for key in metadata):
                raise ValueError("metadata는 문자열 키를 가진 JSON 객체여야 합니다")
            try:
                json.dumps(metadata, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (TypeError, ValueError, RecursionError) as error:
                raise ValueError("metadata에는 UTF-8 JSON으로 저장할 수 있는 값만 사용하세요") from error
            declared = data.get("declared_speaker_ids", [s["id"] for s in supplied])
            if not isinstance(declared, list):
                raise ValueError("declared_speaker_ids는 알려진 화자 ID 배열이어야 합니다")
            seen = set()
            for i, ident in enumerate(declared):
                if not _valid_id(ident) or ident not in known:
                    raise ValueError(f"declared_speaker_ids[{i}] 값은 알려진 화자 ID여야 합니다")
                if ident in seen:
                    raise ValueError(f"declared_speaker_ids[{i}] 값이 중복됩니다. 화자마다 한 번만 지정하세요")
                seen.add(ident)
            return cls(source_id, duration, tuple(speakers), tuple(segments), metadata, declared_speaker_ids=tuple(declared))
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise SpeechlogError(str(error)) from error

    def to_dict(self) -> dict:
        declared = self.declared_speaker_ids
        return {"schema_version": self.schema_version, "source_id": self.source_id,
                "duration": self.duration, "speakers": [asdict(s) for s in self.speakers],
                "segments": [_segment_dict(s) for s in self.segments], "metadata": self.metadata,
                "declared_speaker_ids": list(declared if declared is not None else (s.id for s in self.speakers))}

    def to_json(self, **kwargs) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, **kwargs)

    def save(self, path: str | Path):
        # 생성 후 metadata가 바뀌어도 인코딩 오류로 기존 파일이 비워지지 않게 한다.
        text = self.to_json(indent=2) + "\n"
        try:
            content = text.replace("\n", os.linesep).encode("utf-8")
        except UnicodeEncodeError as error:
            raise SpeechlogError("전사와 metadata에 UTF-8로 저장할 수 없는 문자가 있습니다") from error
        Path(path).write_bytes(content)

    @cached_property
    def _ordered_times(self) -> bool:
        # 구간 안에 다른 구간이 들어가면 시작 순서만으로 종료 위치를 찾을 수 없다.
        start = end = -math.inf
        for s in self.segments:
            if s.start < start or s.end < end:
                return False
            start, end = s.start, s.end
        return True

    def _time_range(self, start, end, mode) -> range | None:
        if start is None and end is None:
            return range(len(self.segments))
        if not self._ordered_times:
            return None
        left, right = 0, len(self.segments)
        if mode == "overlap":
            if start is not None:
                left = bisect_right(self.segments, start, key=attrgetter("end"))
            if end is not None:
                right = bisect_left(self.segments, end, key=attrgetter("start"))
        else:
            if start is not None:
                left = bisect_left(self.segments, start, key=attrgetter("start"))
            if end is not None:
                right = bisect_right(self.segments, end, key=attrgetter("end"))
        return range(left, right)

    def _include_context(self, page, turns):
        if not turns:
            if isinstance(page, range):
                return self.segments[page.start:page.stop]
            return tuple(self.segments[i] for i in page)
        rows = []
        stop = 0
        for i in page:
            # 페이지는 파일 순서이므로 앞 문맥에서 이미 포함한 구간을 건너뛴다.
            left = max(stop, i - turns)
            stop = min(len(self.segments), i + turns + 1)
            rows.extend(self.segments[left:stop])
        return tuple(rows)

    def query(self, *, speaker=None, start=None, end=None, text=None, search=None, regex=False, mode="overlap", context_turns=0, limit=None, offset=0) -> QueryResult:
        if speaker is not None and (isinstance(speaker, bool) or not isinstance(speaker, (str, int))):
            raise SpeechlogError("speaker는 문자열 또는 정수여야 합니다")
        if not isinstance(regex, bool):
            raise SpeechlogError("regex는 boolean이어야 합니다")
        if any(value is not None and not isinstance(value, str) for value in (text, search)):
            raise SpeechlogError("text/search는 문자열이어야 합니다")
        start, end = seconds(start, field="--start"), seconds(end, field="--end")
        if mode not in ("overlap", "contained"):
            raise SpeechlogError("--mode 값은 overlap 또는 contained여야 합니다")
        if start is not None and end is not None and start > end:
            raise SpeechlogError("--start 값은 --end 이하여야 합니다")
        for option, value in (("--offset", offset), ("--context-turns", context_turns)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise SpeechlogError(f"{option} 값은 0 이상의 정수여야 합니다")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
            raise SpeechlogError("--limit 값은 1 이상의 정수여야 합니다")
        needle = text if text is not None else search
        pattern = compile_regex(needle) if regex and needle is not None else None
        window = self._time_range(start, end, mode)
        page_end = None if limit is None else offset + limit
        if window is not None and speaker is None and needle is None:
            total = len(window)
            page = window[offset:page_end]
        else:
            speaker_key = str(speaker) if speaker is not None else None
            folded = needle.casefold() if needle is not None and pattern is None else None
            page = []
            total = 0
            candidates = window if window is not None else range(len(self.segments))
            for i in candidates:
                s = self.segments[i]
                if speaker_key is not None and str(s.speaker) != speaker_key:
                    continue
                if window is None:
                    if mode == "overlap":
                        if (start is not None and s.end <= start) or (end is not None and s.start >= end):
                            continue
                    elif (start is not None and s.start < start) or (end is not None and s.end > end):
                        continue
                if pattern is not None and not pattern.search(s.text):
                    continue
                if folded is not None and folded not in s.text.casefold():
                    continue
                if total >= offset and (page_end is None or total < page_end):
                    page.append(i)
                total += 1
        rows = self._include_context(page, context_turns)
        matched = tuple(self.segments[i].id for i in page) if context_turns else tuple(s.id for s in rows)
        next_offset = offset + len(page) if offset + len(page) < total else None
        return QueryResult(rows, matched, total, offset, limit, next_offset)

    def stats(self, **filters):
        from .stats import stats
        return stats(self, **filters)

    def words(self, *, text=None, top=None, case_sensitive=False, count_mode="token", **filters):
        from .stats import words
        return words(self, text=text, top=top, case_sensitive=case_sensitive, count_mode=count_mode, **filters)

    def word_counts(self, **options):
        return self.words(**options)
