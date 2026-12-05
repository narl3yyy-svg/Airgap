# Airgap Release Notes

## v0.20.6 (2026-12-05)

### Screen sharing at your screen's full frame rate on Linux
- **Twice the frames on KDE Plasma and GNOME (Wayland).** Measured on a
  60 Hz screen sharing a game: Airgap's window ran as an X11 window there,
  and the system could hand it only about 33 frames a second of the screen;
  as a native Wayland window it gets 57, nearly every frame the screen
  shows. Airgap now opens as a Wayland window on those desktops.
- **What changes:** minimizing Airgap leaves it on the taskbar there, like
  other apps (the desktop doesn't tell a Wayland window it was minimized).
  Closing the window still puts Airgap in the tray. To have the X11 window
  back (minimizing to the tray), start Airgap with `AIRGAP_X11=1`.
- A screen share can send at most as many frames as the screen shows:
  60 a second on a 60 Hz monitor, even if a game draws more.

## v0.20.5 (2026-12-05)

### Incoming calls ring on a computer
- **You hear and see a call coming in.** On a computer an incoming call
  made no sound, and with Airgap in the tray nothing showed. Now it rings
  (a soft chime, for as long as the call rings), the Airgap window comes up
  without taking the keyboard from what you're doing and flashes on the
  taskbar, and a notification says who is calling. All of it stops once
  you answer, decline, or the caller gives up. Phones ring as before, with
  your ringtone.

### Screen sharing
- **A busy computer shares more smoothly.** When the video encoder can't
  keep up (the processor limits it, twice in a row), the share moves from
  VP9 to VP8, which needs far less processing for the same picture.
- **Where a share loses smoothness is now in the log.** While a screen is
  shared, Airgap writes a line every few seconds with the frames captured,
  encoded and shown, the resolution, the bitrate, losses, and what limits
  the encoder. That shows whether the capture, the processor, the
  connection or the receiving device holds the frame rate back.

## v0.20.4 (2026-12-04)

### Smooth screen sharing, up to 120 frames a second
- **A game or a video on a shared screen plays smoothly.** Screen sharing
  was held to 15 frames a second at 2 Mbit/s and tuned for sharp text:
  anything moving looked like a slide show on the other side. It is now
  smooth first: up to 1080p at up to 120 frames a second.
- **It follows the connection.** Up to 30 Mbit/s on the same Wi-Fi, LAN or
  VPN, up to 8 Mbit/s over the internet; and while you share, every two
  seconds the frame rate follows what the connection measurably carries
  (WebRTC's own estimate), so each frame keeps enough detail: a busy Wi-Fi
  gets fewer frames, not a blurrier picture. Moving to the same Wi-Fi during
  a call raises the ceiling by itself.
- **Slow connections keep text sharp.** Where a connection is too slow for
  motion, the screen goes as sharp text at up to 15 frames a second, as
  before. Over a serial line fast enough for video, its own plan applies.
- In our tests, Airgap's relay carried about 13 Mbit/s each way for about
  a quarter of one CPU core, with no loss. How many frames reach the other
  side also depends on how fast your computer captures the screen, and it
  shows at most its own screen's refresh rate.

## v0.20.3 (2026-12-04)

(There is no 0.20.2: it was tagged but never published.)

### Updates install on Linux again
- **"The update wasn't installed (no permission given)" without ever
  asking for your password.** On a Wayland desktop (KDE Plasma, GNOME)
  Airgap starts itself once more as an X11 window, and the way it did that
  started the new copy with "no new privileges" set: a process like that can
  never open the system's password prompt, so the installer was refused
  at once. Airgap now restarts itself as an ordinary process (also after an
  update and when a newer version is opened), and the password prompt
  comes up as it should.
- **This one update needs installing by hand** (the copy you run now still
  has the problem): `./install.sh`, or
  `sudo apt install ./Airgap-0.20.3-linux-amd64.deb`. Updates after it
  install from inside Airgap again.

## v0.20.1 (2026-12-04)

### Voice over a radio, out in the field
- **Lost voice packets come back.** The listening side now tells the
  talking side, once a second, how many voice packets arrived; the report
  rides inside packets that go back anyway, so it costs nothing on the air.
  When more than 8 % go missing (the edge of range, a hill or building in
  the way, interference), each voice packet also carries a spare copy of the
  one before, and a lost packet is recovered from the next one instead of
  being heard as a gap. In our tests on a simulated radio at the edge of its
  range, the voice lost went from about 23 % to about 9 %. A clean link
  carries no spares: calls on it are as quick as before.
- **Spares never make the voice lag behind for long.** The report also says
  how long the voice queued on the way; if the spares make it queue (a radio
  that spends time on every packet), they back off by themselves. On a
  lossy link they still cost some delay (about 0.15 s in our edge-of-range
  test): a clear voice comes first there.

### A lossy link no longer stalls
- **A damaged packet no longer holds up the ones behind it.** When the air
  lost part of a packet, the receiver could take what was left for the
  start of a long packet and wait for hundreds of bytes before giving up,
  seconds on a quiet line, while every packet that arrived meanwhile
  (answers included) waited behind it. It now goes on at once with the next
  whole packet that has a good checksum.
- **A lost answer costs less.** An answer the sender evidently missed (it
  sends the same thing again) is sent twice, a moment apart. The wait for
  an answer no longer keeps growing after a few misses in a row, and before
  any answer was ever timed it is at most about 2 seconds instead of 6. In
  our tests, a short message over a link that lost a third of its packets
  could take a minute; now a few seconds at most.

### Settings → Serial, redesigned
- **One switch** turns the serial device on or off, with what it does
  right under it.
- **Live status**: whether a contact is connected over it, what the line
  carries each way right now, the share of packets that get across, and
  when the other side was last heard.
- **Each contact, at a glance**: over the radio, on Wi-Fi or mobile data
  (serial off on their side), waiting (both on, not in range yet), or still
  checking. The counters moved to *Line details*.

### Under the hood
- The radio simulator (`scripts/radio_sim.py`) models fades (blockage and
  interference, on their own clock), damaged packets and the varying delay
  of mesh radios; the call benchmark runs in an isolated network.
- Both devices need 0.20.1 for spares and reports; with an older contact,
  calls work as before.

## v0.20.0 (2026-12-04)

### Serial: both on → the radio; one off → Wi-Fi or mobile data
- **The rule is new.** Each device now tells its contacts whether its
  *Settings → Serial* is on (inside the encrypted session). When you and a
  contact both have it on, you're connected over the serial device only,
  even with Wi-Fi there. When either of you has it off, Wi-Fi or mobile
  data is used. Before, a device with serial on refused every network
  connection, so one side on and the other off meant no connection at all.
- **Changing the setting moves your sessions at once**, both ways: turn
  serial off and the contact is told over the radio and you meet over the
  network within seconds; turn it on again (both) and you're back on the
  radio. A file that was moving carries on over the new path.
- **No more locking each other out.** A network connection is never
  refused just because serial is on (a contact whose serial is off must be
  able to reach you); it moves to the radio once both have said they're on.
  If the "serial off" message is lost on the air, the contact still gets
  in over the network.
- **Settings → Serial says, for each contact, which way and why**: over the
  radio; has serial off, using Wi-Fi or mobile data; both on, not in radio
  range yet; never connected yet (the first time goes over the network).
- **Both devices need 0.20.0** for "on for one, off for the other" to work:
  0.19.8 and older still refuse network connections while their serial is on.

### Settings no longer undo what you change
- **A checkbox you unticked came back on when you pressed Save.** While
  Settings was open, the app's status refresh (every few seconds) refilled
  the whole form with the last saved values, undoing what you had changed
  but not saved yet. This hit every setting, on the PC and on Android: the
  form is now filled only when Settings opens.

### Save all: one file, one window
- **Saving the photos of an album opens one Save window**, not one per
  photo. On the PC they come as one archive: a `.lode` where Lode is
  installed, a `.zip` elsewhere (Windows, macOS). The photos inside are
  the originals. On Android, nothing changes: you pick a folder once and
  the photos are saved into it.

### No more flicker while sending photos
- **The chat no longer reloads every picture on every progress step.** It
  was rebuilt from scratch each time something changed, so sending six
  photos made the whole chat flicker dozens of times. Now only what changed
  is updated; unchanged bubbles and their pictures stay as they are.

### Under the hood
- The radio code was rewritten around one rule in one place
  (`airgap/core/radio/`: the route, the serial device, beacons, calls),
  instead of the "serial only" check spread over nine files.
- The serial link is split into modules (`airgap/transports/serial_link/`:
  framing, timing, reliable messages, voice, statistics). Its wire format and
  timing are unchanged.

## v0.19.8 (2026-12-04)

### Calls connect on radios that send one way at a time
- **"Call could not connect" on a serial radio.** While a call connects,
  both sides send a connection check every 50 ms. On a radio that sends one
  way at a time with nothing in it that keeps two transmissions apart (many
  LoRa bridges), the two sides' checks destroyed each other on the air and
  the call gave up after 15 seconds, every time. A slow line now carries
  one check a second for each pair of addresses, at moments the two sides
  don't share, and what a call sends besides the voice waits for the gap
  after a packet of the other side. In our tests on a simulated radio of
  that kind, 0.19.7 never connected; 0.19.8 connects, mostly within 7 to
  25 seconds, now and then only after 40. Voice on such a radio is still
  rough (it has nothing that keeps two transmissions apart); on radios that
  take turns by themselves (SiK and the like) and on cables, call quality
  is what it was.
- **Less delay on a radio that gets about 2 KB/s across.** Such a radio
  measured a little over 2 KB/s now and then, and the call then took 60 ms
  voice packets, which arrived 0.6 to 0.7 s late; 120 ms packets arrive
  0.35 to 0.5 s late. The shorter packets now start at 2.2 KB/s.
- **The screen no longer goes stale after a call over the radio.** After
  the first radio call, the app's own status request failed every time:
  the connection line, the ping and the serial figures stopped updating
  until the app was restarted.

### Files over a noisy radio
- **File pieces share turns.** The few packets a piece still missed went
  in a turn of their own, each costing a wait for its answer; they now go
  with the next piece's packets, and the last few go twice.
- **The speed shown isn't "waiting…" between pieces.** Over a radio a file
  moves a whole piece at a time (every 10 to 30 seconds on a slow or noisy
  one); the speed was measured over 8 seconds and read zero in between.
- **The link doesn't slow down for collisions.** Packets lost at the end of
  a short turn were taken for an overfilled radio buffer and the pace was
  cut; on a radio without its own medium access they are mostly collisions
  with the other side's packets. Only a long turn's losses count now (this
  also makes calls connect sooner on such radios). A turn measured over a
  few packets no longer raises the rate either: they arrive in one or two
  of the radio's own packets and make the line look faster than it is.
- In our tests on simulated radios that lose one packet in six, the link
  itself carries file data 15 to 30 % faster. A radio that loses that much
  gets a third of its speed across at best.

### The ping figure
- **A ping of several seconds that never came down.** On a radio only one
  side pings. The other had measured once, while the session was set up
  (seconds), and kept averaging that into the figure it showed. A
  measurement older than 45 seconds is no longer used, and the side that
  doesn't ping shows the other's figure as soon as it arrives.

### Same Wi-Fi, still "Connecting"
- **An address on your own network is tried again after 20 seconds**, not
  5 minutes, when it didn't answer once (a phone that was asleep).
  Before, the two stayed on Tor next to each other for minutes.
- **Check connection reconnects.** An address that answers the check is
  dialed again at once, whatever happened to it before.

### Chat header
- **Only the ping.** "Encrypted · Online" is gone from the top of a chat:
  the green dot says online (grey: offline), everything is encrypted, and
  on a phone the words pushed the ping off the screen.

## v0.19.7 (2026-12-04)

(There is no 0.19.6: it was tagged but never published.)

### Calls over a serial radio are made for what the line carries
- **No video on a serial link that's too slow for it.** Airgap measures
  what your radio or cable really gets across. Video and screen sharing need
  30 KB/s or more (a fast USB serial cable or bridge); under that the call
  is voice only, and the app says so with the measured speed instead of
  showing a black picture. Under 1.1 KB/s there's no call at all, with a
  message saying why.
- **The radio no longer takes over a call by itself.** Before, the radio
  could replace the Wi-Fi or mobile-data session in the middle of a video
  call, and the picture went black. Nothing switches between serial and the
  network by itself any more (see below).
- **Voice now fits a radio that gets 2 KB/s across.** A voice packet took
  ~150 bytes on the line and now takes ~75 to 95: the packet is sealed in a
  short form (10 bytes instead of 38), its header isn't sent in full every
  time, and the slower the line, the longer the voice packets. Nothing is
  sent while nobody talks. In our test on a simulated 2 KB/s radio, 0.19.5
  lost 73 % of the voice packets (a third of what was said never arrived);
  0.19.7 drops none with one person talking and about 4 % when both talk
  at once, and everything said is heard.
- **Lower delay.** Voice goes ahead of everything else, is never written
  into a full line (old voice is dropped, not queued, so a call can't fall
  seconds behind), two people talking share a slow radio evenly, and file
  transfers pause while somebody talks. Measured from mouth to ear: about
  0.13 s on a 57,600 baud cable, 0.25 s on a telemetry radio (SiK), 0.33 s
  on a 19,200 baud cable and 0.4 to 0.55 s on a 2 KB/s radio (most of that
  is the 120 ms voice packets such a line needs).
- **Calls connect about a third faster on a slow radio** (~7 s instead of
  ~11 s at 2 KB/s): the call's setup messages are compressed, and copies of
  the browsers' key exchange no longer fill the line.
- Both devices need 0.19.7 for the smaller packets; with an older version
  on the other side calls work as before.
- Not fixed: a radio that doesn't take turns by itself (a plain LoRa serial
  bridge with no channel access of its own) still can't carry a call. The
  two sides' packets collide. Messages and files work on those as before.

### The serial setting decides: no automatic switching
- **Serial on (*Settings → Serial*): Airgap always uses the serial device**
  to reach your contacts, even when there is Wi-Fi or mobile data. A contact
  that tries over the network is refused.
- **Serial off: Wi-Fi first, mobile data second.** Airgap uses the Wi-Fi/LAN
  when you and the contact share one and the internet otherwise. New: a
  session that runs over the internet moves to the Wi-Fi by itself once you
  are both on the same one (not in the middle of a call; it moves when the
  call is over). When the Wi-Fi goes, it reconnects over mobile data as
  before.
- The automatic failover between the radio and the network is gone: a
  session no longer moves from the internet to the radio when a contact
  comes into range, from the radio to a shared Wi-Fi, or to the radio when
  the Wi-Fi stops answering.
- Both devices need the same choice: one with serial on and one with it off
  don't connect.
- Turning serial on closes the network sessions with your contacts at once.
  Turning it off reconnects over the network, and a file that was moving
  carries on there.
- A contact that has never connected with you can't be recognised on the
  radio yet: pairing and that first connection still happen over the
  network. After that only the serial device is used.

## v0.19.5 (2026-12-03)

### Contacts on the same Wi-Fi connect at once
- **Airgap now finds your contacts on the same Wi-Fi or LAN by itself, in
  under a second**, even when their address has changed (a new Wi-Fi, a
  router that handed out a new address, a phone that roamed). Before, a
  contact at a new address could only be reached over Tor, and not at all
  without internet.
- While a contact isn't connected, Airgap sends a short private signal on
  your network that only your contacts can recognise. Others on the network
  see only that an Airgap device is there, never who. It stops as soon as
  every contact is connected, and never goes out on mobile data.
- A contact connected over Tor or the serial radio moves to the Wi-Fi as
  soon as you're both on it.
- Turn it off in *Settings → Network → Reconnect to contacts on this network
  at once*.

### Faster serial radio connections
- **Connecting over a serial radio takes about a third less time** the
  first time, and **reconnecting takes about half**: the handshake is now
  sent in a compact binary form (~6.6 KB instead of ~9 KB), and once two
  contacts have met, their post-quantum keys aren't sent again (~4.6 KB).
  Same keys, same signatures, same security; older versions still connect
  as before.
- The first beacon goes out within a second of the radio opening, beacons
  wait while the other side is talking, and the radio is checked every
  quarter second.

| Radio (57,600 baud) | Connect before | Connect now | Reconnect now |
|---|---|---|---|
| Cable | 5.9 s | 3.8 s | 1.8 s |
| SiK telemetry radio | 6.6 s | 4.5 s | 2.4 s |
| LoRa | 23 s | 11.6 s | 9.4 s |
| Noisy link | 8.6 s | 6.8 s | 3.9 s |

### Fixes
- A radio handshake whose answer was lost on the air no longer leaves the
  answering side thinking the other one has its keys.

## v0.19.4 (2026-12-03)

### Updates install themselves (Windows, macOS, Linux)
- **The desktop app now updates itself**, like the Android app: when a new
  version is out, a bar at the top offers it (*Update* or *Later*). One
  click downloads it, checks it and installs it, and Airgap opens again as
  the new version.
  - **Windows:** the installer runs by itself, over the installed copy.
  - **macOS:** the new Airgap replaces the old one in Applications. (If
    Airgap can't write there, the new version opens in Finder to drag over.)
  - **Linux:** your system asks for your password, then installs the
    package.
- An update is installed only if it carries the Airgap release signature
  and the file matches it. The app checks both twice: when it downloads the
  file, and again just before it installs it.
- Airgap looks for a new version when it starts and every few hours. Turn
  that off in *Settings → General → Check for updates automatically*.
  *Check for updates* there still works any time.
- *Later* hides the offer of that version for a day.

### The tray icon's number
- **The number now shows when a message arrives in the chat you have open**
  while Airgap is in the tray. Before, you got the notification but no
  number.
- **It goes away when you open Airgap.** It counts notifications that came
  while Airgap wasn't in front of you.

## v0.19.3 (2026-12-03)

### Unread count on the tray icon
- **The tray icon shows how many messages are unread:** a red badge with
  the number (up to "9+") on Windows and Linux, and the number beside the
  menu bar icon on macOS.
- On Windows the taskbar button shows the badge too; the macOS Dock shows
  the count as before.

### Screen sharing on macOS
- **Airgap now asks for permission to see your screen and other apps'
  windows** before your first share, and takes you to the right page in
  System Settings. Before, macOS's own picker skipped that check, and
  without the permission the share showed only Airgap's window, even with
  "entire screen" picked.
- Once you turn Airgap on there, macOS asks to quit and reopen it. After
  that you can share the entire screen or any window.

### Search in the media window
- **Search a chat's photos, videos and files** by name, type ("pdf",
  "video", "photo") or date ("nov 30"). The tab counts follow the search,
  and an empty tab says how many matches the other tab has.
- Escape clears the search first, then closes the window.

## v0.19.2 (2026-12-03)

### Notifications on Windows, macOS and Linux
- **The desktop app now shows the system's own notifications** for new
  messages, group messages, calls, contact requests, files and synced
  folders: Windows' notification center, macOS Notification Center and the
  Linux desktop's notifications.
- They come whenever Airgap isn't in front of you: in the tray, minimized,
  or behind other windows. Before, they came only while the window was
  fully hidden.
- **Clicking one brings Airgap up and opens that chat.**
- A newer message from the same chat replaces the older notification
  instead of piling up.
- macOS asks once whether Airgap may show notifications.

## v0.19.1 (2026-12-03)

### Memory and speed
Measured with a soak test (`scripts/soak_memory.py`): two nodes trading
messages, files, call media and reconnects, round after round.

- **No more pauses while chatting during a call.** Saving the chat history
  (and the list of file transfers) blocked the app for ~30–40 ms each time
  on a desktop, several times that on a phone. Both are now written in the
  background. The same workload ran **1.75× faster**, and the longest pause
  went from 2.6 s to 0.7 s.
- **Half the memory per message** kept in memory (675 → 342 bytes).
- **Memory that only grew:**
  - finished file transfers stayed in memory for good, even after their
    messages expired;
  - the chat history in memory had no limit (the saved one keeps 20,000
    messages);
  - the app page kept every transfer it had seen, one for every file a
    synced folder moved.

  Memory now levels off.

## v0.19.0 (2026-12-02)

### Smoother video calls
Measured with real WebRTC video through Airgap's own call path (two-way 720p,
every frame timed; [the benchmark](https://github.com/narl3yyy-svg/Airgap/blob/main/docs/VIDEO_BENCHMARK.md)).
On an emulated Wi-Fi link (15 ms, 0.5 % loss):

| | 0.18.9 | 0.19.0 |
|---|---|---|
| Delay (median / 95 %) | 263 / 429 ms | **42 / 66 ms** |
| Freezes per 30 s | 48 | **1** |
| Picture | 480×270 | **1280×720** |

- **On the same Wi-Fi or a VPN, call media has its own UDP lane** (encrypted
  and authenticated, keyed inside your session) instead of going through the
  TCP connection, where every lost packet froze the picture. Both of you need
  0.19.0; with an older version calls work as before.
- **Sharper from the first second:** 720p at up to 2.5 Mbit/s with VP9 and
  temporal layers (a lost packet costs fewer frames), the frame rate kept when
  the network is short, and the call starts at 1.5 Mbit/s instead of climbing
  from a blurry picture.
- Less delay inside the app: media is forwarded the moment it arrives.

### Check for updates
- *Settings → General → Check for updates* (also under the version number):
  asks GitHub for the newest release, only when you tap it.
- **Android: Update** downloads the new app and installs it, only if it
  carries the Airgap release signature and matches the signed checksums.
  Android asks once to allow Airgap to install apps, and refuses any APK not
  signed with the same key.

### Pictures in a chat
- A photo or video now fills its bubble, its corners rounded with it. The
  blue frame around it looked unfinished.

### Radio
- **After the Wi-Fi drops, both phones move to the radio within seconds.**
  A radio connection that switched to the Wi-Fi as it came up could leave
  the radio "still dialing" for up to three minutes, sending no beacons, so
  the radio wasn't used when the Wi-Fi went.

## v0.18.9 (2026-12-02)

### All media in a chat
- **Phone: tapping a photo or video opens it.** It opened behind the media
  window, so nothing seemed to happen.
- **Press and hold** a photo, video or file (phone), or **right-click** it
  (desktop): *Copy*, *Save*, *Info* and *Delete*, like in the chat. Deleting
  updates the window straight away.
- **Phone: the back gesture closes the media window** (it has no ✕ there
  any more), and a photo opened from it first.

### Copy a picture
- *Copy* on a photo, in the chat or in the media window, puts the picture
  itself on the clipboard to paste into another app. On a phone the
  clipboard is marked as private (Android 13+) and holds only the one
  picture you copied last.

### Desktop
- **Linux (KDE Plasma, GNOME on Wayland): minimizing puts Airgap in the
  tray**, like on Windows. A native Wayland window isn't told when it's
  minimized, so Airgap now runs as an X11 window there (it starts itself
  again with that setting, in a split second). Screen sharing still uses
  the system's picker. To keep a native Wayland window, start it with
  `AIRGAP_NATIVE_WAYLAND=1`.

## v0.18.8 (2026-12-02)

### Security
- **Android: constant-time post-quantum crypto.** ML-DSA-65 (the identity
  key that signs every handshake) and ML-KEM-768 now run in native code
  built into the app (mldsa-native and mlkem-native), instead of pure
  Python that wasn't constant-time. Keys are unchanged: the same identity,
  the same safety numbers. *Settings → Privacy* shows "native
  (mldsa-native …; constant-time)".

## v0.18.7 (2026-12-01)

### Profile pictures
- Set your own picture: click your circle at the top of the sidebar, or
  *Settings → General → Profile picture*. It's cropped to a square and made
  small (a fresh image: none of the photo's metadata, like where it was
  taken). Only your trusted contacts get it, inside the encrypted connection;
  they see it instead of your initials. Never sent over a serial radio.

### All media in a chat
- The new picture button at the top of a chat shows every photo and video
  sent in it (a grid; tap to view) and every file (with *Save*).

### Searching a chat
- The chat now jumps to the match as you type (it could stay where it was).

### Screen sharing
- **Phone: pinch to zoom** into a screen someone shares (two fingers zoom,
  one finger moves, double tap goes back). Camera pictures don't zoom.
- **Mac:** sharing showed only Airgap's own window: macOS needs the *Screen
  Recording* permission. Airgap now says so and opens the right page of
  System Settings (turn Airgap on, then quit and reopen Airgap).

### Installing on a Mac
- **One command:** `curl -fsSL https://raw.githubusercontent.com/narl3yyy-svg/Airgap/main/install-mac.sh | bash`
  downloads the latest Airgap, checks its SHA-256, installs it in
  *Applications* and opens it, without macOS's "unidentified developer"
  warning. Run it again to update.
- The Mac app is now signed with Airgap's own certificate (*narl3yyy-svg*),
  the same on every version: macOS keeps the Screen Recording, camera and
  microphone permissions you gave Airgap when you update it. (It isn't
  Apple's paid Developer ID, so opening the .dmg the usual way still needs
  *Open Anyway* once.)

### Group calls
- People in a call only accept a connection from someone the person who
  started it added (before, a verified contact who knew the call's id could
  connect).

### Desktop
- Minimizing the window puts Airgap in the tray, like closing it (Windows,
  Linux).
- *Settings → Network*: the Tor program field and the intro text are gone
  (the app comes with Tor).

## v0.18.6 (2026-11-30)

### Group calls
- **Add people to a call:** *People* (next to *Chat*, top left in a call)
  lists who's in it. Whoever started the call can **Add** verified contacts
  (up to 6 people): their phone rings with who's in the call already, and
  once they answer they connect to everyone. Each extra person shows as a
  small tile.
- **Remove someone for a while:** the person who started the call can
  remove anyone, for 1, 5 or 15 minutes or until the call ends. They're
  told, and can't be added back (or rejoin) until then.
- Everyone connects to everyone, so people in a call who aren't each other's
  verified contacts won't see or hear each other.

### Desktop: the call floats outside Airgap
- Going back to the chat during a video call (or screen share) opens a
  floating picture-in-picture window: drag it anywhere on the screen,
  resize it, hang up or mute from it. Its *back* button returns to the full
  call in Airgap.

### Share a screen from your own picture
- Click your own picture in a call (top right; grey when this computer has
  no camera) to share a screen or a window instead; click it again to go
  back.

## v0.18.5 (2026-11-30)

### Calls and screen sharing without a microphone or camera
- A computer with no microphone (or camera) couldn't start a call or share
  its screen: Airgap stopped at "No microphone found on this device". Now the
  call goes ahead: you see and hear the other side, and they see your
  screen when you share it; they just can't hear you. (A microphone that's
  blocked or busy still says so, as before.)

## v0.18.4 (2026-11-30)

### Synced folders up front
- **Synced folders** has its own button at the top of the sidebar, showing
  how many folders you sync and any invitation waiting for you.
- The window lists your synced folders first (invitations above them),
  with *New synced folder* below.

### Share folder removed
- *Share folder* (and *Share files*) is gone: to give someone a file or a
  folder, send it in the chat; to work on a folder together, sync it. Shares
  someone offers you from an older version are ignored.

### Screen sharing on Linux (Wayland)
- On KDE Plasma and GNOME (Wayland), sharing closed right after you picked
  a screen: Airgap asked the system's picker twice. It now asks once and
  shares what you pick. If the screen can't be captured, a call started
  with screen sharing goes on with the camera instead of ending.

## v0.18.3 (2026-11-30)

### Sending files to a contact
- **Why files didn't arrive:** files, calls, shares and synced folders are
  only accepted from a contact the *receiver* has verified (safety numbers).
  Verifying on one side wasn't enough, chat still worked, and an ordinary
  file's bubble only said "Transfer failed".
- **Verify each other in one tap:** when you verify a contact, their Airgap
  is told and asks them to check the numbers too. Before you send a file to
  someone who hasn't verified you yet, Airgap says so and offers to compare
  numbers now. A refused file now says why in the chat, with a **Verify now**
  button, and the person it was sent to gets the same offer.
- **Files no longer refused as "no room"** when the download folder had
  been deleted or moved since it was chosen: the space is measured where the
  file will go, and the folder is made again.

### Synced folders (edit together)
- Their own **Synced folders** window (the sync icon in the message bar, or
  a contact's *Sync a folder…*): invitations at the top, then a card per
  folder with its status, everyone in it, *Sync now*, *Add people*,
  *Pause/Resume* and *Stop syncing*.
- **Within seconds:** a file put in a synced folder reaches everyone in a
  few seconds, by itself (no *Sync now*), passed on to every person in the
  folder. Files still being copied in are taken once they're complete.
- **Every change has a timestamp:** who added, changed or deleted which file
  or folder, and when, for everyone, the person who started it included.
- A contact who refused an invitation because they hadn't verified you yet
  shows as such, with *Verify* and *Invite again*.

### Sharing (view only)
- *Share files* is now only for sharing: the people you share with can view
  and download, never change anything. Three short steps (what, with whom,
  options folded away); editable folders moved to *Synced folders*.
- No more *Default shared folder* in Settings: you choose what to share each
  time. (*Incoming files folder* stays: files and folders sent in a chat
  still go there.)

### Folder picker
- Cleaner: a path you can tap back through, an up button, folders first with
  the files shown greyed, and **New folder**.

### Big folders as Lode archives
- A folder over 2 GB sent in a chat goes as a **Lode** archive (`.lode`:
  deduplicated, compressed per block, with recovery data) when this device
  has the `lode` command (Linux). Everywhere else, and for smaller folders,
  it's a zip, now of any size (folders over 2 GB used to be refused).
- A receiving device with Lode unpacks the folder by itself (Lode checks
  every byte) and removes the archive; one without keeps the `.lode` file.

### Calls and screen sharing
- **Screen sharing no longer freezes or stays blank** on the other side over
  a direct connection: video packets were slightly too big for one direct
  datagram and fell back to the slow ordered path. They now travel as two
  datagrams. A shared screen is also capped at 1080p, 15 frames a second and
  2 Mbit/s, so it fits what the connection carries.
- **Share your screen in any call:** in a voice call too, and after answering
  a video call with voice only. The picture shows while it's shared.

### Updates take effect
- Installing an update while Airgap kept running in the tray left the old
  version running (the status bar still showed the old number while the
  release notes showed the new one). Opening Airgap after an update now
  restarts it as the new version, and if the old one is still running the
  app shows **Restart now**. *(Updating from 0.18.2 or older: quit Airgap from
  the tray icon once, then open it again.)*

Install the update on every device: older versions don't send the
"verified you" notice.

## v0.18.2 (2026-11-30)

### Shared folders: folders sync too
- **The bug:** a folder made inside a shared folder (for example a blank
  folder added on the phone) never reached the other devices: only files
  were synced, so empty folders were left out.
- **The fix:** folders are synced like files, empty ones included. A folder
  made on any side appears on the others, and *Recent changes* shows
  "added folder". Deleting a folder removes it on the other side once
  nothing is left in it.
- Deleting the last file in a folder no longer removes the folder on the
  other side: it's still there on yours, so it stays.

### Manage shared folders on the desktop
- *Share files → My shares* has a **Manage** button next to each person a
  folder is shared with (as on the phone): sync now, pause, resume, or stop.

Install the update on every device that shares the folder; older versions
don't sync folders.

## v0.18.1 (2026-11-30)

### Downloads
- **Android APK** (`Airgap-0.18.1.apk`, Android 8+) is on the release, next
  to the Windows installer, the macOS disk image, the Linux .deb and the
  source zip. It's signed with the Airgap release key; every later version
  is signed with the same key, so it installs over this one and keeps your
  data. To check an APK: `apksigner verify --print-certs Airgap-0.18.1.apk`
  shows the certificate SHA-256
  `84686553789fdd9a5e77563f846dd31a`
  `951accd68e0b0175f2a428c829d24d9d`.
- Each file has a `.sha256` checksum naming just the file:
  `sha256sum -c Airgap-0.18.1.apk.sha256` in your downloads folder.
- Linux: `./install.sh` downloads the latest .deb, checks it and installs it.

### Screen sharing
- A screen button next to the call buttons starts a call that shows your
  screen. During a video call, the screen button in the call switches
  between your camera and your screen; the browser's *Stop sharing* goes
  back to the camera. Desktop app and desktop browsers (phones can't share
  their screen from the app).
- The desktop app asks which screen or window to share (macOS shows its own
  picker), and only Airgap's own page can ask.

### Files in group chats
- Send files, folders and shared folders in a group chat, like in a
  one-to-one chat (paperclip, folder button, drag and drop, paste). Each
  member who is your contact gets it end-to-end encrypted, and it shows once
  in the group chat on every device. Members who aren't your contacts can't
  get files from you; Airgap says who was left out.

### Share files
- Contacts are listed right away (no *Pick contacts* menu); from a group
  chat its members are ticked.
- New: **They can add, change and delete files** shares a folder two-way,
  and every change shows who made it and when (your own changes carry no
  timestamp). *My shares* and *Shared with me* list these folders with
  their recent changes.

## v0.18.0 (2026-11-29)

### Airgap
- New name and icon: two arcs facing each other across a gap, for two
  devices talking with nothing in between. Data lives in *~/.airgap*
  (*%APPDATA%\Airgap* on Windows) and received files on Android in
  *Downloads/Airgap*. Install Airgap on every device you pair.
- Releases are built and published by GitHub Actions when a version tag is
  pushed: Windows, macOS, Linux (.deb), source and, with the signing key
  set, Android.
- `./install.sh` sets up Airgap on Linux: the .deb on Ubuntu / Debian
  (x64), otherwise from source with a menu entry and an `airgap` command.

### Shared folders: who changed what, and when
- A folder you sync with several contacts (one sync each, same folder) now
  works as one shared folder: your device passes each person's changes on
  to the others.
- *Sync a folder…* shows **Recent changes**: who added, updated or deleted
  which file, with the time. Everyone sees the changes made by the people
  the folder is shared with; the owner's own files carry no timestamp.
- Only the owner's device can pass on someone else's change: a contact can't
  make a change look like someone else's.

### Simpler settings
- **Keep messages:** 1 day, 1 month (new default), 1 year, forever, or until
  restart. *Disappearing messages* is gone (timers set by contacts on older
  versions are still honoured).
- **Download automatically up to:** ask for every file, 100 MB, 1 GB
  (default), 5 GB or any size. **Over the serial radio:** ask for every
  file, 1 MB (default), 1 GB or any size.
- **Video calls** always show the other person's whole picture (no zoomed-in
  mode).
- **Only verified contacts can call you or send you files** is always on:
  others can chat until you verify them (contacts paired in person are
  verified already).
- **Quiet by default:** the *Quiet networks* setting is gone. Airgap no
  longer asks a STUN server for your address at start or when the network
  changes — only when a contact connection needs it.
- *New Tor address* moved to *Settings → Advanced*. Shorter texts in
  *Settings → Network*.

---

Older versions (0.1 to 0.17): [docs/RELEASE_NOTES_0.1-0.17.md](../docs/RELEASE_NOTES_0.1-0.17.md).
