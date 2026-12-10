from onyx.tools.tool_implementations.sandbox.browser_sites import (
    normalize_origin,
    target_origin,
)


def test_an_origin_drops_the_default_port() -> None:
    assert normalize_origin("https://a.example:443/x") == "https://a.example"
    assert normalize_origin("http://a.example:80") == "http://a.example"
    assert normalize_origin("http://a.example:8080") == "http://a.example:8080"
    # An IPv6 host keeps its brackets, as in Chrome's origin
    assert normalize_origin("http://[::1]:3000/x") == "http://[::1]:3000"
    # A Unicode host takes its ASCII form, as Chrome reports it
    assert normalize_origin("https://bücher.example/") == (
        "https://xn--bcher-kva.example"
    )
    assert normalize_origin("about:blank") is None
    assert normalize_origin("ftp://files.example") is None


def test_the_target_origin_reads_a_tab_only_when_the_call_acts_on_one() -> None:
    asked: list[str | None] = []

    def tab_origin(tab_id: str | None) -> str | None:
        asked.append(tab_id)
        return "https://tab.example"

    assert target_origin("status", {}, tab_origin) is None
    assert target_origin("open", {"url": "a.example"}, tab_origin) == (
        "https://a.example"
    )
    assert target_origin("navigate", {"history": "back"}, tab_origin) is None
    assert asked == []
    assert target_origin("navigate", {"history": "reload"}, tab_origin) == (
        "https://tab.example"
    )
    assert target_origin("snapshot", {"tab": "t2"}, tab_origin) == (
        "https://tab.example"
    )
    assert asked == [None, "t2"]
