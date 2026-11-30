"""SNMPv1 / SNMPv2c trap and inform decoding: pure functions of bytes.

Kept apart from ``netcontrol.routes.snmp`` (which re-exports them) so the
trap receiver's decode process (``netcontrol.executors``, used by
``netcontrol.routes.metrics_engine`` when a burst is over the loop's decode
budget) imports only pyasn1 and pysnmp's protocol modules, not the web app.
"""

from __future__ import annotations

SNMP_TRAP_OID = "1.3.6.1.6.3.1.1.4.1.0"  # snmpTrapOID.0
_SNMP_GENERIC_TRAPS = "1.3.6.1.6.3.1.1.5"  # snmpTraps (coldStart = .1)


def decode_snmp_trap(data: bytes) -> dict | None:
    """Decode an SNMPv1 or SNMPv2c trap datagram, or an SNMPv2c
    InformRequest, with pysnmp's BER codec.

    Returns ``{"version": "v1" | "v2c", "community", "trap_oid",
    "agent_address", "varbinds": [(oid, text)], "pdu": "trap" | "inform",
    "request_id"}``. A v1 trap's OID is formed as RFC 3584 does:
    ``enterprise.0.specific`` for an enterprise-specific trap,
    ``snmpTraps.(generic + 1)`` otherwise; the agent address is set only on
    v1, the request id only on v2c (0 on v1). An inform is decoded as a
    trap is; the sender waits for the Response ``snmp_inform_response``
    builds. None for anything else: SNMPv3 (its PDU needs the user's keys),
    a PDU that is not a trap or inform, bytes that are not valid BER, or
    pysnmp not installed.
    """
    try:
        from pyasn1.codec.ber import decoder as ber_decoder
        from pysnmp.proto import api as snmp_api
    except ImportError:
        return None
    try:
        version = int(snmp_api.decodeMessageVersion(data))
        proto = snmp_api.PROTOCOL_MODULES.get(version)
        if proto is None:
            return None
        message, _rest = ber_decoder.decode(data, asn1Spec=proto.Message())
        pdu = proto.apiMessage.get_pdu(message)
        trap_pdu = proto.TrapPDU() if version == snmp_api.SNMP_VERSION_1 else proto.SNMPv2TrapPDU()
        inform = version != snmp_api.SNMP_VERSION_1 and pdu.isSameTypeWith(proto.InformRequestPDU())
        if not inform and not pdu.isSameTypeWith(trap_pdu):
            return None
        community = bytes(proto.apiMessage.get_community(message).asOctets()).decode("utf-8", "replace")
        varbinds = [(oid.prettyPrint(), value.prettyPrint()) for oid, value in proto.apiTrapPDU.get_varbinds(pdu)]
        if version == snmp_api.SNMP_VERSION_1:
            generic = int(proto.apiTrapPDU.get_generic_trap(pdu))
            enterprise = proto.apiTrapPDU.get_enterprise(pdu).prettyPrint()
            trap_oid = (
                f"{enterprise}.0.{int(proto.apiTrapPDU.get_specific_trap(pdu))}"
                if generic == 6
                else f"{_SNMP_GENERIC_TRAPS}.{generic + 1}"
            )
            agent_address = proto.apiTrapPDU.get_agent_address(pdu).prettyPrint()
        else:
            trap_oid = next((value for oid, value in varbinds if oid == SNMP_TRAP_OID), "")
            agent_address = ""
        request_id = 0 if version == snmp_api.SNMP_VERSION_1 else int(proto.apiPDU.get_request_id(pdu))
    except Exception:  # noqa: BLE001 - untrusted network input: anything malformed is "not a trap"
        return None
    return {
        "version": "v1" if version == snmp_api.SNMP_VERSION_1 else "v2c",
        "community": community,
        "trap_oid": trap_oid,
        "agent_address": agent_address,
        "varbinds": varbinds,
        "pdu": "inform" if inform else "trap",
        "request_id": request_id,
    }


def snmp_inform_response(data: bytes) -> bytes | None:
    """The Response PDU that acknowledges an SNMPv2c InformRequest datagram:
    the same version, community, request id and varbinds, error-status 0
    (RFC 3416 4.2.7). None when ``data`` is not a v2c inform."""
    try:
        from pyasn1.codec.ber import decoder as ber_decoder, encoder as ber_encoder
        from pysnmp.proto import api as snmp_api
    except ImportError:
        return None
    try:
        if int(snmp_api.decodeMessageVersion(data)) != snmp_api.SNMP_VERSION_2C:
            return None
        proto = snmp_api.PROTOCOL_MODULES[snmp_api.SNMP_VERSION_2C]
        message, _rest = ber_decoder.decode(data, asn1Spec=proto.Message())
        pdu = proto.apiMessage.get_pdu(message)
        if not pdu.isSameTypeWith(proto.InformRequestPDU()):
            return None
        response = proto.apiMessage.get_response(message)
        proto.apiPDU.set_varbinds(proto.apiMessage.get_pdu(response), proto.apiPDU.get_varbinds(pdu))
        return bytes(ber_encoder.encode(response))
    except Exception:  # noqa: BLE001 - untrusted network input: anything malformed gets no answer
        return None


def decode_trap_batch(datagrams: list[bytes]) -> list[tuple[dict | None, bytes | None]]:
    """``(decode_snmp_trap(data), Response or None)`` for each datagram, in
    order: what the receiver does inline, as one call for the decode
    process. The Response is built only for a decoded inform."""
    out: list[tuple[dict | None, bytes | None]] = []
    for data in datagrams:
        trap = decode_snmp_trap(data)
        response = snmp_inform_response(data) if trap is not None and trap.get("pdu") == "inform" else None
        out.append((trap, response))
    return out
