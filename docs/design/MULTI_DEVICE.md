# Design note: one contact identity on several devices

Status: **proposal** (review item 11). Nothing built.

## Can one identity be used on more than one device today?

**No.** An identity is one Ed25519 + ML-DSA-65 key pair per device. A backup can
move it to another device (`core/backup.py`), but running it on two at once
breaks:
- Contacts keep one session per identity hash. Two devices with the same
  identity replace each other's session over and over ("keep pushing each
  other off the network", in `backup.py`'s own words).
- Messages, files and calls go to whichever device holds the session at that
  moment. Chat history isn't shared.

## Two ways to do it

| | **Linked devices under a primary key** | **One shared identity** |
|---|---|---|
| Keys | Each device has its own key pair. The **primary** (the phone) signs a "device certificate" for each linked device. | The same keys copied to every device. |
| Contacts see | One contact with several devices; each device is verified through the primary's signature. | One contact; can't tell devices apart. |
| Sessions | One session per device, so contacts send to each of your devices. | Sessions would collide, unless the handshake adds a device id, which makes it the left column anyway. |
| A lost laptop | The primary revokes that device's certificate; contacts stop sending to it. | Every device's key is compromised: new identity, re-verify everyone. |
| Safety numbers | Unchanged: they cover the **primary** key. A new linked device doesn't change them. | Unchanged. |
| Recommendation | **Yes** | No: a single stolen device compromises all of them, and there's no revocation |

## Proposal: linked devices

- **Pairing a second device.** On the phone: *Settings → Linked devices → Link
  a device*. It shows a one-time QR code, like contact pairing. The laptop
  scans it (or opens the link) and both connect over the existing handshake.
  The phone then:
  - signs a **device certificate**: `{primary hash, device public keys
    (Ed25519 + ML-DSA), device name, created, serial}`, signed with both
    primary keys;
  - sends the laptop its contacts (their pinned keys and verification state),
    groups, synced folders and settings, over the session.
- **The handshake.** A linked device presents its own keys **plus** its
  certificate.
  - A contact checks the certificate against the primary key it has pinned
    and verified, then binds the session to (primary hash, device id).
  - `links` become per device; a contact's chat stays one chat.
  - An old contact without support simply sees "unknown key" from the laptop:
    the link fails closed. The phone keeps working for them as today.
- **Sending.** Messages go to every device of a contact that's reachable, and
  to your own other devices: a sent copy.
  - Delivery receipts are per device. "Delivered" means at least one.
  - Files go to the device you're chatting from. The others see a "received
    on Laptop" stub and can fetch it from there later (an ordinary transfer
    between your own devices).
- **History sync between your devices.**
  - Each message has a stable id already, and receipts already carry it.
  - Devices swap missing message ids on link-up, limited to *Keep messages*.
    The device-to-device session carries them, so it's end-to-end too.
  - Edits are rare (delete only), so a delete is a tombstone that syncs the
    same way.
- **Calls** ring on all linked devices. The first to answer takes it; the
  others get "answered on Phone".
- **Revoking.** *Linked devices → Remove*. The primary signs a revocation
  (serial number) and sends it to every contact on their next link-up.
  Contacts drop the device's sessions and refuse its certificate. A device
  that's been offline for 90 days must be re-linked (the certificate
  expires).
- **Safety numbers** stay those of the primary key. *Contact info* lists a
  contact's linked devices with their names. A new device of a contact shows
  in their chat: "X linked a new device: Laptop".

## What changes in the handshake

- **Optional new fields:** `device_cert` (the certificate) and `device_id`.
  `HANDSHAKE_VERSION` stays; old peers ignore the fields.
- **The identity check:** today it binds `hash_id ↔ public key`. It becomes
  "the key is the pinned primary key, or a device key with a valid,
  unrevoked certificate from it".
- **Replay and freshness checks** are unchanged.

## Cost

This is the biggest of the proposals:
- `links.py`, `connect.py`, `pairing.py` and the transfer engine change, plus
  a sync protocol for history and settings, and new UI.
- Group membership is per identity, so groups follow automatically.
- A realistic estimate is several releases. Steps 1 and 2 of the groups note
  should come first: any-member forwarding makes multi-device groups simple.
