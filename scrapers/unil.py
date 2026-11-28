"""Scraper for University of Lausanne (UNIL) job board.

UNIL runs an SAP SuccessFactors career site. The job listing is rendered by a
JS widget that pulls its data from a DWR (Direct Web Remoting) endpoint at
``/xi/ajax/remoting``. The ``getInitialJobSearchData`` call returns the first
page of results (newest first) together with each posting's filter metadata,
which lets us filter client-side by "Type of position" / "Area of Activity" /
etc. without a second round-trip.

A fresh ``_s.crb`` security token (``ajaxSecKey``) is embedded in the search
page HTML and must be appended to the DWR URL and the generated job links.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional
from urllib.parse import urljoin

from scrapers.base import Ad, BaseScraper, dedup, get_httpx_client, make_ad

# Map of convenience config keys -> SuccessFactors filter field labels (the
# first element of the ``[field, value]`` JSON array stored on each posting).
FIELD_LABELS = {
    "type_of_position": "Type of position",
    "area_of_activity": "Area of Activity",
    "rate_of_participation": "Rate of Participation",
    "faculty_service": "Faculty / Service",
    "personnel_category": "Personnel Category",
}

DEFAULT_FILTERS = {
    "type_of_position": ["Research", "PhD", "Technical staff"],
    "area_of_activity": [
        "Biology and medicine",
        "IT, statistics, network",
        "Information system",
    ],
}


class UnilScraper(BaseScraper):
    """Scraper for UNIL (universitdP) SuccessFactors career site."""

    def fetch(self, url: str, config: dict) -> list[Ad]:
        client = get_httpx_client()
        try:
            page_resp = client.get(url)
            page_resp.raise_for_status()
            sec_key = _extract_sec_key(page_resp.text)
            if not sec_key:
                raise RuntimeError("could not find ajaxSecKey on UNIL search page")

            payload = _dwr_get_initial(client, page_resp, sec_key)
            ads = _build_ads(payload, sec_key, config)
            return ads
        finally:
            client.close()

    @classmethod
    def default_config(cls) -> dict:
        return {
            "max_results": 50,
            # Each entry is a list of allowed option labels. Empty list / missing
            # key = accept all values for that field.
            "filters": dict(DEFAULT_FILTERS),
        }


# --------------------------------------------------------------------------- --
# DWR-JS response parsing
# --------------------------------------------------------------------------- --

def _extract_sec_key(html: str) -> Optional[str]:
    m = re.search(r'var\s+ajaxSecKey\s*=\s*"([^"]+)"', html)
    return m.group(1) if m else None


def _dwr_get_initial(client, page_resp, sec_key: str) -> dict:
    """Call ``getInitialJobSearchData`` over DWR and return the parsed payload."""
    page = _page_param(page_resp.url)
    body = "\n".join(
        [
            "callCount=1",
            f"page={page}",
            "httpSessionId=",
            "scriptSessionId=",
            "batchId=0",
            "c0-scriptName=careerJobSearchControllerProxy",
            "c0-methodName=getInitialJobSearchData",
            "c0-id=0",
            "c0-param0=Object_Object:{}",
        ]
    )
    post_url = (
        "https://career5.successfactors.eu/xi/ajax/remoting/call/plaincall/"
        f"careerJobSearchControllerProxy.getInitialJobSearchData.dwr?_s.crb={sec_key}"
    )
    resp = client.post(
        post_url,
        content=body,
        headers={
            "Content-Type": "text/plain",
            "Accept": "*/*",
            "viewId": "/ui/rcmcareer/pages/careersite/career.jsp.xhtml",
            "Referer": str(page_resp.url),
        },
    )
    resp.raise_for_status()
    parsed = parse_dwr(resp.text)
    # parse_dwr returns the call's root object directly; for this endpoint that
    # is the payload itself ({filters, results}).
    if not isinstance(parsed, dict) or "results" not in parsed:
        raise RuntimeError("unexpected DWR response from UNIL job search")
    return parsed


def _page_param(url) -> str:
    """Replicate ``window.location.pathname + window.location.search``."""
    raw = str(url)
    # strip scheme+host, keep path+query
    m = re.match(r"https?://[^/]+(/[^?#]*)(\?[^#]*)?", raw)
    if not m:
        return "/career"
    return m.group(1) + (m.group(2) or "")


def _build_ads(payload: dict, sec_key: str, config: dict) -> list[Ad]:
    results = (payload.get("results") or {}) if isinstance(payload, dict) else {}
    detail_prefix = results.get("detailURLPrefix") or ""
    postings = results.get("postings") or []
    if not isinstance(postings, list):
        return []

    filters_cfg = config.get("filters") or {}
    # normalise: allow config to use convenience keys (type_of_position, ...)
    # or raw field labels directly.
    allowed: dict[str, set[str]] = {}
    for key, vals in filters_cfg.items():
        label = FIELD_LABELS.get(key, key)
        if vals:
            allowed[label] = {str(v).strip() for v in vals if str(v).strip()}

    max_results = int(config.get("max_results", 50) or 50)

    ads: list[Ad] = []
    for post in postings:
        if not isinstance(post, dict):
            continue
        title = post.get("title")
        if not title:
            continue
        if not _posting_matches(post, allowed):
            continue
        link = _detail_link(detail_prefix, post, sec_key)
        ads.append(make_ad(title, link))
        if len(ads) >= max_results:
            break
    return dedup(ads)


def _posting_matches(post: dict, allowed: dict[str, set[str]]) -> bool:
    """Return True if the posting satisfies every configured filter field.

    Each posting carries ``otherValues`` (possibly nested lists) of entries
    like ``{"fieldId": "mfield2", "longVal": '["Type of position","PhD"]', ...}``.
    We parse the ``[field, value]`` JSON array from ``longVal`` (falling back
    to ``shortVal``) and require at least one allowed value per field that has
    a non-empty allow-list.
    """
    if not allowed:
        return True

    found: dict[str, set[str]] = {}
    for entry in _iter_other_values(post.get("otherValues")):
        if not isinstance(entry, dict):
            continue
        pair = _parse_field_value(entry)
        if pair is None:
            continue
        field_label, value_label = pair
        found.setdefault(field_label, set()).add(value_label)

    for field_label, allowed_vals in allowed.items():
        present = found.get(field_label, set())
        if not (present & allowed_vals):
            return False
    return True


def _iter_other_values(other):
    """Yield entries from otherValues, flattening one level of nesting."""
    if not isinstance(other, list):
        return
    for item in other:
        if isinstance(item, list):
            for sub in item:
                yield sub
        else:
            yield item


def _parse_field_value(entry: dict) -> Optional[tuple[str, str]]:
    for key in ("longVal", "shortVal"):
        raw = entry.get(key)
        if not raw or not isinstance(raw, str):
            continue
        try:
            arr = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(arr, list) and len(arr) >= 2:
            return str(arr[0]), str(arr[1])
    return None


def _detail_link(detail_prefix: str, post: dict, sec_key: str) -> str:
    job_id = post.get("id")
    locale = post.get("defaultLocale") or "en_US"
    if not job_id:
        return None
    link = detail_prefix + str(job_id) + "&selected_lang=" + str(locale)
    if "_s.crb=" not in link:
        link += "&_s.crb=" + sec_key
    return urljoin("https://career5.successfactors.eu/", link)


# --------------------------------------------------------------------------- --
# DWR-JS interpreter (small, handles the subset SuccessFactors emits)
# --------------------------------------------------------------------------- --

def parse_dwr(text: str) -> Any:
    """Evaluate a DWR plaincall reply into native Python data.

    DWR replies are executable JS that builds up a graph of ``sN`` objects /
    arrays via ``var`` declarations and assignments, then hands the root to
    ``dwr.engine._remoteHandleCallback(...,{payload:sN})``. We implement just
    enough of that subset to recover the payload.
    """
    i = text.find("//#DWR-REPLY")
    body = text[i:] if i >= 0 else text

    objs: dict[str, Any] = {}
    root: Optional[str] = None

    for stmt in _split_statements(body):
        if not stmt:
            continue
        m = re.fullmatch(r"var (s\d+)=(\{\}|\[\])", stmt)
        if m:
            objs[m.group(1)] = {} if m.group(2) == "{}" else []
            continue
        m = re.search(r"_remoteHandleCallback\([^;]*\{payload:(s\d+)\}", stmt)
        if m:
            root = m.group(1)
            continue
        if stmt.startswith("throw ") or stmt.startswith("//#") or stmt.startswith("dwr.engine"):
            continue
        m = re.fullmatch(r"(s\d+)(\.[A-Za-z_$][\w.$]*|\[[^\]]+\])=(.*)", stmt, re.S)
        if not m:
            m2 = re.fullmatch(r"(s\d+)=(s\d+)", stmt)
            if m2:
                objs[m2.group(1)] = objs.get(m2.group(2))
            continue
        target, accessor, raw = m.group(1), m.group(2), m.group(3).strip()
        value = _eval_value(raw, objs)
        if accessor.startswith("."):
            field = accessor[1:]
            d = objs.setdefault(target, {})
            if isinstance(d, dict):
                d[field] = value
        else:
            idx = accessor[1:-1]
            arr = objs.setdefault(target, [])
            if isinstance(arr, list):
                iidx: Any = int(idx) if isinstance(idx, str) and idx.isdigit() else idx
                while len(arr) <= iidx:
                    arr.append(None)
                arr[iidx] = value

    return objs.get(root) if root else objs


def _split_statements(text: str) -> list[str]:
    out: list[str] = []
    cur: list[str] = []
    in_str = False
    esc = False
    q = ""
    for ch in text:
        if in_str:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == q:
                in_str = False
            continue
        if ch in ('"', "'"):
            in_str = True
            q = ch
            cur.append(ch)
        elif ch == ";":
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return out


def _eval_value(v: str, objs: dict[str, Any]) -> Any:
    v = v.strip()
    if v == "null:null" or v == "null":
        return None
    if v == "true" or v == "boolean:true":
        return True
    if v == "false" or v == "boolean:false":
        return False
    if v.startswith('"') or v.startswith("'"):
        return _decode_js_string(v)
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_eval_value(p, objs) for p in _split_top(inner)]
    m = re.fullmatch(r"number:(-?\d+(?:\.\d+)?)", v)
    if m:
        return float(m.group(1)) if "." in m.group(1) else int(m.group(1))
    # plain primitive literals without type prefix
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    if re.fullmatch(r"s\d+", v):
        return objs.get(v)
    # typed string: string:<urlencoded>
    m = re.fullmatch(r"string:(.*)", v, re.S)
    if m:
        from urllib.parse import unquote

        return _decode_js_string('"' + _js_escape(unquote(m.group(1))) + '"')
    return v


def _split_top(s: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_str = False
    esc = False
    q = ""
    for ch in s:
        if in_str:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == q:
                in_str = False
            continue
        if ch in ('"', "'"):
            in_str = True
            q = ch
            cur.append(ch)
        elif ch == "[":
            depth += 1
            cur.append(ch)
        elif ch == "]":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _decode_js_string(literal: str) -> str:
    raw = literal[1:-1]
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nx = raw[i + 1]
            if nx == "n":
                out.append("\n"); i += 2; continue
            if nx == "t":
                out.append("\t"); i += 2; continue
            if nx == "r":
                out.append("\r"); i += 2; continue
            if nx == "u":
                out.append(chr(int(raw[i + 2 : i + 6], 16))); i += 6; continue
            if nx == "x":
                out.append(chr(int(raw[i + 2 : i + 4], 16))); i += 4; continue
            if nx in ('"', "'", "/", "\\"):
                out.append(nx); i += 2; continue
            out.append(nx); i += 2; continue
        out.append(ch)
        i += 1
    return "".join(out)


def _js_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')
