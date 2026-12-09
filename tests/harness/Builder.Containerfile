# Builds and boots sticks for the end_to_end tier (PRD-10 TEST-04): the stick builder's upstream
# tools plus QEMU with OVMF. Same dated archive as the lab, so tests are reproducible.
FROM archlinux:base
ARG ARCHIVE_DATE=2026/12/01
RUN echo "Server=https://archive.archlinux.org/repos/${ARCHIVE_DATE}/\$repo/os/\$arch" \
      > /etc/pacman.d/mirrorlist \
 && pacman -Syyuu --noconfirm --needed arch-install-scripts psmisc gnupg dosfstools btrfs-progs cryptsetup \
      e2fsprogs util-linux openssh python python-pip git qemu-base edk2-ovmf \
 && pacman -Scc --noconfirm
COPY . /src
RUN pip install --break-system-packages --no-deps /src
