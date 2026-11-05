# Meshtastic shell bridge: authentication evidence and limits

This audit concerns upstream firmware **2.7.26.54e0d8d** and Python
**meshtastic 2.7.11**. It is source and synthetic validation, not evidence that
either physical radio is running this source or that an RF round trip succeeded.
The installation/discovery report must establish the actual connected device,
versions, local node, exclusive serial owner, enrollment, and execution boundary.
No firmware upgrade or radio configuration change is required by this document.

Audited immutable source revisions:

- Firmware: [`54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb`](https://github.com/meshtastic/firmware/tree/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb), tag `v2.7.26.54e0d8d`.
- Python API: [`19d066970e652a5a72a18718149b638e3473a6eb`](https://github.com/meshtastic/python/tree/19d066970e652a5a72a18718149b638e3473a6eb), tag `2.7.11`.

## Trust chain

The physically attached USB radio, its firmware, and the local radio-owning
process are trusted endpoints. Authentication here is **firmware-verified**,
not hardware-backed. A compromised radio, its private key, the daemon account,
or the host invalidates this trust boundary. The sandbox must prevent the
remote command from reaching those resources.

On physical reception, firmware allocates a zeroed MeshPacket, copies the RF
header fields, and marks the payload encrypted. The RF header contains neither
`pki_encrypted` nor `public_key`, so a sender cannot simply assert those host API
fields over RF. See [RadioLibInterface.cpp, lines 591–613](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/RadioLibInterface.cpp#L591)
and [the RF header definition](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/RadioInterface.h#L34).

For a unicast packet addressed to the local radio, `perhapsDecode()` attempts
Curve25519-derived AES-CCM using the sender public key in the radio's NodeDB.
`decryptCurve25519()` returns the CCM authentication result. Only after that
succeeds and the decrypted protobuf parses does the router set
`pki_encrypted = true`, copy the 32-byte sender key into **that packet's**
`public_key`, and publish the decoded payload. These operations happen in the
same synchronous decoding path under `cryptLock`.
See [Router.cpp, lines 424–474](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/Router.cpp#L424)
and [CryptoEngine.cpp, lines 128–153](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/CryptoEngine.cpp#L128).

The USB/phone API copies the complete packet into `FromRadio.packet`.
Python converts it to a dictionary while retaining the original protobuf at
`packet["raw"]`; the dictionary's `publicKey` is base64, while
`packet["raw"].public_key` is bytes. Authorization uses the original protobuf
fields and the packet-associated key, never a subsequent host NodeDB lookup.
See [PhoneAPI.cpp, lines 594–601](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/PhoneAPI.cpp#L594)
and [Python mesh_interface.py, lines 1566–1571](https://github.com/meshtastic/python/blob/19d066970e652a5a72a18718149b638e3473a6eb/meshtastic/mesh_interface.py#L1566).

The firmware rejects RF NodeInfo updates that replace or clear an established
public key. However, local contact operations, node removal, and relearning can
change NodeDB state. Using the packet's copied authentication key avoids a
later lookup against that mutable state. This audit does not claim that an
arbitrary future firmware's NodeDB behavior is equivalent.
See [NodeDB.cpp, lines 1872–1883](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/NodeDB.cpp#L1872).

## Receive and enrollment contract

Every reserved `!sh` message, including malformed and rejected messages, must
be consumed before agent routing. Successful authorization additionally needs:

1. The audited firmware, accessed through the existing serial owner.
2. A decoded `TEXT_MESSAGE_APP` raw protobuf and valid UTF-8 command.
3. `pki_encrypted is True` and an exact, nonempty 32-byte packet key match with
   the locally enrolled public key.
4. The enrolled sender node and the expected local destination node. A matching
   name, node ID, or shared channel key alone never grants access.
5. Physical LoRa receive metadata, no indicated MQTT route, and a valid nonzero
   packet ID. Timestamp checks have only the limited meaning described below.
6. A functioning isolation boundary and locally enabled configuration before
   any arbitrary shell execution.

The Python firmware version path is **`iface.metadata.firmware_version`**.
`iface.metadata` is the `DeviceMetadata` protobuf received as `FromRadio.metadata`,
not `myInfo` or `localConfig`. Missing metadata must fail closed.
See [Python mesh_interface.py, lines 1339–1341](https://github.com/meshtastic/python/blob/19d066970e652a5a72a18718149b638e3473a6eb/meshtastic/mesh_interface.py#L1339).

A public key read from the local NodeDB is an **enrollment candidate**. It is
not independent proof of ownership of DDM1. The operator must obtain the
portable radio's public key through their direct USB/Bluetooth connection,
compare the complete public key or its SHA-256 fingerprint, then invoke the
local enrollment command with that expected value. Public keys/fingerprints
may be displayed; private keys and channel secrets must not be displayed.
Key changes require explicit local re-enrollment; incoming RF updates never
change the pin. A pin establishes which key is authorized, not whether that
key was ever cloned or compromised.

## Replies fail closed

Python 2.7.11 `sendText()` does not expose PKI arguments. Use `sendData()` with
UTF-8 payload, `TEXT_MESSAGE_APP`, the authenticated requester as destination,
`pkiEncrypted=True`, and `publicKey=pinned_key_bytes`. Set `wantAck=False`
for no reliability retry request, and do not retry ambiguous API failures.
See [sendText](https://github.com/meshtastic/python/blob/19d066970e652a5a72a18718149b638e3473a6eb/meshtastic/mesh_interface.py#L412)
and [sendData](https://github.com/meshtastic/python/blob/19d066970e652a5a72a18718149b638e3473a6eb/meshtastic/mesh_interface.py#L507).

Firmware checks that an explicitly supplied nonzero public key matches the
destination key currently in NodeDB. It returns a routing error on mismatch,
missing destination key, or inability to satisfy explicit PKI. It does not
silently downgrade that explicit request to shared-channel encryption.
See [Router.cpp, lines 657–699](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/Router.cpp#L657).
An API return means submitted to the local interface, not confirmed RF delivery.

`wantAck=False` does not promise zero retransmissions inside firmware. With a
known next hop and positive hop limit, `NextHopRouter` can schedule the initial
transmission plus one additional attempt (`NUM_INTERMEDIATE_RETX=2`, including
the original attempt), with the last attempt falling back to flooding. The
bridge does not add application retries. A zero hop limit avoids this particular
next-hop retry path but also restricts routing and is not a substitute for RF
validation. See [NextHopRouter.cpp, lines 20–34](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/NextHopRouter.cpp#L20),
[retry limits](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/NextHopRouter.h#L90),
and [last-attempt handling](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/NextHopRouter.cpp#L294).

The physical limit is 255 bytes including the 16-byte RF header and 12-byte PKI
overhead. Firmware adds the optional Data `bitfield`, even when its value is
zero. Validate `Data.ByteSize() + 16 + 12 <= 255` with that field present and
all actual fields included. UTF-8 labels count toward the text payload.
See [constants](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/RadioInterface.h#L20)
and [firmware encoding](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/Router.cpp#L587).

Synthetic protobuf sizing with Python 2.7.11 confirmed that a 200-byte text
payload consumes 235 bytes on air; 220 consumes 255; 221 exceeds the limit.
These examples include `bitfield=0`, no nonzero `reply_id`, and no other Data
fields. A nonzero fixed32 `reply_id` adds five bytes. The implementation uses
the more conservative 180-byte text limit, including labels, and checks the
encoded size again before submission.

## RF path and replay limits

Explicit PKI is not an instruction to disable MQTT publication. When MQTT is
enabled, the firmware's outgoing router calls `MQTT::onSend()` before handing
the same encrypted packet to the radio interface. MQTT publication requires
at least one channel with uplink enabled; PKI packets then bypass the selected
channel's own uplink setting and use the `PKI` topic. The outgoing radio
submission still occurs and does not depend on an MQTT acknowledgment, but
queue, duty-cycle, and radio failures remain possible. See [Router.cpp, lines
379–395](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/Router.cpp#L379)
and [MQTT.cpp, lines 766–800](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mqtt/MQTT.cpp#L766).

Preserving an existing MQTT proxy can therefore preserve a parallel forwarding
path. If `mqtt.encryption_enabled` is true, the protobuf MQTT publication uses
the encrypted packet. If false, it publishes the available decoded packet,
which can expose shell output or incoming commands to the MQTT broker.
Where compiled, `mqtt.json_enabled` can additionally publish decoded JSON.
The standard T114 build does not set `NRF52_USE_JSON`, so that JSON branch is
normally excluded, but a custom firmware build must not be assumed equivalent.
The "OK to MQTT" bit does not suppress locally originated MQTT publication.
See [MQTT.cpp, lines 780–840](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mqtt/MQTT.cpp#L780)
and [T114 build definition](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/variants/nrf52840/heltec_mesh_node_t114/platformio.ini).
Client-proxy mode forwards these publications over the local API for a host
client to publish; it does not itself mean MQTT is disabled. See [MQTT.cpp,
lines 487–527](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mqtt/MQTT.cpp#L487).

Check these nonsecret settings before enabling execution. Do not describe the
bridge as RF-exclusive merely because replies are PKI DMs. If existing
configuration permits plaintext/JSON forwarding, keep execution disabled until
an explicitly authorized, narrowly scoped correction protects the bridge's
commands and output; do not silently change unrelated channel settings.

Firmware sets `transport_mechanism=TRANSPORT_LORA` (enum value 1) when physical
radio reception is delivered to the router. MQTT reception sets
`TRANSPORT_MQTT` and `via_mqtt=true`. These fields are available in Python 2.7.11.
See [RadioInterface.cpp, lines 960–964](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/RadioInterface.cpp#L960)
and [MQTT.cpp, lines 115–128](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mqtt/MQTT.cpp#L115).

Requiring LoRa transport and rejecting `via_mqtt` establishes physical local
reception and excludes known MQTT delivery. It does not cryptographically prove
that a malicious intermediary never tunneled a packet earlier: `via_mqtt` is
an unauthenticated RF-header bit. Real RF validation must use the portable
radio with its phone/iPad internet disconnected and establish that the local
path has no MQTT forwarding dependency. Do not change existing radio/channel
settings merely to claim this proof; document any unresolved routing evidence.

`rx_time` is the local radio's **arrival** time. It is not an authenticated
sender timestamp. Freshness checks can reject delayed serial/host delivery,
but an old valid RF ciphertext replayed now receives a fresh arrival time.
See [Router.cpp, lines 726–730](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/Router.cpp#L726).
Firmware's bounded RAM packet history records sender/packet ID and is not a
persistent anti-replay database. See [PacketHistory.cpp](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/PacketHistory.cpp#L40).

The host ledger suppresses previously recorded requests across daemon restarts.
Keeping tombstones until capacity is exhausted, then refusing new requests,
avoids quietly reopening the replay window through automatic eviction. Deleting
that ledger reopens previously seen IDs. Packet-ID collisions can also suppress
a legitimate new request. A valid old ciphertext never recorded by this bridge
cannot be distinguished from first delivery using the ordinary `!sh command`
syntax. There is **no claim of cryptographic replay protection or exactly-once
execution**. Stronger freshness would need an additional authenticated nonce or
challenge protocol, which changes the user interaction.

Write the acceptance record durably before launching work. After an unclean
restart, accepted/running requests have an uncertain outcome and must not run
again automatically. Pagination is keyed by authenticated identity and request
ID; duplicate pagination packets must not advance its cursor twice. Pagination
never launches the original command again.

## Relevant upstream advisories

| Advisory | Published scope and relevance |
| --- | --- |
| [GHSA-377p-prwp-4hwf / CVE-2025-53627](https://github.com/meshtastic/firmware/security/advisories/GHSA-377p-prwp-4hwf) | Legacy/channel-encrypted DMs could be mistaken for PKI; affected below 2.7.15, patched in 2.7.15. The bridge independently requires the firmware PKI flag and pinned packet key. |
| [GHSA-95pq-gj5v-4fg2](https://github.com/meshtastic/firmware/security/advisories/GHSA-95pq-gj5v-4fg2) | Crafted NodeInfo could clear then replace a cached key; affected below 2.6.3, patched in 2.6.3. Enrollment still requires independent comparison. |
| [GHSA-gq7v-jr8c-mfr7](https://github.com/meshtastic/firmware/security/advisories/GHSA-gq7v-jr8c-mfr7) | Vendor-cloned or weakly generated key pairs can permit impersonation/decryption. Mitigations began in 2.6.11. Verify portable firmware and key provenance; pinning does not repair a compromised key. No automatic reset or regeneration is authorized here. |
| [GHSA-45vg-3f35-7ch2](https://github.com/meshtastic/firmware/security/advisories/GHSA-45vg-3f35-7ch2) | Spoofed amateur-radio mode could downgrade peer handling; advisory lists affected below 2.6.2 and no patched version. Explicit PKI replies fail closed if the firmware cannot encrypt. |
| [GHSA-7ph5-2mjv-69h8](https://github.com/meshtastic/firmware/security/advisories/GHSA-7ph5-2mjv-69h8) | Malformed UTF-8 NodeInfo can disrupt client synchronization. Advisory lists affected through 2.7.22.96dd647 and patched version N/A, with subsequent sanitization described. Preserve error isolation/reconnection; do not infer a precise fixed version from that advisory. |

Advisory descriptions and affected versions are upstream statements checked
during this audit. They are not proof that every possible firmware/API
vulnerability has been found or that either installed radio's keys are secure.
