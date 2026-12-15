"""Web requests the integration test scripts make: pages, links, and images."""

import re
import time
import urllib.error
import urllib.request
from pathlib import Path

# A plain browser-like agent: some hosts, such as shields.io, refuse Python's default.
_HEADERS = {"User-Agent": "Mozilla/5.0 (integration test)", "Cache-Control": "no-cache"}

# An http(s) URL in Markdown or HTML, without the punctuation that ends a sentence or a
# Markdown link around it.
_URL = re.compile(r"https?://[^\s<>\"')\]]+")

# A Markdown image, ![alt](src), or an HTML <img src="...">.
_IMAGE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)[^)]*\)|<img\b[^>]*\bsrc=\"([^\"]+)\"")


def fetch(url: str, *, bust_cache: bool = False) -> tuple[int, str, bytes]:
    """Request a URL, following redirects.

    `bust_cache` adds a query string so a CDN such as GitHub Pages' serves the newest
    copy.

    Returns:
        The status code (0 if the request failed outright), the Content-Type, and the
        body.

    """
    if bust_cache:
        url = f"{url}{'&' if '?' in url else '?'}nocache={time.time_ns()}"
    request = urllib.request.Request(url, headers=_HEADERS)  # noqa: S310 - http(s) only
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            return (
                response.status,
                response.headers.get("Content-Type", ""),
                response.read(),
            )
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get("Content-Type", ""), b""
    except (urllib.error.URLError, TimeoutError):
        return 0, "", b""


def fetch_text(url: str) -> str:
    """Fetch a page's text, bypassing caches.

    Returns:
        The response body, decoded as UTF-8; "" if the request failed.

    """
    status, _, body = fetch(url, bust_cache=True)
    return body.decode("utf-8", errors="replace") if status == 200 else ""


def fetch_until(url: str, expected: str, *, timeout: int = 600) -> str:
    """Poll a page until it contains `expected`, as a Pages deployment propagates.

    Returns:
        The page's last text, whether or not it contains `expected`.

    """
    print(f"Waiting for {url} to show {expected!r}...")
    deadline = time.time() + timeout
    text = fetch_text(url)
    while expected not in text and time.time() < deadline:
        time.sleep(15)
        text = fetch_text(url)
    return text


def links(text: str) -> list[str]:
    """Return every http(s) URL in Markdown or HTML text, in order, without repeats.

    Returns:
        The URLs, each with trailing sentence punctuation removed.

    """
    found = (url.rstrip(".,;:") for url in _URL.findall(text))
    return list(dict.fromkeys(found))


def broken_links(urls: list[str], docs_root: str | None) -> list[str]:
    """Request each URL and report the ones that don't open.

    A link to this template's own published docs is checked at its `dev` version, built
    from main, instead of `latest`: a page new in the release candidate exists only
    there until the release publishes it.

    Returns:
        "<url>: <status>" for each URL that doesn't answer with a 2xx status.

    """
    problems = []
    for url in urls:
        target = url
        if docs_root and url.startswith(f"{docs_root}latest/"):
            target = f"{docs_root}dev/" + url.removeprefix(f"{docs_root}latest/")
        status, _, _ = fetch(target)
        if not 200 <= status < 300:
            problems.append(f"{target}: {status or 'no response'}")
    return problems


def broken_images(readme: Path) -> list[str]:
    """Check every image README.md embeds: a URL loads as an image, a path exists.

    Returns:
        "<src>: <problem>" for each image that wouldn't render.

    """
    problems = []
    for match in _IMAGE.finditer(readme.read_text(encoding="utf-8")):
        src = match[1] or match[2]
        if src.startswith(("http://", "https://")):
            status, content_type, _ = fetch(src)
            if status != 200 or not content_type.startswith("image/"):
                problems.append(f"{src}: {status or 'no response'} {content_type}")
        elif not (readme.parent / src.split("?")[0]).is_file():
            problems.append(f"{src}: no such file")
    return problems
