import struct

import pytest

from onyx.connectors.smb import srvsvc
from onyx.connectors.smb.security_descriptor import (
    AceKind,
    parse_security_descriptor,
)

# NetrShareGetInfo level 502 output from Windows Server 2022, as an
# administrator of the file server. Plans gives Read to Everyone.
_PLANS_STUB = bytes.fromhex(
    "f60100000000020004000200000000000800020000000000ffffffff000000000c000200"
    "00000000600000001000020006000000000000000600000050006c0061006e0073000000"
    "0100000000000000010000000000000010000000000000001000000043003a005c005300"
    "680061007200650073005c0050006c0061006e0073000000600000000100048048000000"
    "540000000000000014000000020034000200000000001800ff011f000102000000000005"
    "200000002002000000001400a90012000101000000000001000000000101000000000005"
    "1200000001010000000000051200000000000000"
)
# HR gives Read to two domain principals only.
_HR_STUB = bytes.fromhex(
    "f60100000000020004000200000000000800020000000000ffffffff000000000c000200"
    "000000009400000010000200030000000000000003000000480052000000000001000000"
    "0000000001000000000000000d000000000000000d00000043003a005c00530068006100"
    "7200650073005c00480052000000000094000000010004807c0000008800000000000000"
    "14000000020068000300000000001800ff011f0001020000000000052000000020020000"
    "00002400a9001200010500000000000515000000a8fa6f3e1d0797abfffbe62259040000"
    "00002400a9001200010500000000000515000000a8fa6f3e1d0797abfffbe62250040000"
    "01010000000000051200000001010000000000051200000000000000"
)
# The output for a caller that is not an administrator, and for a missing share.
_DENIED_STUB = bytes.fromhex("f60100000000000005000000")
_NOT_FOUND_STUB = bytes.fromhex("f60100000000000006090000")


def _response(stub: bytes, ptype: int = 2, flags: int = 0x03) -> bytes:
    body: bytes = struct.pack("<IHBB", len(stub), 0, 0, 0) + stub
    return (
        struct.pack(
            "<BBBB4sHHI", 5, 0, ptype, flags, b"\x10\0\0\0", 16 + len(body), 0, 2
        )
        + body
    )


def test_parses_the_share_permissions_windows_returns() -> None:
    plans_bytes = srvsvc.parse_share_info(_PLANS_STUB)
    hr_bytes = srvsvc.parse_share_info(_HR_STUB)
    assert plans_bytes is not None and hr_bytes is not None
    plans = parse_security_descriptor(plans_bytes)
    hr = parse_security_descriptor(hr_bytes)

    assert [(ace.kind, ace.sid, ace.mask) for ace in plans.aces] == [
        (AceKind.ALLOW, "S-1-5-32-544", 0x1F01FF),
        (AceKind.ALLOW, "S-1-1-0", 0x1200A9),
    ]
    assert [ace.sid for ace in hr.aces] == [
        "S-1-5-32-544",
        "S-1-5-21-1047526056-2878801693-585563135-1113",
        "S-1-5-21-1047526056-2878801693-585563135-1104",
    ]


def test_maps_the_status_of_a_refused_call() -> None:
    with pytest.raises(srvsvc.SrvsvcAccessDeniedError):
        srvsvc.parse_share_info(_DENIED_STUB)
    with pytest.raises(srvsvc.SrvsvcShareNotFoundError):
        srvsvc.parse_share_info(_NOT_FOUND_STUB)


def test_joins_response_fragments_and_maps_a_fault() -> None:
    first = _response(_PLANS_STUB[:40], flags=0x01)
    last = _response(_PLANS_STUB[40:], flags=0x02)

    assert not srvsvc.is_last_fragment(first)
    assert srvsvc.response_stub([first, last]) == _PLANS_STUB
    with pytest.raises(srvsvc.SrvsvcError, match="out of order"):
        srvsvc.response_stub([last, first])
    with pytest.raises(srvsvc.SrvsvcAccessDeniedError):
        srvsvc.response_stub([_response(struct.pack("<I", 5), ptype=3)])


def test_request_names_the_share_and_level_502() -> None:
    request = srvsvc.share_info_request("HR")

    assert struct.unpack_from("<H", request, 22)[0] == 16  # opnum
    assert "HR\0".encode("utf-16-le") in request
    assert request.endswith(struct.pack("<I", 502))
    assert struct.unpack_from("<H", request, 8)[0] == len(request)


def test_rejects_a_cut_off_response() -> None:
    with pytest.raises(srvsvc.SrvsvcError):
        srvsvc.parse_share_info(_PLANS_STUB[:60])


def test_a_server_without_the_call_is_unsupported_and_a_cut_off_bind_is_malformed() -> (
    None
):
    with pytest.raises(srvsvc.SrvsvcUnsupportedError):
        srvsvc.response_stub([_response(struct.pack("<I", 0x1C010002), ptype=3)])
    with pytest.raises(srvsvc.SrvsvcUnsupportedError):
        srvsvc.check_bind_ack(_response(b"", ptype=13))
    bind_ack_header_only = _response(b"", ptype=12)[:24]
    with pytest.raises(srvsvc.SrvsvcError, match="malformed|cut off"):
        srvsvc.check_bind_ack(bind_ack_header_only)


def test_an_answer_without_a_descriptor_reads_as_unknown_not_open() -> None:
    """Samba answers a caller that may not see the descriptor with a null
    pointer and success. That must not read as a share open to everyone."""
    stub = struct.pack("<II", 502, 0x20000) + b"\0" * 40 + struct.pack("<I", 0)

    assert srvsvc.parse_share_info(stub) is None


def test_a_cut_off_fault_is_an_rpc_error() -> None:
    short_fault = _response(b"", ptype=3)[:24]

    with pytest.raises(srvsvc.SrvsvcError, match="malformed"):
        srvsvc.response_stub([short_fault])
