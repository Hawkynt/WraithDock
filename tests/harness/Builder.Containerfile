# Builds and boots sticks for the end_to_end tier (PRD-10 TEST-04): the stick builder's upstream
# tools plus QEMU with OVMF. Same dated archive as the lab, so tests are reproducible. The archive
# is slow at times: pacman (and pacstrap, whose configuration derives from this one) waits it out
# instead of giving up after ten seconds below one byte per second.
#
# systemd runs as PID 1, as on the Arch hosts the stick tool runs on: devtools' arch-nspawn (behind
# mkarchroot and makechrootpkg, PROF-16) asks systemd for a scope unit over D-Bus and fails
# without one. The image has no machine-id, so systemd-firstboot would wait at the console for a
# locale and a root password and hold the boot (and the bus) back: it is masked.
FROM archlinux:base
ARG ARCHIVE_DATE=2026/12/01
RUN echo "Server=https://archive.archlinux.org/repos/${ARCHIVE_DATE}/\$repo/os/\$arch" \
      > /etc/pacman.d/mirrorlist \
 && sed -i '/^\[options\]/a DisableDownloadTimeout' /etc/pacman.conf \
 && pacman -Syyuu --noconfirm --needed arch-install-scripts psmisc gnupg dosfstools btrfs-progs cryptsetup \
      e2fsprogs util-linux openssh devtools sudo python python-pip git qemu-base edk2-ovmf \
      dbus dbus-broker-units \
 && pacman -Scc --noconfirm \
 && systemctl mask systemd-firstboot.service \
 && systemctl unmask dbus.socket dbus.service dbus-broker.service \
 && systemctl enable dbus.socket dbus-broker.service
COPY . /src
RUN pip install --break-system-packages --no-deps /src
ENV container=docker
STOPSIGNAL SIGRTMIN+3
CMD ["/usr/lib/systemd/systemd"]
