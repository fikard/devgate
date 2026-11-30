"""Minimal YAML subset reader/writer — stdlib only.

devgate must run on any python3 (>=3.7) including macOS /usr/bin/python3,
which has no PyYAML. This module covers exactly the subset devgate needs:

  - nested block maps (2-space indent)
  - inline flow maps ``{a: 1, b: true}`` and flow lists ``[a, b]``
  - block lists of scalars ``- value``
  - scalars: str / int / float / bool / null
  - comments and blank lines

Anything outside that raises YamlError with the offending line number,
so a hand-edited registry fails loudly instead of silently mis-parsing.
"""

from __future__ import annotations


class YamlError(Exception):
    pass


def _strip_comment(s: str) -> str:
    quote = None
    for i, ch in enumerate(s):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


def _items(text: str):
    out = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = _strip_comment(raw.rstrip())
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        out.append((indent, line.strip(), lineno))
    return out


def _scalar(s: str):
    if s == "" or s == "~" or s == "null" or s == "Null":
        return None
    if s[0] in "\"'" and len(s) >= 2 and s[-1] == s[0]:
        return s[1:-1]
    low = s.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    return s


def _split_flow(s: str):
    """Split a flow collection body on top-level commas."""
    parts, buf, depth, quote = [], [], 0, None
    for ch in s:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch in "{[":
            depth += 1
            buf.append(ch)
        elif ch in "}]":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if "".join(buf).strip():
        parts.append("".join(buf).strip())
    return parts


def _parse_flow(s: str):
    s = s.strip()
    if s.startswith("{") and s.endswith("}"):
        out = {}
        body = s[1:-1].strip()
        if not body:
            return out
        for part in _split_flow(body):
            if ":" not in part:
                raise YamlError("flow map item missing ':' -> %r" % part)
            k, _, v = part.partition(":")
            out[_scalar(k.strip())] = _scalar(v.strip())
        return out
    if s.startswith("[") and s.endswith("]"):
        body = s[1:-1].strip()
        if not body:
            return []
        return [_scalar(p) for p in _split_flow(body)]
    raise YamlError("not a flow collection -> %r" % s)


def _parse_block(items, i, indent):
    if items[i][1].startswith("- "):
        return _parse_list(items, i, indent)
    out = {}
    while i < len(items) and items[i][0] >= indent:
        cur_indent, content, lineno = items[i]
        if cur_indent > indent:
            raise YamlError("unexpected indent at line %d" % lineno)
        if content.startswith("- "):
            raise YamlError("list item inside map at line %d" % lineno)
        key, sep, rest = content.partition(":")
        if not sep:
            raise YamlError("missing ':' at line %d -> %r" % (lineno, content))
        key = key.strip()
        rest = rest.strip()
        i += 1
        if rest.startswith(("{", "[")):
            out[key] = _parse_flow(rest)
            continue
        if rest:
            out[key] = _scalar(rest)
            continue
        if i < len(items) and items[i][0] > indent:
            out[key], i = _parse_block(items, i, items[i][0])
        elif i < len(items) and items[i][1].startswith("- "):
            out[key], i = _parse_list(items, i, items[i][0])
        else:
            out[key] = {}
    return out, i


def _parse_list(items, i, indent):
    out = []
    while i < len(items) and items[i][0] == indent and items[i][1].startswith("- "):
        content = items[i][1][2:].strip()
        i += 1
        if content.startswith(("{", "[")):
            out.append(_parse_flow(content))
        else:
            out.append(_scalar(content))
    return out, i


def load(text: str):
    items = _items(text)
    if not items:
        return {}
    value, i = _parse_block(items, 0, items[0][0])
    if i != len(items):
        raise YamlError("trailing content at line %d" % items[i][2])
    if not isinstance(value, dict):
        raise YamlError("registry root must be a mapping")
    return value


def _needs_quote(s: str) -> bool:
    if s == "":
        return True
    if s[0] in "-?:,[]{}#&*!|>'\"%@`":
        return True
    if ": " in s or s.endswith(":") or " #" in s:
        return True
    low = s.lower()
    if low in ("true", "false", "null", "yes", "no", "on", "off", "~"):
        return True
    try:
        int(s)
        return True
    except ValueError:
        pass
    try:
        float(s)
        return True
    except ValueError:
        pass
    return False


def _fmt(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if _needs_quote(s):
        return "'" + s.replace("'", "''") + "'"
    return s


def _dump(value, indent, out):
    pad = " " * indent
    if isinstance(value, dict):
        for k, v in value.items():
            key = _fmt(k)
            if isinstance(v, dict):
                if v:
                    out.append("%s%s:" % (pad, key))
                    _dump(v, indent + 2, out)
                else:
                    out.append("%s%s: {}" % (pad, key))
            elif isinstance(v, list):
                if v:
                    out.append("%s%s:" % (pad, key))
                    for item in v:
                        out.append("%s- %s" % (pad, _fmt(item)))
                else:
                    out.append("%s%s: []" % (pad, key))
            elif v is None:
                out.append("%s%s:" % (pad, key))
            else:
                out.append("%s%s: %s" % (pad, key, _fmt(v)))
    elif isinstance(value, list):
        for item in value:
            out.append("%s- %s" % (pad, _fmt(item)))
    else:
        out.append("%s%s" % (pad, _fmt(value)))


def dump(data) -> str:
    out = []
    _dump(data, 0, out)
    return "\n".join(out) + "\n"
