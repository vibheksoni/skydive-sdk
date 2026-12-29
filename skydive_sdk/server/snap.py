"""SNAP (SCTP INIT exchanged in SDP as a=sctp-init) for aiortc.

With SNAP both peers put their INIT chunk in SDP and skip the INIT/INIT-ACK/COOKIE
handshake: once DTLS is up, the association is ESTABLISHED. aiortc has no support for it,
so enable() replaces the transport's _init().
"""
import base64
import re
import types

from aiortc.rtcsctptransport import AssociationState as State, InitChunk, tsn_minus_one


ATTR = re.compile(r"^a=sctp-init:(\S+)\r?$", re.M)


def parse_init(sdp):
    m = ATTR.search(sdp)
    if not m:
        return None
    s = m.group(1)
    raw = base64.b64decode(s + "=" * (-len(s) % 4))
    length = int.from_bytes(raw[2:4], "big")
    if raw[0] != InitChunk.type or length > len(raw):
        raise ValueError("bad sctp-init chunk")
    return InitChunk(flags=raw[1], body=raw[4:length])


def local_init_b64(sctp):
    c = InitChunk()
    c.initiate_tag = sctp._local_verification_tag
    c.advertised_rwnd = sctp._advertised_rwnd
    c.outbound_streams = sctp._snap_out
    c.inbound_streams = sctp._inbound_streams_max
    c.initial_tsn = sctp._local_tsn
    sctp._set_extensions(c.params)
    return base64.b64encode(bytes(c)).decode()


def enable(sctp, get_remote_init, on_up=None):
    """get_remote_init() is called when DTLS is up; None falls back to the wire handshake."""
    sctp._snap_out = sctp._outbound_streams_count
    wire_init = sctp._init

    async def _init(self):
        r = get_remote_init()
        if r is None:
            return await wire_init()
        self._last_received_tsn = tsn_minus_one(r.initial_tsn)
        self._reconfig_response_seq = tsn_minus_one(r.initial_tsn)
        self._remote_verification_tag = r.initiate_tag
        self._ssthresh = r.advertised_rwnd
        self._get_extensions(r.params)
        self._inbound_streams_count = min(r.outbound_streams, self._inbound_streams_max)
        self._outbound_streams_count = min(self._outbound_streams_count, r.inbound_streams)
        self._set_association_state(State.ESTABLISHED)
        if on_up:
            on_up()

    sctp._init = types.MethodType(_init, sctp)


def inject(sdp, sctp):
    line = "a=sctp-init:" + local_init_b64(sctp)
    out, n = re.subn(r"(?m)^(a=sctp-port:\d+)\r?$", lambda m: m.group(1) + "\r\n" + line + "\r", sdp, count=1)
    if not n:
        raise ValueError("no a=sctp-port in sdp")
    return out
