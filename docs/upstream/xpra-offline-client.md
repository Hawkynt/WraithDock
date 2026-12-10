# Upstream issue for Xpra-org/xpra: an "offline" client mode that keeps windows through a lost connection

Filed as [Xpra-org/xpra#5203](https://github.com/Xpra-org/xpra/issues/5203) on 2026-12-10, with the text below.

**Title:** Client option to keep windows (frozen, inert) through a lost connection and reconnect
in-process

**Body:**

With `xpra attach`, a lost connection either ends the client (`--reconnect=no`) or re-executes it
(`--reconnect=yes`, `exec_reconnect`). Both close every window. On flaky links (laptops moving
between networks, a server rebooting) users lose their window placement and their sense of what
was open, even though the server session survives.

We would like an opt-in client mode, for example `--offline-windows=yes`, that:

1. **Keeps the windows** when the connection is lost (`CONNECTION_LOST`, `CONNECTION_FAILED`,
   ping timeout, server shutdown or upgrade): no `quit()`, the window objects stay, each with its
   last frame. The client paints a "disconnected" state over them; the existing
   `cairo_draw_alert` already draws a similar alert.
2. **Reconnects in-process**: a new protocol into the same client object, with backoff, instead of
   `exec_reconnect`. The handshake state has to be reset (`_on_handshake`, queued packets).
3. **Drops input while disconnected**: key, pointer, clipboard, file-transfer, close and configure
   packets are not queued. They would otherwise be replayed into a session the user can no longer
   see.
4. **Reconciles at `startup-complete`**: a re-announced window id reuses its local window (metadata
   and geometry updated, mapped again), and a window the server no longer has is destroyed.
5. **Keys windows by the server's session uuid**: if the uuid changed (the display restarted),
   old windows are not mapped onto new ids. They stay marked as ended until the user closes them.

We run this today as a wrapper around the 6.4 GTK client. The method list is in
<https://github.com/Hawkynt/WraithDock/blob/main/docs/relay.md>. The lab tests drive a real
server and client over SSH and cut the client's link for longer than the keepalive. They show
stock `xpra attach` failing each point and the wrapper passing it:
<https://github.com/Hawkynt/WraithDock/blob/main/tests/test_relay_lab.py>.

We would be glad to turn any part of this into a pull request, in whatever shape fits the client
code best. Points 1–3 alone would remove most of the wrapper.
