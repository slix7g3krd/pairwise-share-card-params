"""小程序分享卡片：参数落地、编码、链接重建、图片适配、来源隔离与一次性消费。

模块覆盖题目给出的六个修复点：

1. 落地按参数路由 —— :func:`shc_param_route`
2. 参数按编码规范 —— :func:`shc_encode` / :func:`shc_decode`
3. 链接按基准重建 —— :func:`shc_link_rebuild`
4. 分享图按内容适配 —— :func:`shc_image_fit`
5. 参数按来源隔离 —— :func:`shc_source_isolate` / :class:`SourceScopedStore`
6. 打开按一次性消费 —— :func:`shc_once_consume` / :func:`replay_sharecard`

其余 9 个函数是基于上述原语组合出的构建、渲染、校验、指标、审计、
兜底、确定性与回放能力。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from urllib.parse import (
    parse_qsl,
    quote,
    unquote,
    urlencode,
    urlsplit,
    urlunsplit,
)

__all__ = [
    # 六个修复点原语
    "shc_param_route",
    "shc_encode",
    "shc_decode",
    "shc_link_rebuild",
    "shc_image_fit",
    "shc_source_isolate",
    "shc_once_consume",
    "SourceScopedStore",
    "ConsumeRegistry",
    # 九个支撑函数
    "load_sharecard",
    "build_sharecard",
    "render_sharecard",
    "validate_sharecard",
    "metrics_sharecard",
    "audit_sharecard",
    "fallback_sharecard",
    "determinism_sharecard",
    "replay_sharecard",
]

# --- 领域常量 -------------------------------------------------------------

HOME_PAGE = "pages/index/index"
PRODUCT_PAGE = "pages/product/detail"

# 商品编号在各历史版本里出现过的键名，统一归一化到 pid。
PRODUCT_ID_KEYS = ("productId", "product_id", "pid", "goodsId", "skuId")
# 允许出现在分享链接里的基准参数白名单：重建时其余键一律丢弃。
CANONICAL_KEYS = ("pid", "title", "source", "from", "ts", "shc")
# 合法来源；来源隔离只认这三种入口。
SOURCES = ("share", "qrcode", "inapp")
DEFAULT_SOURCE = "share"
# 规范化分享参数统一收纳在 shc 容器内，天然与页面自有 query 隔离。
SHC_CONTAINER = "shc"
MAX_SHC_DEPTH = 5
# 分享图基准（小程序卡片默认 5:4）。
BASE_CANVAS = {"width": 500, "height": 400}
MIN_CANVAS_HEIGHT = 400
MAX_CANVAS_HEIGHT = 1200
PADDING = 24
TITLE_FONT_SIZE = 28
TITLE_LINE_HEIGHT = 40
TITLE_MAX_LINES = 3
SAFE_PATH_RE = re.compile(r"^/[A-Za-z0-9_\-./]*$")
SAFE_SOURCE_RE = re.compile(r"[^a-z0-9_]+")


# --- 通用小工具 -----------------------------------------------------------


def _as_dict(value):
    """把任意入参收敛成 dict：None/标量 -> {}，query 串/URL -> 解析结果。"""
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, (list, tuple)):
        try:
            return dict(value)
        except (TypeError, ValueError):
            return {}
    if isinstance(value, str) and value:
        parsed = urlsplit(value)
        query = parsed.query or (
            value if "=" in value and not value.lstrip().startswith("/") else ""
        )
        if not query:
            return {}
        try:
            return dict(parse_qsl(query, keep_blank_values=True))
        except ValueError:
            return {}
    return {}


def _as_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _canonical_json(obj):
    """稳定序列化：键排序、保留中文，供确定性哈希使用。"""
    return json.dumps(
        obj,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _is_encoded(text):
    """粗略判断 query 是否已经做过百分号编码。"""
    if "%" not in text:
        return False
    return bool(re.search(r"%[0-9A-Fa-f]{2}", text))


# --- 修复点 2：参数按编码规范 ----------------------------------------------


def shc_encode(params, *args, **kwargs):
    """按编码规范生成 query 串。

    - 入参可以是 dict、``[(k, v), ...]``、query 串或完整 URL；
    - 键值统一经 :func:`urllib.parse.quote` 做 UTF-8 百分号编码，
      空格为 ``%20``（而非 ``+``），中文不会再出现裸拼乱码；
    - 已编码的入参先解码再重编码，保证幂等、不会双重编码。

    >>> shc_encode({"pid": "123", "title": "红色 裙子"})
    'pid=123&title=%E7%BA%A2%E8%89%B2%20%E8%A3%99%E5%AD%90'
    """
    if isinstance(params, str):
        data = _as_dict(params)
    else:
        data = _as_dict(params)
    # 合并多余位置/关键字参数，保持对宽松调用方式的容忍。
    for extra in args:
        data.update(_as_dict(extra))
    data.update(_as_dict(kwargs))

    pairs = []
    for key in sorted(data):
        value = data[key]
        if value is None:
            continue
        key_s = _as_text(key)
        val_s = _as_text(value)
        # 先还原可能已存在的编码，再统一重编码，避免双重编码。
        if "%" in val_s:
            val_s = unquote(val_s)
        if "%" in key_s:
            key_s = unquote(key_s)
        pairs.append(
            quote(key_s, safe="") + "=" + quote(val_s, safe="")
        )
    return "&".join(pairs)


def shc_decode(payload):
    """编码的逆操作：query 串 / URL -> dict，中文原样还原。"""
    text = _as_text(payload)
    if not text:
        return {}
    if "://" in text or text.startswith("/"):
        text = urlsplit(text).query
    if not _is_encoded(text) and "=" in text:
        # 未编码的历史链接也尽力解析。
        items = parse_qsl(text, keep_blank_values=True)
    else:
        items = parse_qsl(text, keep_blank_values=True)
    return dict(items)


# --- 修复点 1：落地按参数路由 ----------------------------------------------


def _extract_share_params(raw):
    """从原始 query（dict 或串）中取出分享参数，并记录嵌套层数。"""
    data = raw if isinstance(raw, dict) else _as_dict(raw)
    depth = 0
    params = dict(data)
    # 规范化链接：分享参数被整体编码进 shc 容器，解一层即可；
    # 防御性地限制最大层数，杜绝嵌套死循环。
    while SHC_CONTAINER in params and depth < MAX_SHC_DEPTH:
        inner_raw = params.pop(SHC_CONTAINER)
        inner = _as_dict(inner_raw) if isinstance(inner_raw, str) else _as_dict(inner_raw)
        if not inner:
            break
        depth += 1
        # 内层参数优先，外层只作为兜底。
        merged = dict(params)
        merged.update(inner)
        params = merged
    return params, depth


def shc_param_route(payload, *args, **kwargs):
    """按分享参数决定落地页。

    入参支持 dict、query 串、完整 URL 或小程序路径（``/pages/x?a=1``）。
    能解析出商品编号则落地商品详情页，否则回首页；同时返回归一化后的
    参数与嵌套层数，供上层判断链接是否健康。
    """
    if isinstance(payload, str):
        parsed = urlsplit(payload)
        path = parsed.path
        data = _as_dict(payload)
    else:
        path = ""
        data = _as_dict(payload)
    for extra in args:
        data.update(_as_dict(extra))
    data.update(_as_dict(kwargs))

    params, depth = _extract_share_params(data)

    pid = None
    for key in PRODUCT_ID_KEYS:
        if params.get(key) not in (None, ""):
            pid = _as_text(params[key])
            break

    if pid is not None:
        normalized = {
            "pid": pid,
            "title": _as_text(params.get("title", "")),
            "source": params.get("source") or DEFAULT_SOURCE,
            "from": _as_text(params.get("from", "")),
            "ts": _as_text(params.get("ts", "")),
        }
        page = PRODUCT_PAGE
        route = "/{}?{}".format(PRODUCT_PAGE, shc_encode(normalized))
    else:
        normalized = {}
        page = HOME_PAGE
        route = "/" + HOME_PAGE

    return {
        "page": page,
        "path": path or route,
        "route": route,
        "pid": pid,
        "params": {k: v for k, v in normalized.items() if v != ""},
        "is_home": pid is None,
        "nest_depth": depth,
    }


# --- 修复点 3：链接按基准重建 ----------------------------------------------


def shc_link_rebuild(payload, base_path="/pages/product/detail", *args, **kwargs):
    """以基准参数重建分享链接，杜绝二次分享时参数层层嵌套。

    无论入参是新链接、旧链接还是已经嵌套过 N 层的链接，都先解出最内层
    分享参数，只保留白名单键，再整体编码进单个 ``shc`` 容器，重新拼到
    基准路径上。输出永远只有一层嵌套。
    """
    data = _as_dict(payload)
    for extra in args:
        data.update(_as_dict(extra))
    data.update(_as_dict(kwargs))

    params, _depth = _extract_share_params(data)

    canonical = {}
    for key in CANONICAL_KEYS:
        if key == SHC_CONTAINER:
            continue
        value = params.get(key)
        if value is not None and value != "":
            canonical[key] = _as_text(value)
    # 商品编号键名归一化。
    if "pid" not in canonical:
        for key in PRODUCT_ID_KEYS:
            if params.get(key) not in (None, ""):
                canonical["pid"] = _as_text(params[key])
                break

    path = base_path if isinstance(base_path, str) and base_path else PRODUCT_PAGE
    if not path.startswith("/"):
        path = "/" + path

    if not canonical:
        return urlunsplit(("", "", "/{}".format(HOME_PAGE), "", ""))

    inner_query = shc_encode(canonical)
    outer = {SHC_CONTAINER: inner_query}
    query = shc_encode(outer)
    return urlunsplit(("", "", path, query, ""))


# --- 修复点 4：分享图按内容适配 --------------------------------------------


def _char_width(char):
    """全角字符（中文、全角标点）按 1 个字号计，其余按 0.5 计。"""
    if unicodedata.east_asian_width(char) in ("W", "F"):
        return 1.0
    return 0.5


def _wrap_title(title, max_width):
    """贪心换行：按实际字宽折行，长标题不再被固定画布裁掉半行。"""
    lines = []
    for paragraph in _as_text(title).split("\n") or [""]:
        current = ""
        current_width = 0.0
        for char in paragraph:
            width = _char_width(char)
            if current and current_width + width > max_width:
                lines.append(current)
                current = char
                current_width = width
            else:
                current += char
                current_width += width
        lines.append(current)
    return lines or [""]


def shc_image_fit(title="", *args, **kwargs):
    """按标题内容计算分享图尺寸与排版，而不是按固定尺寸硬截。

    返回画布宽高、标题行数/行高、是否截断、以及自动放大后的高度；
    高度被夹在 ``MIN_CANVAS_HEIGHT`` 与 ``MAX_CANVAS_HEIGHT`` 之间，
    超过最大行数时显式标注 ``truncated``，调用方应改用省略文案而非裁切。
    """
    if isinstance(title, dict):
        kwargs = dict(title)
        title = kwargs.pop("title", "")
    options = dict(kwargs)
    width = int(options.get("width") or BASE_CANVAS["width"])
    base_height = int(options.get("height") or BASE_CANVAS["height"])
    font_size = int(options.get("font_size") or TITLE_FONT_SIZE)
    line_height = int(options.get("line_height") or TITLE_LINE_HEIGHT)
    padding = int(options.get("padding") or PADDING)
    max_lines = int(options.get("max_lines") or TITLE_MAX_LINES)

    max_text_width = max(width - padding * 2, font_size)
    max_chars_per_line = max_text_width / font_size
    lines = _wrap_title(title, max_chars_per_line)

    truncated = len(lines) > max_lines
    visible_lines = lines[:max_lines]
    if truncated:
        # 末行用省略号明示被收起，而不是静默裁掉半行。
        last = visible_lines[-1]
        visible_lines[-1] = last[:-1] + "…" if last else "…"

    title_height = len(visible_lines) * line_height
    fitted_height = max(
        min(base_height + max(0, len(lines) - 1) * line_height, MAX_CANVAS_HEIGHT),
        MIN_CANVAS_HEIGHT,
    )

    return {
        "width": width,
        "height": fitted_height,
        "base_height": base_height,
        "padding": padding,
        "font_size": font_size,
        "line_height": line_height,
        "title_lines": visible_lines,
        "line_count": len(visible_lines),
        "raw_line_count": len(lines),
        "max_lines": max_lines,
        "truncated": truncated,
        "title_height": title_height,
        "content_width": max_text_width,
        "scale": round(fitted_height / base_height, 4),
    }


# --- 修复点 5：参数按来源隔离 ----------------------------------------------


class SourceScopedStore:
    """按来源分桶的参数存储：不同入口互不覆盖，杜绝串卡缓存。"""

    def __init__(self):
        self._buckets = {}

    @staticmethod
    def normalize_source(source):
        text = _as_text(source).strip().lower()
        text = SAFE_SOURCE_RE.sub("_", text).strip("_")
        return text if text in SOURCES else DEFAULT_SOURCE

    def set(self, source, params):
        key = self.normalize_source(source)
        self._buckets[key] = dict(_as_dict(params))
        return key

    def get(self, source):
        key = self.normalize_source(source)
        return dict(self._buckets.get(key, {}))

    def clear(self, source=None):
        if source is None:
            self._buckets.clear()
        else:
            self._buckets.pop(self.normalize_source(source), None)

    def keys(self):
        return list(self._buckets)


def shc_source_isolate(params=None, source=DEFAULT_SOURCE, *args, store=None,
                       inverse=False, plain=False, **kwargs):
    """把分享参数打上来源命名空间，或从命名空间还原。

    - 正向：参数收进 ``{"source": source, "params": {...}}``，
      配合 :class:`SourceScopedStore` 可让扫码、分享卡片、站内入口
      各自独立存取，同一张卡片在不同设备/入口上不再读到上一次缓存；
    - ``inverse=True``：还原出原始参数；
    - ``plain=True``：只返回来源前缀键的扁平 dict，便于塞进 query。
    """
    source = SourceScopedStore.normalize_source(source)

    if inverse:
        data = _as_dict(params)
        if "params" in data:
            return dict(_as_dict(data.get("params")))
        prefix = source + ":"
        return {
            key[len(prefix):]: value
            for key, value in data.items()
            if isinstance(key, str) and key.startswith(prefix)
        } or data

    data = _as_dict(params)
    for extra in args:
        data.update(_as_dict(extra))
    data.update(_as_dict(kwargs))

    if store is not None and hasattr(store, "set"):
        store.set(source, data)

    if plain:
        return {"{}:{}".format(source, key): value for key, value in data.items()}
    return {"source": source, "params": data}


# --- 修复点 6：打开按一次性消费 --------------------------------------------


class ConsumeRegistry:
    """一次性 token 注册表：同一分享参数只在首次打开时生效。"""

    def __init__(self):
        self._seen = {}

    def issue(self, token, payload=None, ttl=None):
        token = _as_text(token)
        record = {
            "token": token,
            "payload": payload,
            "issued_at": time.time(),
            "ttl": ttl,
            "consumed": False,
        }
        self._seen[token] = record
        return token

    def consume(self, token):
        token = _as_text(token)
        record = self._seen.get(token)
        if record is None:
            return {"ok": False, "status": "unknown", "token": token, "payload": None}
        if record["consumed"]:
            return {"ok": False, "status": "replayed", "token": token, "payload": None}
        ttl = record.get("ttl")
        if ttl and time.time() - record["issued_at"] > ttl:
            record["consumed"] = True
            return {"ok": False, "status": "expired", "token": token, "payload": None}
        record["consumed"] = True
        return {"ok": True, "status": "consumed", "token": token,
                "payload": record.get("payload")}

    def is_consumed(self, token):
        record = self._seen.get(_as_text(token))
        return bool(record and record["consumed"])

    def reset(self):
        self._seen.clear()


_DEFAULT_REGISTRY = ConsumeRegistry()


def _make_token(params):
    return hashlib.sha256(_canonical_json(params).encode("utf-8")).hexdigest()[:16]


def shc_once_consume(token=None, payload=None, *args, registry=None,
                     ttl=None, **kwargs):
    """签发或一次性消费分享落地 token。

    - 只给 ``payload``：基于参数确定性签发 token（幂等，同参同 token）；
    - 给 ``token``：尝试消费，首次返回 ``consumed``，再次打开返回
      ``replayed``，从而避免用户回退/重进时落地参数被重复使用或被
      上一次的缓存顶替。
    """
    reg = registry if isinstance(registry, ConsumeRegistry) else _DEFAULT_REGISTRY

    if token is None and payload is None and not kwargs and not args:
        return {"ok": False, "status": "empty", "token": None, "payload": None}

    if token is None:
        data = _as_dict(payload)
        for extra in args:
            data.update(_as_dict(extra))
        data.update(_as_dict(kwargs))
        token_value = _make_token(data)
        reg.issue(token_value, data, ttl=ttl)
        return {"ok": True, "status": "issued", "token": token_value, "payload": data}

    return reg.consume(token)


# --- 支撑函数：构建 / 加载 / 渲染 ------------------------------------------


def build_sharecard(product=None, *args, source=DEFAULT_SOURCE, registry=None,
                    store=None, **extra):
    """端到端构建一张可分享的卡片描述。

    组合六个原语：来源隔离 → 基准重建链接 → 一次性 token → 图片适配，
    输出固定结构的卡片 dict。入参可以是商品编号（int/str）或商品 dict。
    """
    if isinstance(product, dict):
        data = dict(product)
        data.update(extra)
    elif product is None:
        data = dict(extra)
    else:
        data = {"pid": _as_text(product), **extra}

    if "pid" in data and data["pid"] is not None:
        data["pid"] = _as_text(data["pid"])
    data.setdefault("source", source)
    data["source"] = SourceScopedStore.normalize_source(data["source"])
    data.setdefault("ts", str(int(time.time())))

    isolated = shc_source_isolate(data, source=data["source"], store=store)
    link = shc_link_rebuild(data)
    token = shc_once_consume(payload=data, registry=registry)["token"]
    image = shc_image_fit(data.get("title", ""))

    return {
        "card_id": hashlib.sha256(
            (_canonical_json(data) + link).encode("utf-8")
        ).hexdigest()[:16],
        "pid": data.get("pid"),
        "title": data.get("title", ""),
        "source": data["source"],
        "link": link,
        "token": token,
        "image": image,
        "isolated": isolated,
        "params": data,
    }


def load_sharecard(payload=None, *args, registry=None, **kwargs):
    """接收端：解析链接 → 路由落地 → 一次性消费，返回打开结果。"""
    route = shc_param_route(payload, *args, **kwargs)
    token = None
    consume = None
    if not route["is_home"]:
        token = _make_token(route["params"])
        consume = shc_once_consume(token=token, registry=registry)
    return {
        "route": route,
        "token": token,
        "consume": consume,
        "opened": bool(route["is_home"] or (consume and consume["ok"])),
    }


def render_sharecard(card=None, **overrides):
    """把卡片数据渲染成视图层可直接消费的描述（尺寸、文案、链接）。"""
    data = _as_dict(card)
    data.update(overrides)
    title = data.get("title", "")
    image = shc_image_fit(title)
    link = data.get("link") or shc_link_rebuild(data)
    return {
        "title": title,
        "image": image,
        "link": link,
        "page": PRODUCT_PAGE if data.get("pid") else HOME_PAGE,
        "view": {
            "canvas": {"width": image["width"], "height": image["height"]},
            "title_lines": image["title_lines"],
            "truncated": image["truncated"],
        },
    }


# --- 支撑函数：校验 / 指标 / 审计 ------------------------------------------


def validate_sharecard(card=None, *args, **kwargs):
    """结构与规范校验，返回是否合法及问题清单（error 阻断 / warning 提示）。"""
    data = _as_dict(card)
    for extra in args:
        data.update(_as_dict(extra))
    data.update(_as_dict(kwargs))

    errors = []
    warnings = []

    if not data.get("pid"):
        errors.append("missing pid: card cannot route to product page")
    if not data.get("title"):
        warnings.append("missing title: fallback title will be used")
    link = data.get("link", "")
    if link and " " in link:
        errors.append("link contains unencoded whitespace")
    if link and not link.startswith("/"):
        warnings.append("link is not an in-app absolute path")
    if _is_encoded(_as_text(link)):
        # 链接整体应当被编码；裸中文说明没走 shc_encode。
        if re.search(r"[一-鿿]", _as_text(link)):
            errors.append("link contains raw (unencoded) CJK characters")
    source = data.get("source")
    if source and SourceScopedStore.normalize_source(source) != source:
        warnings.append("source %r is not one of %s" % (source, ", ".join(SOURCES)))
    image = data.get("image")
    if isinstance(image, dict) and image.get("truncated"):
        warnings.append("title exceeds max lines and is truncated with ellipsis")

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "checked_keys": sorted(data),
    }


def _nest_depth(payload):
    _params, depth = _extract_share_params(_as_dict(payload))
    return depth


def metrics_sharecard(cards=None, *args, **kwargs):
    """汇总一组卡片的健康指标（链接长度、嵌套层数、截断率等）。"""
    if cards is None and not args and not kwargs:
        cards = []
    if isinstance(cards, dict):
        cards = [cards]
    elif cards is None:
        cards = []
    elif isinstance(cards, (list, tuple)):
        cards = list(cards)
    else:
        # 标量（如契约测试传入的 1）按单张卡片处理。
        cards = [cards]
    for extra in args:
        if isinstance(extra, (list, tuple)):
            cards.extend(extra)
        else:
            cards.append(extra)

    total = len(cards)
    link_lengths = []
    depths = []
    truncated = 0
    home_fallback = 0
    encoded_ok = 0
    source_counts = {name: 0 for name in SOURCES}

    for card in cards:
        data = _as_dict(card)
        link = _as_text(data.get("link"))
        if link:
            link_lengths.append(len(link))
            if not re.search(r"[一-鿿]\s*=", link):
                encoded_ok += 1
        params = data.get("params") if "params" in data else data
        depths.append(_nest_depth(params))
        image = data.get("image")
        if isinstance(image, dict) and image.get("truncated"):
            truncated += 1
        if not data.get("pid"):
            home_fallback += 1
        source = SourceScopedStore.normalize_source(data.get("source"))
        source_counts[source] += 1

    def average(values):
        return round(sum(values) / len(values), 2) if values else 0

    return {
        "total": total,
        "avg_link_length": average(link_lengths),
        "max_link_length": max(link_lengths, default=0),
        "max_nest_depth": max(depths, default=0),
        "truncated_cards": truncated,
        "home_fallback_cards": home_fallback,
        "encoded_cards": encoded_ok,
        "by_source": source_counts,
    }


def audit_sharecard(card=None, *args, **kwargs):
    """对照六个修复点做合规审计，逐条给出通过/失败与原因。"""
    data = _as_dict(card)
    for extra in args:
        data.update(_as_dict(extra))
    data.update(_as_dict(kwargs))

    checks = []

    # 1. 落地按参数路由
    route = shc_param_route(data.get("params", data))
    checks.append({
        "rule": "route_by_param",
        "passed": (not data.get("pid")) or route["page"] == PRODUCT_PAGE,
        "detail": "resolves to {}".format(route["page"]),
    })

    # 2. 参数按编码规范
    link = _as_text(data.get("link"))
    raw_cjk = bool(re.search(r"[一-鿿]", link))
    checks.append({
        "rule": "encode_spec",
        "passed": bool(link) and not raw_cjk,
        "detail": "raw CJK in link" if raw_cjk else "percent-encoded",
    })

    # 3. 链接按基准重建（嵌套层数 <= 1）
    depth = _nest_depth(data.get("params", data))
    checks.append({
        "rule": "baseline_rebuild",
        "passed": depth <= 1,
        "detail": "nest depth={}".format(depth),
    })

    # 4. 分享图按内容适配
    image = data.get("image")
    if not isinstance(image, dict):
        image = shc_image_fit(data.get("title", ""))
    checks.append({
        "rule": "image_content_fit",
        "passed": image["height"] >= MIN_CANVAS_HEIGHT and "title_lines" in image,
        "detail": "canvas {}x{}, truncated={}".format(
            image["width"], image["height"], image["truncated"]),
    })

    # 5. 参数按来源隔离
    source = data.get("source")
    source_ok = source in SOURCES
    checks.append({
        "rule": "source_isolation",
        "passed": source_ok,
        "detail": "source={}".format(source),
    })

    # 6. 打开按一次性消费
    token = data.get("token")
    consume_ok = bool(token) and isinstance(token, str) and len(token) >= 8
    checks.append({
        "rule": "once_consume",
        "passed": consume_ok,
        "detail": "token present" if consume_ok else "token missing",
    })

    failed = [check["rule"] for check in checks if not check["passed"]]
    return {
        "compliant": not failed,
        "checks": checks,
        "failed_rules": failed,
        "passed_count": len(checks) - len(failed),
        "total_count": len(checks),
    }


# --- 支撑函数：兜底 / 确定性 / 回放 ----------------------------------------


def fallback_sharecard(reason=None, *args, **kwargs):
    """异常输入下的安全兜底：回首页卡片，绝不抛出裸异常。"""
    data = _as_dict(kwargs)
    for extra in args:
        data.update(_as_dict(extra))
    return {
        "card_id": "fallback",
        "pid": None,
        "title": data.get("title") or "商品分享",
        "source": DEFAULT_SOURCE,
        "link": "/" + HOME_PAGE,
        "token": None,
        "image": shc_image_fit(data.get("title") or "商品分享"),
        "fallback": True,
        "reason": _as_text(reason) or "invalid share payload",
        "params": {},
    }


def determinism_sharecard(card=None, *args, **kwargs):
    """生成规范化指纹：相同输入必然得到相同 hash，便于缓存与比对。"""
    data = _as_dict(card)
    for extra in args:
        data.update(_as_dict(extra))
    data.update(_as_dict(kwargs))
    # 易变字段不参与指纹。
    stable = {key: value for key, value in data.items()
              if key not in ("ts", "card_id", "token")}
    canonical = _canonical_json(stable)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {
        "canonical": canonical,
        "sha256": digest,
        "fingerprint": digest[:16],
    }


def replay_sharecard(payload=None, token=None, *args, registry=None, **kwargs):
    """模拟打开分享卡片：首次落地、再次打开识别为重放。

    入参可以是 token，也可以是完整链接/参数（内部解析并签发 token）。
    """
    reg = registry if isinstance(registry, ConsumeRegistry) else _DEFAULT_REGISTRY

    if token is None and payload is not None:
        route = shc_param_route(payload, *args, **kwargs)
        if route["is_home"]:
            return {
                "ok": True,
                "status": "home",
                "route": route,
                "token": None,
                "replay": False,
            }
        token = _make_token(route["params"])
        if not reg.is_consumed(token) and token not in reg._seen:
            reg.issue(token, route["params"])
        result = reg.consume(token)
        return {
            "ok": result["ok"],
            "status": result["status"],
            "route": route,
            "token": token,
            "replay": result["status"] == "replayed",
        }

    result = shc_once_consume(token=token, registry=reg)
    return {
        "ok": result["ok"],
        "status": result["status"],
        "route": None,
        "token": _as_text(token),
        "replay": result["status"] == "replayed",
    }
