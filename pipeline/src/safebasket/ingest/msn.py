import json
import re
from urllib.parse import urlsplit

HOSTS = ("www.msn.com", "www.msn.cn")
ARTICLE = re.compile(r"/([a-z]{2}-[a-z]{2})/(?:.+/)?ar-(\w+)$")


def content_url(url: str) -> str | None:
    parts = urlsplit(url)
    match = ARTICLE.match(parts.path)
    if parts.hostname not in HOSTS or not match:
        return None
    return f"https://assets.msn.com/content/view/v2/Detail/{match[1]}/{match[2]}"


def document(content: bytes) -> bytes:
    try:
        body = json.loads(content)["body"]
    except (ValueError, KeyError):
        body = ""
    return f"<html><body><article>{body}</article></body></html>".encode()
