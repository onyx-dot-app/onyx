from onyx.tools.tool_implementations.sandbox.browser_sites import (
    normalize_origin,
    target_origin,
)


def test_an_origin_drops_the_default_port() -> None:
    assert normalize_origin("https://a.example:443/x") == "https://a.example"
    assert normalize_origin("http://a.example:80") == "http://a.example"
    assert normalize_origin("http://a.example:8080") == "http://a.example:8080"
    assert normalize_origin("https://a.example:0/") == "https://a.example:0"
    # An IPv6 host keeps its brackets, as in Chrome's origin
    assert normalize_origin("http://[::1]:3000/x") == "http://[::1]:3000"
    # A Unicode host takes its ASCII form, as Chrome reports it
    assert normalize_origin("https://bücher.example/") == (
        "https://xn--bcher-kva.example"
    )
    # UTS46 without the transitional mapping keeps "ß", as a browser does
    assert normalize_origin("https://faß.de/") == "https://xn--fa-hia.de"
    assert normalize_origin("https://xn--fa-hia.de/") == "https://xn--fa-hia.de"
    assert normalize_origin("https://mail%2Eexample/") == "https://mail.example"
    assert normalize_origin("about:blank") is None
    assert normalize_origin("ftp://files.example") is None


def test_a_host_takes_the_spelling_that_the_browser_reports() -> None:
    # Lowercase after percent-decoding.
    assert normalize_origin("https://mail%45xample.com/") == "https://mailexample.com"
    # An IPv6 host in its shortest form, with an IPv4 tail in hex.
    assert normalize_origin("http://[0:0:0:0:0:0:0:1]:3000/") == "http://[::1]:3000"
    assert normalize_origin("http://[2001:DB8:0:0:1:0:0:1]/") == (
        "http://[2001:db8::1:0:0:1]"
    )
    assert normalize_origin("http://[1:0:2:3:4:5:6:7]/") == "http://[1:0:2:3:4:5:6:7]"
    assert normalize_origin("http://[::ffff:1.2.3.4]/") == "http://[::ffff:102:304]"
    assert normalize_origin("http://[fe80::1%25eth0]/") is None
    # An IPv4 host in short, hex and octal forms, in dotted decimal.
    assert normalize_origin("https://127.1/") == "https://127.0.0.1"
    assert normalize_origin("http://0x7f.0.0.1:8080/") == "http://127.0.0.1:8080"
    assert normalize_origin("http://0177.0.0.01/") == "http://127.0.0.1"
    assert normalize_origin("http://2130706433/") == "http://127.0.0.1"
    assert normalize_origin("http://1.2.3.4./") == "http://1.2.3.4"
    assert normalize_origin("http://256.1.1.1/") is None
    assert normalize_origin("http://1.2.3.4.5/") is None
    assert normalize_origin("http://09.1.1.1/") is None
    # A last label that is not a number is a domain.
    assert normalize_origin("http://1.2.3.example/") == "http://1.2.3.example"


def test_a_bare_host_takes_the_scheme_that_the_browser_opens() -> None:
    # As the browser service's normalizeUrl: a loopback host is http, and
    # any other host is https.
    assert normalize_origin("localhost:3000") == "http://localhost:3000"
    assert normalize_origin("127.0.0.1:8080/x") == "http://127.0.0.1:8080"
    assert normalize_origin("[::1]:3000") == "http://[::1]:3000"
    assert normalize_origin("0.0.0.0") == "http://0.0.0.0"
    assert normalize_origin("LocalHost") == "http://localhost"
    assert normalize_origin("example.com:8443") == "https://example.com:8443"
    assert normalize_origin("localhost.example.com") == (
        "https://localhost.example.com"
    )
    assert normalize_origin("mail.example/inbox") == "https://mail.example"


def test_an_http_url_takes_the_host_that_the_browser_opens() -> None:
    # A browser reads "\" as "/" and any run of slashes after an http(s)
    # scheme as the start of the host.
    assert normalize_origin("https:mail.example/action") == "https://mail.example"
    assert normalize_origin("HTTPS:///mail.example") == "https://mail.example"
    assert normalize_origin("https:\\\\mail.example") == "https://mail.example"
    assert normalize_origin("http:mail.example:8080/x") == "http://mail.example:8080"
    assert normalize_origin("https://evil.example\\@good.example/") == (
        "https://evil.example"
    )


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
