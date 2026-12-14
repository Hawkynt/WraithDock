# Release announcement drafts (REL-16)

Posted by the maintainer once the stable release and its AUR package are live. Replace `vYYYYMMDD`
with the release marker and paste the "Success metrics" table from the release notes where marked.

## Show HN

**Title:** Show HN: WraithDock – encrypted USB sticks as portable Linux dev machines

WraithDock turns an encrypted USB stick (or an existing Arch machine) into a development node you
can plug into any PC. Its terminals and GUI windows then come to your own desktop over OpenSSH,
tmux and Xpra, and they outlive the connection. If you suspend the laptop, change Wi-Fi or reboot
the client, the windows stay on screen, frozen with a note saying what happened, and come back live without replaying
the input you typed in between.

It is integration glue, not a new protocol: binding is a one-time pairing code that gets the
client an SSH certificate from the node's own CA, and discovery is DNS-SD over Avahi. The stick
wizard builds LUKS2 + Btrfs sticks with Visual Studio-style workloads.

Release notes and measured reconnect numbers: https://github.com/Hawkynt/WraithDock/releases/tag/vYYYYMMDD

## r/archlinux

**Title:** WraithDock: build an encrypted, bootable Arch dev stick and use it from your desktop (AUR: wraithdock)

The stick is plain Arch, made with `pacstrap` by a GTK wizard: LUKS2 with argon2id, Btrfs
subvolumes, rEFInd on the removable path, a generic initramfs so it boots on any x86-64 PC,
and workloads (languages, Docker, servers, desktops) chosen like Visual Studio's. Its kernel keeps
the previous one bootable across upgrades. `yay -S wraithdock-client wraithdock-stick` on your
desktop, `wraithdock-node init` on an existing Arch host.

## r/selfhosted and r/homelab

**Title:** Your homelab box as a portable dev node: terminals and GUI apps that survive dropped connections

Bind any Arch machine (or a stick booted on spare hardware) once with a pairing code, and its
apps show up as launchers on your desktop. GUI windows go through Xpra and stay visible while the
link is down. SSH certificates come from a CA on the node, revocation goes through a KRL, and
WraithDock opens no port of its own: everything goes through OpenSSH, discovery through Avahi.

## Xpra mailing list / discussions

**Subject:** A client wrapper that keeps windows through a lost connection (and a proposal)

WraithDock wraps the Xpra 6.4 GTK client so that windows survive a lost connection: they stay
frozen with their last frame, input is dropped rather than queued, and they reconcile with the
server's window list on reconnect, keyed by the session uuid. The method list and lab tests are in
the repository (docs/relay.md, tests/test_relay_lab.py); docs/upstream/xpra-offline-client.md is
the proposal for an opt-in upstream mode. We'd welcome feedback on its shape before a pull request.

## Success metrics

<!-- paste the table from the release notes -->
