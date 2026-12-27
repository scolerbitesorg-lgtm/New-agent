"""Stateful dirty JSON parser and root object extractor.

Adapted from Agent Zero (`agent0ai/agent-zero`, MIT License, Copyright (c) 2025 Agent Zero, s.r.o):
- `helpers/dirty_json.py` (DirtyJson)
- `helpers/extract_tools.py` (root brace matching)
"""

from __future__ import annotations

import json
import re
from typing import Any

_LOW_SURROGATE_ESCAPE = re.compile(r"\\u([dD][c-fC-F][0-9a-fA-F]{2})")


def try_parse(json_string: str) -> Any:
    """Parse strict JSON, falling back to DirtyJson if malformed."""
    try:
        return json.loads(json_string)
    except json.JSONDecodeError:
        return DirtyJson.parse_string(json_string)


class DirtyJson:
    """Fault-tolerant streaming JSON parser for imperfect LLM outputs."""

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self.json_string = ""
        self.index = 0
        self.current_char: str | None = None
        self.result: Any = None
        self.stack: list[Any] = []
        self.completed = False
        self._parsing_started = False

    def _pop_stack(self, root_closed: bool = False) -> None:
        self.stack.pop()
        if root_closed and self._parsing_started and not self.stack:
            self.completed = True

    @staticmethod
    def parse_string(json_string: str) -> Any:
        return DirtyJson().parse(json_string)

    def parse(self, json_string: str) -> Any:
        self._reset()
        self.json_string = json_string
        if not json_string:
            return None
        self.index = self.get_start_pos(self.json_string)
        if self.index >= len(self.json_string):
            return None
        self.current_char = self.json_string[self.index]
        self._parse()
        return self.result

    def _advance(self, count: int = 1) -> None:
        self.index += count
        self.current_char = self.json_string[self.index] if self.index < len(self.json_string) else None

    def _skip_whitespace(self) -> None:
        while self.current_char is not None:
            if self.current_char.isspace():
                self._advance()
            elif self.current_char == "/" and self._peek(1) == "/":
                while self.current_char is not None and self.current_char != "\n":
                    self._advance()
                if self.current_char == "\n":
                    self._advance()
            elif self.current_char == "/" and self._peek(1) == "*":
                self._advance(2)
                while self.current_char is not None:
                    if self.current_char == "*" and self._peek(1) == "/":
                        self._advance(2)
                        break
                    self._advance()
            else:
                break

    def _parse(self) -> None:
        if self.completed and not self.stack:
            return
        if self.result is None:
            self.result = self._parse_value()
        else:
            while self.current_char is not None:
                if self.completed and not self.stack:
                    return
                if isinstance(self.result, dict):
                    self._parse_object_content()
                elif isinstance(self.result, list):
                    self._parse_array_content()
                else:
                    break

    def _parse_value(self) -> Any:
        self._skip_whitespace()
        if self.current_char == "{":
            if not self.stack and self._peek(1) == "{":
                self._advance(2)
            return self._parse_object()
        if self.current_char == "[":
            return self._parse_array()
        if self.current_char in ['"', "'", "`"]:
            if self._peek(2) == self.current_char * 2:
                return self._parse_multiline_string()
            return self._parse_string()
        if self.current_char and (self.current_char.isdigit() or self.current_char in ["-", "+"]):
            return self._parse_number()
        if self._match("true"):
            return True
        if self._match("false"):
            return False
        if self._match("null") or self._match("undefined"):
            return None
        if self.current_char:
            return self._parse_unquoted_string()
        return None

    def _match(self, text: str) -> bool:
        if not self.current_char or self.current_char.lower() != text[0].lower():
            return False
        if self._peek(len(text) - 1).lower() == text[1:].lower():
            self._advance(len(text))
            return True
        return False

    def _parse_object(self) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        self._advance()
        self.stack.append(obj)
        self._parsing_started = True
        self._parse_object_content()
        return obj

    def _parse_object_content(self) -> None:
        while self.current_char is not None:
            self._skip_whitespace()
            if self.current_char == "}":
                if len(self.stack) == 1 and self._peek(1) == "}":
                    self._advance(2)
                else:
                    self._advance()
                self._pop_stack(root_closed=True)
                return
            if self.current_char is None:
                self._pop_stack()
                return

            key = self._parse_key()
            self._skip_whitespace()
            if self.current_char == ":":
                self._advance()
                value = self._parse_value()
            elif self.current_char is None:
                value = None
            else:
                value = self._parse_value()

            self.stack[-1][key] = value
            self._skip_whitespace()
            if self.current_char == ",":
                self._advance()
                continue
            if self.current_char != "}":
                if self.current_char is None:
                    self._pop_stack()
                    return
                continue

    def _parse_key(self) -> str:
        self._skip_whitespace()
        if self.current_char in ['"', "'"]:
            return self._parse_string(is_key=True)
        result = ""
        while (
            self.current_char is not None
            and not self.current_char.isspace()
            and self.current_char not in [":", ",", "}", "]"]
        ):
            result += self.current_char
            self._advance()
        return result

    def _parse_array(self) -> list[Any]:
        arr: list[Any] = []
        self._advance()
        self.stack.append(arr)
        self._parsing_started = True
        self._parse_array_content()
        return arr

    def _parse_array_content(self) -> None:
        while self.current_char is not None:
            self._skip_whitespace()
            if self.current_char == "]":
                self._advance()
                self._pop_stack(root_closed=True)
                return
            value = self._parse_value()
            self.stack[-1].append(value)
            self._skip_whitespace()
            if self.current_char == ",":
                self._advance()
                self._skip_whitespace()
                if self.current_char is None or self.current_char == "]":
                    if self.current_char == "]":
                        self._advance()
                    self._pop_stack(root_closed=True)
                    return
            elif self.current_char != "]":
                self._pop_stack()
                return

    def _parse_string(self, is_key: bool = False) -> str:
        result = ""
        quote_char = self.current_char
        self._advance()
        while self.current_char is not None:
            if self.current_char == quote_char:
                if self._is_closing_quote(is_key):
                    break
                result += self.current_char
                self._advance()
                continue
            if self.current_char == "\\":
                self._advance()
                if self.current_char in ['"', "'", "\\", "/", "b", "f", "n", "r", "t"]:
                    result += {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}.get(
                        self.current_char, self.current_char
                    )
                elif self.current_char == "u":
                    self._advance()
                    unicode_char = ""
                    for _ in range(4):
                        if self.current_char is None or not self.current_char.isalnum():
                            return result + "\\u" + unicode_char
                        unicode_char += self.current_char
                        self._advance()
                    try:
                        result += self._decode_unicode_escape(int(unicode_char, 16))
                    except ValueError:
                        result += "\\u" + unicode_char
                    continue
            else:
                result += self.current_char
            self._advance()
        if self.current_char == quote_char:
            self._advance()
        return result

    def _decode_unicode_escape(self, code_unit: int) -> str:
        if 0xD800 <= code_unit <= 0xDBFF:
            low_escape = _LOW_SURROGATE_ESCAPE.match(self.json_string, self.index)
            if low_escape:
                self._advance(len(low_escape.group()))
                low_unit = int(low_escape.group(1), 16)
                return chr(0x10000 + ((code_unit - 0xD800) << 10) + (low_unit - 0xDC00))
        if 0xD800 <= code_unit <= 0xDFFF:
            return "\ufffd"
        return chr(code_unit)

    def _is_closing_quote(self, is_key: bool) -> bool:
        next_index = self._skip_padding_from(self.index + 1)
        if next_index >= len(self.json_string):
            return True
        next_char = self.json_string[next_index]
        if is_key:
            return next_char in [":", ",", "}", "]"]
        if next_char in [",", "}", "]"]:
            return True
        return self._looks_like_missing_comma_before_key(next_index)

    def _looks_like_missing_comma_before_key(self, index: int) -> bool:
        if not self.stack or not isinstance(self.stack[-1], dict):
            return False
        if index >= len(self.json_string) or self.json_string[index] not in ['"', "'"]:
            return False
        quote_char = self.json_string[index]
        index += 1
        while index < len(self.json_string):
            char = self.json_string[index]
            if char == "\\":
                index += 2
                continue
            if char == quote_char:
                next_index = self._skip_padding_from(index + 1)
                return next_index < len(self.json_string) and self.json_string[next_index] == ":"
            if char in ["\n", "\r", "{", "}", "[", "]", ","]:
                return False
            index += 1
        return False

    def _skip_padding_from(self, index: int) -> int:
        while index < len(self.json_string):
            char = self.json_string[index]
            if char.isspace():
                index += 1
            elif char == "/" and index + 1 < len(self.json_string):
                next_char = self.json_string[index + 1]
                if next_char == "/":
                    index += 2
                    while index < len(self.json_string) and self.json_string[index] != "\n":
                        index += 1
                elif next_char == "*":
                    end = self.json_string.find("*/", index + 2)
                    if end == -1:
                        return len(self.json_string)
                    index = end + 2
                else:
                    break
            else:
                break
        return index

    def _parse_multiline_string(self) -> str:
        result = ""
        quote_char = self.current_char
        self._advance(3)
        while self.current_char is not None:
            if self.current_char == quote_char and self._peek(2) == quote_char * 2:
                self._advance(3)
                break
            result += self.current_char
            self._advance()
        return result.strip()

    def _parse_number(self) -> int | float:
        number_str = ""
        while self.current_char is not None and (
            self.current_char.isdigit() or self.current_char in ["-", "+", ".", "e", "E"]
        ):
            number_str += self.current_char
            self._advance()
        try:
            return int(number_str)
        except ValueError:
            return float(number_str)

    def _parse_unquoted_string(self) -> str:
        result = ""
        while self.current_char is not None and self.current_char not in [":", ",", "}", "]"]:
            result += self.current_char
            self._advance()
        self._advance()
        return result.strip()

    def _peek(self, n: int) -> str:
        peek_index = self.index + 1
        result = ""
        for _ in range(n):
            if peek_index < len(self.json_string):
                result += self.json_string[peek_index]
                peek_index += 1
            else:
                break
        return result

    def get_start_pos(self, input_str: str) -> int:
        chars = ["{", "[", '"']
        indices = [input_str.find(char) for char in chars if input_str.find(char) != -1]
        return min(indices) if indices else 0


def parse_agent_json(raw_text: str) -> dict[str, Any]:
    """Extract and parse a JSON object from fenced or noisy LLM text."""
    stripped = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", stripped, flags=re.S | re.I)
    candidate = fence.group(1).strip() if fence else stripped
    parsed = try_parse(candidate)
    if not isinstance(parsed, dict):
        # Try scanning from first '{'
        idx = stripped.find("{")
        if idx != -1:
            parsed = try_parse(stripped[idx:])
    if not isinstance(parsed, dict):
        raise ValueError(f"Could not parse JSON object from model output: {stripped[:200]}")
    return parsed
