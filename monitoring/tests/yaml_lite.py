"""A very small YAML reader for the PACE monitoring configuration files.

The repository must stay dependency free, so the Prometheus YAML files are
checked with this parser instead of PyYAML. It supports the subset the
project uses:

* block mappings and block sequences (2 space indentation, no tabs)
* plain, single quoted and double quoted scalars
* integers, floats, booleans and null
* flow sequences ``[a, b]`` and flow mappings ``{a: b}``
* literal block scalars (``|``) and folded block scalars (``>``)
* ``#`` comments (full line and trailing)

It is deliberately strict: anything it cannot parse raises ``YamlError``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


class YamlError(ValueError):
    """Raised when the YAML subset cannot be parsed."""


def _strip_comment(line: str) -> str:
    """Remove a trailing comment, ignoring '#' inside quotes."""
    out: List[str] = []
    quote: str = ""
    for index, char in enumerate(line):
        if quote:
            out.append(char)
            if char == quote and (index == 0 or line[index - 1] != "\\"):
                quote = ""
            continue
        if char in ("'", '"'):
            quote = char
            out.append(char)
            continue
        if char == "#" and (index == 0 or line[index - 1] in " \t"):
            break
        out.append(char)
    return "".join(out).rstrip()


def _parse_scalar(text: str) -> Any:
    text = text.strip()
    if text == "":
        return None
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in _split_flow(inner)]
    if text.startswith("{") and text.endswith("}"):
        inner = text[1:-1].strip()
        result: Dict[str, Any] = {}
        if not inner:
            return result
        for part in _split_flow(inner):
            key, _, value = part.partition(":")
            result[key.strip()] = _parse_scalar(value)
        return result
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        body = text[1:-1]
        if text[0] == '"':
            body = body.replace('\\"', '"').replace("\\\\", "\\")
        return body
    lowered = text.lower()
    if lowered in ("true", "yes"):
        return True
    if lowered in ("false", "no"):
        return False
    if lowered in ("null", "~"):
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


def _split_flow(text: str) -> List[str]:
    parts: List[str] = []
    depth = 0
    quote = ""
    current: List[str] = []
    for char in text:
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            continue
        if char in ("'", '"'):
            quote = char
            current.append(char)
            continue
        if char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    if current:
        parts.append("".join(current))
    return [part.strip() for part in parts if part.strip()]


def _tokenize(text: str) -> List[Tuple[int, str]]:
    lines: List[Tuple[int, str]] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise YamlError("line %d: tab indentation is not allowed" % number)
        content = _strip_comment(raw)
        if not content.strip():
            continue
        indent = len(content) - len(content.lstrip(" "))
        lines.append((indent, content.strip(),))  # type: ignore[arg-type]
    return lines  # type: ignore[return-value]


def _block_scalar(lines: List[Tuple[int, str]], start: int, indent: int, folded: bool) -> Tuple[str, int]:
    collected: List[str] = []
    index = start
    while index < len(lines) and lines[index][0] > indent:
        collected.append(lines[index][1])
        index += 1
    if folded:
        return " ".join(collected), index
    return "\n".join(collected), index


def _parse_block(lines: List[Tuple[int, str]], index: int, indent: int) -> Tuple[Any, int]:
    if index >= len(lines):
        return None, index
    if lines[index][1].startswith("- "):
        return _parse_sequence(lines, index, indent)
    if lines[index][1] == "-":
        return _parse_sequence(lines, index, indent)
    return _parse_mapping(lines, index, indent)


def _parse_mapping(lines: List[Tuple[int, str]], index: int, indent: int) -> Tuple[Dict[str, Any], int]:
    mapping: Dict[str, Any] = {}
    while index < len(lines):
        line_indent, content = lines[index]
        if line_indent < indent:
            break
        if line_indent > indent:
            raise YamlError("unexpected indentation at line %d: %r" % (index + 1, content))
        if content.startswith("- "):
            break
        key, separator, value = content.partition(":")
        if not separator:
            raise YamlError("line %d is not a mapping entry: %r" % (index + 1, content))
        key = key.strip()
        value = value.strip()
        index += 1
        if value in ("|", ">", "|-", ">-"):
            text, index = _block_scalar(lines, index, indent, folded=value.startswith(">"))
            mapping[key] = text
            continue
        if value == "":
            if index < len(lines) and lines[index][0] > indent:
                child, index = _parse_block(lines, index, lines[index][0])
                mapping[key] = child
            else:
                mapping[key] = None
            continue
        mapping[key] = _parse_scalar(value)
    return mapping, index


def _parse_sequence(lines: List[Tuple[int, str]], index: int, indent: int) -> Tuple[List[Any], int]:
    items: List[Any] = []
    while index < len(lines):
        line_indent, content = lines[index]
        if line_indent < indent:
            break
        if line_indent > indent:
            raise YamlError("unexpected indentation at line %d: %r" % (index + 1, content))
        if not (content == "-" or content.startswith("- ")):
            break
        rest = content[2:].strip() if content.startswith("- ") else ""
        index += 1
        if rest == "":
            if index < len(lines) and lines[index][0] > indent:
                child, index = _parse_block(lines, index, lines[index][0])
                items.append(child)
            else:
                items.append(None)
            continue
        if ":" in rest and not rest.startswith(("'", '"')):
            # inline mapping start, e.g. "- job_name: prometheus"
            inline_indent = line_indent + 2
            synthetic: List[Tuple[int, str]] = [(inline_indent, rest)]
            while index < len(lines) and lines[index][0] > line_indent:
                synthetic.append(lines[index])
                index += 1
            child, _ = _parse_mapping(synthetic, 0, inline_indent)
            items.append(child)
            continue
        items.append(_parse_scalar(rest))
    return items, index


def loads(text: str) -> Any:
    """Parse a YAML document from the supported subset."""
    lines = _tokenize(text)
    if not lines:
        return None
    value, index = _parse_block(lines, 0, lines[0][0])
    if index != len(lines):
        raise YamlError("could not parse the whole document (stopped at line %d)" % (index + 1))
    return value


def load_file(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return loads(handle.read())
