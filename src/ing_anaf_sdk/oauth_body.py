"""Bounded OAuth body and printable ASCII token validation."""
import re


def valid_oauth_token(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[!-~]{1,32768}",value) is not None


def read_oauth_body(body: bytes) -> str:
    if len(body) > 64*1024:
        raise ValueError("OAuth response too large")
    return body.decode("utf-8")
