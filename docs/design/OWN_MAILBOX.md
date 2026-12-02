# Design note: a mailbox on your own always-on device

Status: **proposal** (review item 12). Nothing built.

## The problem

Airgap only delivers while both people are online. Messages wait in the
sender's outbox and go out when the contact is reachable. Two phones that are
rarely online at the same time wait a long time.

## The idea

An **opt-in** mailbox on a device **you** own and leave on: a home PC, or a
Raspberry Pi running Airgap headless (`airgap web --headless`, no UI). It holds
**sealed messages it can't read** until the recipient fetches them.

- **Paired like a contact,** with QR or link, in person. It's a special contact
  of kind `mailbox`, verified by safety number like anyone else. It never shows
  in the chat list.
- **Off by default, removable at any time.** *Settings → Mailbox → Use my Pi
  as a mailbox* / *Stop using it*. Stopping deletes everything it holds.
- **Nobody else's mailbox.** You only ever use your own. Your contact's
  messages to you are dropped in *your* mailbox, if your contact card says
  you have one and your contact's app allows mailboxes.

## How it works

1. When you set it up, your phone publishes "my mailbox is M" to your contacts,
   inside the sessions. That includes M's onion address and its key, signed by
   you.
2. Alice writes to Bob, who's offline. Alice's app seals the message to
   **Bob** with a one-time sealed box: an X25519 + ML-KEM key from Bob that he
   rotates and Alice cached, with Bob's identity key as a fallback. It's signed
   by Alice. Alice's app then hands the sealed blob to Bob's mailbox M over an
   ordinary authenticated session (Alice ↔ M), which M accepts because Bob
   listed Alice as allowed.
3. M stores the blob. M sees: who dropped something, for whom (it only serves
   Bob), the size and the time. **Not** the content, not the type of message,
   not file names.
4. Bob comes online, connects to M (his own device), fetches and deletes. His
   app opens the blob, checks Alice's signature, and handles it as if Alice had
   sent it directly, receipts included. The receipt goes back the same way if
   Alice is offline.

## Limits

- **Texts, receipts and small files only** (≤ 16 MB each, ≤ 1 GB per mailbox,
  kept ≤ 30 days). Big files and calls still need both online.
- **Forward secrecy** is weaker than a live session: a message is sealed to a
  pre-published one-time key. Keys rotate weekly and are deleted once used,
  so a later key compromise can't open old blobs that were already fetched.
- If M is offline too, nothing changes from today.

## How it differs from the hub/relay removed in 0.13.0

| | Removed internet relay (≤ 0.12) | Own mailbox (proposal) |
|---|---|---|
| Who runs it | Whoever deployed the server; one relay for many users | **You**, on your own hardware, for yourself only |
| What it carried | Live sessions of every pair using it (store-and-forward and rendezvous) | Only sealed messages addressed to its owner, from contacts the owner allowed |
| What it saw | IPs, timing and volume of all pairs, who talks to whom | Who wrote to its owner and when (the owner can see that anyway) |
| Trust | An access key shared with everyone using it | Paired and verified like a contact; you can turn it off |
| Reachability | A public server with an open port | Like any Airgap device: Tor onion + direct paths, no port forwarding |
| Failure | Everyone using it was affected | Only its owner falls back to today's behaviour |

The "no third-party servers" promise holds. The only thing in the middle is
a device you own, it can't read what it stores, and you can switch it off.

## Cost

- **Code:** a `mailbox` contact kind, a sealed-box format (ML-KEM + X25519 +
  Ed25519, the same primitives as the handshake), drop / fetch / delete
  messages, quota and expiry, and a headless mode for the Pi. Also a
  published one-time key list per user.
- **Tests and pentest:** a malicious sender filling the mailbox, replayed
  blobs, a mailbox that lies about what it holds, a compromised mailbox (it
  learns timing, never content).
