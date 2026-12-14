# The Relay and Xpra

WraithDock's GUI windows come from Xpra. One thing stock Xpra does not do is the core of PRD-07:
keep a client's windows on screen, inert, through a lost connection, then bring the same windows
back. `tests/test_relay_lab.py` proves this: every behaviour runs against stock `xpra attach` as
a strict xfail before it runs through the Relay. This page lists exactly what the Relay changes,
what has been offered upstream, and what the GPL asks of us for the rest.

## What the Relay is

`src/wraithdock/relay/xpra_6.py` runs the distribution's own `xpra attach` (Xpra 6, written
against 6.4.4) in-process and wraps methods of its GTK client at run time. It does not copy,
patch or ship any Xpra file. One process serves one node display (RLY-07).

| Wrapped | Xpra 6.4.4 | Why |
| --- | --- | --- |
| client factory | `xpra.scripts.main.make_client`, `connect_to_server` | Xpra refuses to start once GTK is imported, so the client class is patched only after Xpra builds it; the connect arguments are kept for reconnects |
| exit | `quit`, `server_disconnect` | a lost or refused connection takes the client offline instead of ending it (RLY-01); signals and the user's own exit still end it |
| sending | `send`, `send_now`, `send_positional`, `send_mouse_position` | input, clicks and pointer motion, clipboard, file, close, configure and focus are dropped while not live, never queued; before the server's hello only our hello goes (RLY-03/04) |
| handshake | `_process_hello` | a different server uuid is a new display instance: the old windows become Ended (RLY-06) |
| windows | `_process_new_common`, `_process_startup_complete` | a re-announced window reuses its local window; at the barrier, windows the server no longer has are closed, and the focused window is announced again, since Xpra sends focus only on a change (RLY-05) |
| frames | `_process_draw` | marks a window live again and times the last frame (AC-6) |
| close | `window_close_event` | an Ended window just goes; there is nothing remote to ask |
| detach | `disconnect_and_quit` | the tray's Disconnect suspends automatic reattach (RLY-12) |
| alert | `schedule_timer_redraw` | Xpra's "server not answering" alert repaints every window ten times a second for its spinner; replaced by a check once a second that repaints a window only when it starts or stops waiting (RLY-02) |
| painting | `CairoBackingBase.cairo_draw_alert`, `cairo_draw_backing` | the still status box over the frozen frame (RLY-02), evicted frames and previews (RLY-09/10); the client runs with `--opengl=no`, since the OpenGL backing bypasses these |

Everything outside these hooks, such as attachments, placeholders, memory accounting and the
preview cache, is WraithDock's own code in `wraithdock.client.attachments`.

## Upstream

Most of these hooks would not be needed if Xpra's client had an "offline" mode. That mode would:

1. not exit on a lost connection, and keep its windows with their last frame;
2. reconnect into the same client object instead of re-executing itself (Xpra's own `--reconnect`
   re-executes the client, which is exactly what loses the windows);
3. drop input while disconnected instead of queueing it;
4. reconcile windows at `startup-complete` and key them by the server's session uuid.

[`upstream/xpra-offline-client.md`](upstream/xpra-offline-client.md) is the issue text proposing
this to Xpra-org/xpra, with the lab tests as the reproduction; it is filed as
[Xpra-org/xpra#5203](https://github.com/Xpra-org/xpra/issues/5203) (2026-12-10). Until something
lands upstream, the Relay keeps the hooks above. Each one that upstream takes over is removed from
the table and from `xpra_6.py` in the same change.

## GPL obligations (PRD-00 X-07, PRD-09 REL-12)

Xpra is GPL-2.0-or-later. `xpra_6.py` runs combined with it, so it is distributed under the GPL
as well, in addition to the LGPL-3.0-or-later that covers the rest of WraithDock
(`src/wraithdock/relay/THIRD-PARTY-NOTICE.Xpra.txt`). In practice:

- WraithDock modifies no Xpra file and ships no Xpra binary. Xpra is the distribution's own
  package (Arch: `xpra`), and the distribution provides its source.
- The Relay is Python source in every package and in the sdist. `_build.yml` also puts
  `wraithdock-relay-source-<version>.tar.gz` into `dist/`: `xpra_6.py`, its notice and this page.
  Every release attaches it, as REL-12 asks for "source + patches for any modified Xpra
  component".
- A new Xpra major version gets its own module (`xpra_7.py`), with the same notice and the same
  lab tests, beside the old one.
