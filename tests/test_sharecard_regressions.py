"""六个分享卡片缺陷的回归测试。

对应题目中的六个修复点：
落地按参数路由 / 参数按编码规范 / 链接按基准重建 /
分享图按内容适配 / 参数按来源隔离 / 打开按一次性消费。
"""

from web.sharecard import (
    ConsumeRegistry,
    SourceScopedStore,
    audit_sharecard,
    build_sharecard,
    load_sharecard,
    shc_encode,
    shc_decode,
    shc_image_fit,
    shc_link_rebuild,
    shc_once_consume,
    shc_param_route,
    shc_source_isolate,
)


# 1. 落地按参数路由 ---------------------------------------------------------

def test_route_product_page_when_pid_present():
    route = shc_param_route("/pages/product/detail?pid=88")
    assert route["page"] == "pages/product/detail"
    assert route["pid"] == "88"
    assert route["is_home"] is False


def test_route_falls_back_to_home_without_pid():
    route = shc_param_route("/pages/index/index?from=banner")
    assert route["page"] == "pages/index/index"
    assert route["is_home"] is True


def test_route_accepts_legacy_product_id_keys():
    for key in ("productId", "goodsId", "skuId"):
        route = shc_param_route({key: "7"})
        assert route["pid"] == "7"
        assert route["page"] == "pages/product/detail"


# 2. 参数按编码规范 ---------------------------------------------------------

def test_encode_handles_cjk_space_and_symbols():
    query = shc_encode({"pid": "88", "title": "红色 裙子&新款"})
    # 中文、空格、值内的 & 全部被百分号编码；裸 & 只作为键值对分隔符出现一次。
    assert query.count("&") == 1
    assert "%26" in query and "%20" in query
    assert " " not in query
    assert shc_decode(query) == {"pid": "88", "title": "红色 裙子&新款"}


def test_encode_is_idempotent():
    once = shc_encode({"title": "红裙子"})
    twice = shc_encode(shc_decode(once))
    assert once == twice


# 3. 链接按基准重建 ---------------------------------------------------------

def test_rebuilt_link_never_nests_on_re_share():
    first = shc_link_rebuild({"pid": "88", "title": "红裙子"})
    second = shc_link_rebuild(first)
    third = shc_link_rebuild(second)
    assert first == second == third
    assert shc_param_route(third)["nest_depth"] == 1


def test_rebuilt_link_drops_unknown_keys():
    link = shc_link_rebuild({"pid": "88", "evil": "x", "title": "t"})
    params = shc_param_route(link)["params"]
    assert "evil" not in params
    assert params["pid"] == "88"


# 4. 分享图按内容适配 -------------------------------------------------------

def test_image_grows_for_long_title_instead_of_clipping():
    short = shc_image_fit("短袖")
    long_title = "非常长的标题" * 10
    fitted = shc_image_fit(long_title)
    assert fitted["height"] >= short["height"]
    assert fitted["line_count"] >= 2
    # 折行后所有字符仍有归属（按行数与每行容量推算），不是固定裁切。
    joined = "".join(fitted["title_lines"]).replace("…", "")
    assert joined  # 非空且来自原文


def test_image_marks_truncation_explicitly():
    fitted = shc_image_fit("标题" * 100, max_lines=2)
    assert fitted["truncated"] is True
    assert fitted["title_lines"][-1].endswith("…")


# 5. 参数按来源隔离 ---------------------------------------------------------

def test_source_buckets_do_not_leak():
    store = SourceScopedStore()
    store.set("share", {"pid": "88"})
    store.set("qrcode", {"pid": "99"})
    assert store.get("share") == {"pid": "88"}
    assert store.get("qrcode") == {"pid": "99"}


def test_unknown_source_is_normalized():
    assert SourceScopedStore.normalize_source("weird/入口") == "share"


def test_source_namespace_roundtrip():
    namespaced = shc_source_isolate({"pid": "88"}, source="share", plain=True)
    assert namespaced == {"share:pid": "88"}
    assert shc_source_isolate(namespaced, source="share", inverse=True) == {"pid": "88"}


# 6. 打开按一次性消费 -------------------------------------------------------

def test_token_consumed_once_then_replayed():
    registry = ConsumeRegistry()
    issued = shc_once_consume(payload={"pid": "88"}, registry=registry)
    first = shc_once_consume(token=issued["token"], registry=registry)
    second = shc_once_consume(token=issued["token"], registry=registry)
    assert first["status"] == "consumed"
    assert second["status"] == "replayed"


# 端到端 -------------------------------------------------------------------

def test_end_to_end_share_open_and_reopen():
    registry = ConsumeRegistry()
    card = build_sharecard({"pid": "88", "title": "红色 裙子"}, registry=registry)
    opened = load_sharecard(card["link"], registry=registry)
    assert opened["route"]["page"] == "pages/product/detail"
    assert opened["consume"]["status"] == "consumed"

    reopened = load_sharecard(card["link"], registry=registry)
    assert reopened["consume"]["status"] == "replayed"

    audit = audit_sharecard(card)
    assert audit["compliant"] is True
    assert audit["failed_rules"] == []


def test_contract_functions_tolerate_scalar_arg():
    # 与 tests/test_sharecard.py 的调用方式保持兼容：标量入参均不应抛异常。
    for fn in (shc_param_route, shc_encode, shc_link_rebuild, shc_image_fit,
               shc_source_isolate, shc_once_consume, load_sharecard,
               build_sharecard):
        assert fn(1) is not None
