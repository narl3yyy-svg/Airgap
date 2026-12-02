# Design note: groups that don't depend on their owner

Status: **proposal** (review item 10). Nothing built.

## How groups work today (checked in `core/messaging/groups.py`)

- A group is a member list kept by its creator, the **owner**. There's no
  group server and no group key. Everything travels over the normal pairwise
  sessions.
- The author signs each message (Ed25519 over group id, message id, author,
  text and time). It goes to the owner and to every member who is the
  author's contact.
- **Only the owner forwards.** `_handle_group_text` accepts a message
  relayed by anyone other than its author only if the relay is the owner. The
  owner then queues it for every other member.
- Recipients drop duplicates by message id.
- **The member list (`GROUP_UPDATE`) is versioned but not signed.** A
  correction to the review list: it's accepted because it arrives over the
  owner's own authenticated session (`incoming["owner"] == link.hash_id`), not
  because it carries a signature. So nobody but the owner can pass a member
  list on.

The consequences, as the review says:

1. **Offline owner = cut-off members.** Two members who aren't each other's
   contacts can't reach each other while the owner is offline.
2. **The owner sees metadata.** It sees who writes, when, and how much (it
   relays every message). It can't change the content, which is signed by the
   author.
3. A member list change needs the owner online to reach each member.

## Proposal: both, in two steps

### Step 1: any member forwards (the main fix)

- **Signed member lists.** `GROUP_UPDATE` carries the owner's Ed25519
  signature over a canonical encoding of `{id, name, owner, members, version,
  admins}`.
  - Any member can then pass the latest list on, and a receiver checks the
    signature against the owner's key. That key is pinned at the first list
    you accepted, or is your contact's key.
  - The version rule stays: a higher version wins, an equal or lower one is
    ignored.
- **Forwarding by any member.**
  - A member who receives a group message they haven't seen forwards it to
    the members they have as contacts and that the message hasn't reached yet.
  - Dedup by message id already exists. A "seen by" set travels with the
    message (bounded, ≤ 32 hashes) so the flood stays small.
  - A relay must itself be a current member. The author's signature already
    stops forgery: the pentest's "member who isn't the owner can't relay" check
    becomes "anyone can relay, nobody can forge".
- **Who still sees metadata:** anyone who relays a message to someone sees
  that it exists. With any-member forwarding that's spread across members
  instead of concentrated in the owner. Content stays end-to-end between
  pairwise sessions, as now.
- **Loops and storms:**
  - A message is forwarded at most once per device.
  - Messages older than 7 days aren't forwarded.
  - A per-group budget caps forwards per minute.

### Step 2: admins and ownership hand-off

- `admins`: up to 4 members (the owner included) whose signed list changes
  are accepted. Any admin can add or remove members. Ties at the same version
  are broken by the signer's hash.
- **Handing the group over:**
  - The owner signs a list that names a new owner. It's accepted like any
    owner-signed list, and the new owner signs from the next version on.
  - If the owner is gone for good (lost phone, no backup), an admin can
    claim the group after 30 days without an owner-signed update. That claim
    is a signed list with `"claimed": true`, shown to everyone as "X took over
    the group".

## Migration of existing groups

- A group whose current list is unsigned (made before this change) keeps
  working as now, owner-forwarded only.
- When the owner's app updates, it re-sends its groups' lists **signed**, at
  version + 1. Members on the new version switch the group to any-member
  forwarding once they hold a signed list.
- Members on an old version keep getting messages from the owner (still
  forwarding) and from contacts. They just don't forward themselves.
- Nothing is lost: the wire format stays the same, with new optional fields
  (`sig`, `admins`, `seen`).

## Cost

- **Code:** `groups.py` (+~200 lines: canonical encoding, signature check,
  forwarding with a seen-set, admin handling), its tests, and pentest cases
  (forged signed list, version rollback, forward storms).
- **UI:** an admin badge, "Make admin", "Hand over the group", and the
  "took over" notice.
- **Traffic:** at most one extra copy of each message per member. Groups are
  ≤ 32 members.
