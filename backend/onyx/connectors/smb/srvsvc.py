"""The one Server Service RPC call the connector makes: NetrShareGetInfo at
level 502, which returns a share's permissions (its security descriptor).

The call runs over the ``srvsvc`` named pipe of the file server, as
connection-oriented DCE/RPC with NDR encoding and no RPC-level auth: the SMB
session signs and encrypts the pipe. This module only builds and parses the
messages. The gateway moves them.

https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-srvs/
https://pubs.opengroup.org/onlinepubs/9629399/chap12.htm
"""

import struct
import uuid

PIPE_NAME = "srvsvc"
# The largest fragment each side sends. A share's descriptor fits in one.
MAX_FRAGMENT_BYTES = 4280

_SRVSVC_INTERFACE = uuid.UUID("4b324fc8-1670-01d3-1278-5a47bf6ee188")
_SRVSVC_VERSION = (3, 0)
_NDR_TRANSFER_SYNTAX = uuid.UUID("8a885d04-1ceb-11c9-9fe8-08002b104860")
_NDR_VERSION = 2
_NETR_SHARE_GET_INFO = 16
_SHARE_INFO_LEVEL = 502

_PTYPE_REQUEST = 0
_PTYPE_RESPONSE = 2
_PTYPE_FAULT = 3
_PTYPE_BIND = 11
_PTYPE_BIND_ACK = 12
_PTYPE_BIND_NAK = 13
_PFC_FIRST_FRAG = 0x01
_PFC_LAST_FRAG = 0x02
# Little-endian integers, ASCII characters, IEEE floats.
_DATA_REPRESENTATION = b"\x10\x00\x00\x00"

# rpc_vers, rpc_vers_minor, PTYPE, pfc_flags, drep, frag_length,
# auth_length, call_id.
_HEADER = struct.Struct("<BBBB4sHHI")
_U16 = struct.Struct("<H")
_U32 = struct.Struct("<I")

# Win32 status codes in the call's return value.
_ERROR_ACCESS_DENIED = 5
_NERR_NET_NAME_NOT_FOUND = 2310
# DCE/RPC fault statuses.
_NCA_ACCESS_DENIED = 0x00000005
_NCA_OP_RNG_ERROR = 0x1C010002


class SrvsvcError(Exception):
    """The server answered with a message the call does not expect."""


class SrvsvcAccessDeniedError(SrvsvcError):
    """Only an administrator of the file server may read share permissions."""


class SrvsvcShareNotFoundError(SrvsvcError):
    """The server has no share of that name."""


class SrvsvcUnsupportedError(SrvsvcError):
    """The server does not offer the Server Service or this call, e.g. a NAS
    with its own SMB server."""


def _header(ptype: int, body_length: int, call_id: int) -> bytes:
    return _HEADER.pack(
        5,
        0,
        ptype,
        _PFC_FIRST_FRAG | _PFC_LAST_FRAG,
        _DATA_REPRESENTATION,
        _HEADER.size + body_length,
        0,
        call_id,
    )


def _syntax(interface: uuid.UUID, version: int) -> bytes:
    return interface.bytes_le + _U32.pack(version)


def bind_request(call_id: int = 1) -> bytes:
    """Asks the server to use the Server Service interface with NDR."""
    major, minor = _SRVSVC_VERSION
    body: bytes = (
        _U16.pack(MAX_FRAGMENT_BYTES)
        + _U16.pack(MAX_FRAGMENT_BYTES)
        + _U32.pack(0)  # a new association group
        + struct.pack("<BBH", 1, 0, 0)  # one presentation context
        + struct.pack("<HBB", 0, 1, 0)  # context id 0, one transfer syntax
        + _syntax(_SRVSVC_INTERFACE, major | (minor << 16))
        + _syntax(_NDR_TRANSFER_SYNTAX, _NDR_VERSION)
    )
    return _header(_PTYPE_BIND, len(body), call_id) + body


def _parse_header(message: bytes) -> tuple[int, int, int]:
    """The message type, the flags and the fragment length."""
    if len(message) < _HEADER.size:
        raise SrvsvcError("The RPC message is cut off.")
    version, _, ptype, flags, drep, frag_length, auth_length, _ = _HEADER.unpack_from(
        message, 0
    )
    if version != 5:
        raise SrvsvcError(f"The server sent RPC version {version}.")
    if drep[0] & 0xF0 != 0x10:
        raise SrvsvcError("The server sent big-endian RPC data.")
    if auth_length:
        raise SrvsvcError("The server sent an authenticated RPC message.")
    if frag_length > len(message):
        raise SrvsvcError("The RPC message is cut off.")
    return ptype, flags, frag_length


def _raise_fault(message: bytes) -> None:
    # request header fields, then the fault status
    (status,) = _U32.unpack_from(message, _HEADER.size + 8)
    if status == _NCA_ACCESS_DENIED:
        raise SrvsvcAccessDeniedError("The server refused the call.")
    if status == _NCA_OP_RNG_ERROR:
        raise SrvsvcUnsupportedError("The server does not offer NetrShareGetInfo.")
    raise SrvsvcError(f"The server failed the call with RPC fault {status:#010x}.")


def check_bind_ack(message: bytes) -> None:
    """Raises unless the server accepted the interface."""
    try:
        _check_bind_ack(message)
    except struct.error as e:
        raise SrvsvcError(f"The bind answer is malformed: {e}") from e


