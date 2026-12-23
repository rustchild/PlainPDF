"""Links and underlines attached to stretches of text, and how they follow an edit.

A mark is (start, end, kind, data) over a text's characters: kind "link" with an address,
kind "under" with (drop below the baseline, thickness, color), the first two in ems, or
kind "tint" with a color. An underline without a color takes the color of its text.
"""
import re

_TLD = r"\.(com|org|net|gov|edu|us|co|io|biz|info|app|dev|ca|uk)\b"


def is_email(t):
    return bool(re.fullmatch(r"[^\s@:/]+@[^\s@]+\.[A-Za-z]{2,}", t))


def is_url(t):
    return bool(re.fullmatch(r"(https?://\S+|www\.\S+\.\S+|([\w-]+\.)+[A-Za-z]{2,}(:\d+)?(/\S*)?)", t, re.I)) \
        and bool(re.match(r"https?://|www\.", t, re.I) or re.search(_TLD, t, re.I))


def _bare(u):
    return re.sub(r"^(https?://)?(www\.)?", "", u.strip().lower()).rstrip("/")


def _digits(t):
    return re.sub(r"\D", "", t)


def from_text(t):
    """An address for text that is one itself, else None."""
    t = t.strip()
    if is_email(t):
        return "mailto:" + t
    if is_url(t):
        return t if re.match(r"https?://", t, re.I) else "https://" + t
    return None


_FIND = re.compile(r"""[^\s@:/<>()\[\],;"']+@[\w-]+(\.[\w-]+)+|(https?://|www\.)[^\s<>"]+"""
                   r"""|(?<![\w@.-])([\w-]+\.)+[A-Za-z]{2,}(:\d+)?(/[^\s<>"]*)?""", re.I)


def find(text):
    """(start, end, address) of the first web or email address written out in text, or None."""
    for m in _FIND.finditer(text):
        t = m.group().rstrip(".,;:!?'")
        while t.endswith((")", "]")) and t.count(t[-1]) > t.count("(" if t[-1] == ")" else "["):
            t = t[:-1].rstrip(".,;:!?'")
        if from_text(t):
            return m.start(), m.start() + len(t), from_text(t)
    return None


def follow(uri, old, new):
    """The address a link should have once its text changes from old to new."""
    old, new = old.strip(), new.strip()
    if not new or old == new:
        return uri
    scheme, _, rest = uri.partition(":")
    scheme = scheme.lower()
    if scheme == "mailto":
        addr, q, query = rest.partition("?")
        if is_email(new):
            return "mailto:" + new + q + query
        if addr.lower() == old.lower():
            return uri
    elif scheme in ("tel", "sms"):
        a, b, c = _digits(rest), _digits(old), _digits(new)
        if b and a.endswith(b) and len(c) >= 7:
            code = "" if len(c) > 10 else a[:-len(b)]
            return f"{scheme}:{'+' if '+' in rest or '+' in new else ''}{code}{c}"
        return uri
    elif scheme in ("http", "https") and _bare(uri) == _bare(old) and is_url(new):
        if re.match(r"https?://", new, re.I):
            return new
        www = "www." if "://www." in uri.lower() and not old.lower().startswith("www.") \
            and not new.lower().startswith("www.") and new.count(".") == 1 else ""
        return f"{scheme}://{www}{new}"
    if from_text(new):
        return from_text(new)
    # Part of the address was shown and changed, such as an order number.
    if len(old) >= 4 and " " not in new and uri.count(old) == 1:
        return uri.replace(old, new)
    return uri


def clean(uri):
    """What someone typed in the address box, made into a working address. '' means no link."""
    uri = uri.strip()
    if not uri or re.match(r"[a-z][a-z0-9+.-]*:", uri, re.I) and not re.match(r"[\w.-]+:\d", uri):
        return uri
    if is_email(uri):
        return "mailto:" + uri
    if re.fullmatch(r"[+\d().\s-]{7,}", uri):
        return "tel:" + ("+" if uri.startswith("+") else "") + _digits(uri)
    return "https://" + uri


def usable(uri):
    """Whether an address made by clean() could work."""
    return not re.search(r"\s", uri) and bool(
        re.match(r"https?://([^/\s.]+\.[^/\s]|localhost\b)", uri, re.I) or not re.match(r"https?:", uri, re.I))


BLUE = (0, 0, .93)


def dress(p, text, a, b):
    """Make characters a..b of a text, given by its props, look like a link."""
    r, g, blue = p["color"]
    marks = p.get("marks") or ()
    if not (blue > .5 and blue > r + .2 and blue > g + .1):
        if text[:a].strip() or text[b:].strip():
            marks += ((a, b, "tint", BLUE),)
        else:
            p.update(plain=p["color"], color=BLUE)
    if not any(k == "under" and m < b and n > a for m, n, k, _ in marks):
        marks += ((a, b, "under", (.1, .06, None)),)
    p["marks"] = marks


def dressed(p):
    return any(k[2] == "under" and k[3][2] is None for k in p.get("marks") or ())


def undress(p):
    """Undo dress()."""
    p["color"] = p.pop("plain", p["color"])
    p["marks"] = tuple(k for k in p.get("marks") or ()
                       if k[2] == "link" or k[2] == "under" and k[3][2] is not None)


def remap(marks, old, new):
    """Marks moved to fit edited text, with link addresses following their words."""
    p = 0
    while p < min(len(old), len(new)) and old[p] == new[p]:
        p += 1
    q = 0
    while q < min(len(old), len(new)) - p and old[-1 - q] == new[-1 - q]:
        q += 1
    shift = len(new) - len(old)
    out = []
    for a, b, kind, data in marks or ():
        a2 = a if a <= p else a + shift if a >= len(old) - q else p
        b2 = b + shift if b >= len(old) - q else b if b <= p else len(new) - q
        if b2 > a2 and new[a2:b2].strip():
            if kind == "link":
                data = follow(data, old[a:b], new[a2:b2])
            out.append((a2, b2, kind, data))
    return tuple(out)
