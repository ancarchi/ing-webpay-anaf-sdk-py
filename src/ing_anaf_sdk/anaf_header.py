"""Restricted complete ANAF header grammar, not a generic XML parser."""
import re

_ROOT = re.compile(r"""^(?:<\?xml[ \t\r\n]+version=(?:"1\.0"|'1\.0')(?:[ \t\r\n]+encoding=(?:"UTF-8"|'UTF-8'))?(?:[ \t\r\n]+standalone=(?:"(?:yes|no)"|'(?:yes|no)'))?[ \t\r\n]*\?>[ \t\r\n]*)?<((?:[A-Za-z_][\w.-]*:)?header)(?=[ \t\r\n/>])""", re.ASCII)
_ATTR = re.compile(r"""[ \t\r\n]+([A-Za-z_][\w.-]*(?::[A-Za-z_][\w.-]*)?)[ \t\r\n]*=[ \t\r\n]*(?:"([^"<&]*)"|'([^'<&]*)')""", re.ASCII)


def parse_anaf_header(xml: object) -> dict[str, str] | None:
    if not isinstance(xml, str):
        return None
    try:
        size = len(xml.encode("utf-8"))
    except UnicodeEncodeError:
        return None
    if size > 64 * 1024 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", xml):
        return None
    text = xml.removeprefix("\ufeff").strip(" \t\r\n")
    root = _ROOT.match(text)
    if not root:
        return None
    name = root[1]
    pos = root.end()
    attrs: dict[str, str] = {}
    while True:
        tail = text[pos:]
        if re.fullmatch(r"[ \t\r\n]*/>", tail) or tail.strip() == f"></{name}>" or (tail.startswith(">") and tail[1:].strip() == f"</{name}>"):
            if ":" in name and not attrs.get("xmlns:" + name.split(":")[0]):
                return None
            if any(":" in key and not key.startswith("xmlns:") for key in attrs):
                return None
            return attrs
        match = _ATTR.match(text, pos)
        if not match or len(attrs) == 64 or match[1] in attrs:
            return None
        attrs[match[1]] = match[2] if match[2] is not None else match[3]
        pos = match.end()