def _check_bind_ack(message: bytes) -> None:
    ptype, _, _ = _parse_header(message)
    if ptype == _PTYPE_BIND_NAK:
        raise SrvsvcUnsupportedError("The server refused the Server Service interface.")
    if ptype != _PTYPE_BIND_ACK:
        raise SrvsvcError(f"The server answered the bind with RPC type {ptype}.")
    offset: int = _HEADER.size + 8  # max_xmit, max_recv, assoc_group_id
    (address_length,) = _U16.unpack_from(message, offset)
    offset += _U16.size + address_length
    offset += -offset % 4
    (result_count,) = struct.unpack_from("<B", message, offset)
    if result_count < 1:
        raise SrvsvcError("The server accepted no presentation context.")
    (result,) = _U16.unpack_from(message, offset + 4)
    if result != 0:
        raise SrvsvcUnsupportedError("The server refused the NDR transfer syntax.")


def _ndr_string(value: str) -> bytes:
    """A conformant varying string of UTF-16 characters with its NUL, padded
    to four bytes."""
    encoded: bytes = (value + "\0").encode("utf-16-le")
    count: int = len(encoded) // 2
    data: bytes = _U32.pack(count) + _U32.pack(0) + _U32.pack(count) + encoded
    return data + b"\0" * (-len(data) % 4)


def share_info_request(share: str, call_id: int = 2) -> bytes:
    """NetrShareGetInfo(ServerName=NULL, NetName=share, Level=502)."""
    stub: bytes = (
        _U32.pack(0)  # a null ServerName: the server answers for itself
        + _ndr_string(share)
        + _U32.pack(_SHARE_INFO_LEVEL)
    )
    body: bytes = (
        _U32.pack(len(stub))  # alloc_hint
        + _U16.pack(0)  # context id
        + _U16.pack(_NETR_SHARE_GET_INFO)
        + stub
    )
    return _header(_PTYPE_REQUEST, len(body), call_id) + body


def response_stub(fragments: list[bytes]) -> bytes:
    """The call's output from the response fragments, in order."""
    try:
        return _response_stub(fragments)
    except struct.error as e:
        raise SrvsvcError(f"The RPC response is malformed: {e}") from e


def _response_stub(fragments: list[bytes]) -> bytes:
    stub: bytes = b""
    for index, message in enumerate(fragments):
        ptype, flags, frag_length = _parse_header(message)
        if ptype == _PTYPE_FAULT:
            _raise_fault(message)
        if ptype != _PTYPE_RESPONSE:
            raise SrvsvcError(f"The server answered the call with RPC type {ptype}.")
        if bool(flags & _PFC_FIRST_FRAG) != (index == 0):
            raise SrvsvcError("The RPC response fragments are out of order.")
        # alloc_hint, context id, cancel count, reserved
        stub += message[_HEADER.size + 8 : frag_length]
    return stub


def is_last_fragment(message: bytes) -> bool:
    _, flags, _ = _parse_header(message)
    return bool(flags & _PFC_LAST_FRAG)


class _Reader:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._offset = 0

    def u32(self) -> int:
        self._offset += -self._offset % 4
        (value,) = _U32.unpack_from(self._data, self._offset)
        self._offset += _U32.size
        return value

    def skip_string(self) -> None:
        max_count: int = self.u32()
        self.u32()  # offset
        actual_count: int = self.u32()
        if actual_count > max_count:
            raise SrvsvcError("An RPC string is longer than its buffer.")
        self._offset += 2 * actual_count

    def bytes(self, length: int) -> bytes:
        if self._offset + length > len(self._data):
            raise SrvsvcError("The RPC response is cut off.")
        value: bytes = self._data[self._offset : self._offset + length]
        self._offset += length
        return value


def parse_share_info(stub: bytes) -> bytes | None:
    """The share's security descriptor, in self-relative form. None when the
    answer holds none: Samba answers a caller that may not see the
    descriptor this way, so no descriptor never means an open share."""
    try:
        reader = _Reader(stub)
        level: int = reader.u32()
        info_pointer: int = reader.u32()
        if info_pointer == 0:
            _raise_status(_status_at_end(stub))
            raise SrvsvcError("The server returned no share information.")
        if level != _SHARE_INFO_LEVEL:
            raise SrvsvcError(f"The server returned share information level {level}.")
        netname, _, remark, _, _, _, path, password, length, descriptor = (
            reader.u32() for _ in range(10)
        )
        # The strings follow the structure in field order.
        for pointer in (netname, remark, path, password):
            if pointer:
                reader.skip_string()
        security_descriptor: bytes | None = None
        if descriptor:
            count: int = reader.u32()
            if count != length:
                raise SrvsvcError("The descriptor length does not match its buffer.")
            security_descriptor = reader.bytes(count)
        _raise_status(reader.u32())
        return security_descriptor or None
    except struct.error as e:
        raise SrvsvcError(f"The RPC response is malformed: {e}") from e


def _status_at_end(stub: bytes) -> int:
    if len(stub) < 4:
        raise SrvsvcError("The RPC response is cut off.")
    (status,) = _U32.unpack_from(stub, len(stub) - 4)
    return status


def _raise_status(status: int) -> None:
    if status == 0:
        return
    if status == _ERROR_ACCESS_DENIED:
        raise SrvsvcAccessDeniedError("The server refused to show the share.")
    if status == _NERR_NET_NAME_NOT_FOUND:
        raise SrvsvcShareNotFoundError("The server has no share of that name.")
    raise SrvsvcError(f"NetrShareGetInfo failed with status {status}.")
