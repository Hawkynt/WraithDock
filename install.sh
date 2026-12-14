#!/usr/bin/env bash
# Sets this Arch Linux PC up as a WraithDock client: builds the packages from this checkout,
# installs the client and the stick creator, makes nodes on the network findable and starts the
# client's user service. Run it as your own user; it asks for sudo where it needs root. Running
# it again updates the installation and changes nothing that is already right.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cache=${XDG_CACHE_HOME:-$HOME/.cache}/wraithdock-install
PACKAGES=(python-wraithdock wraithdock-client wraithdock-stick)

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }

# The hosts: line of nsswitch.conf with mdns_minimal ahead of resolve/dns, so `<node>.local`
# goes to Avahi first; a line that has it already stays as it is.
mdns_hosts() {
  local file=$1
  awk '
    /^hosts:/ && !/mdns/ {
      done = 0
      for (i = 2; i <= NF; i++) {
        if (!done && ($i == "resolve" || $i == "dns")) {
          $i = "mdns_minimal [NOTFOUND=return] " $i
          done = 1
        }
      }
      if (!done) $0 = $0 " mdns_minimal [NOTFOUND=return]"
    }
    { print }
  ' "$file"
}

build() {
  say "Building the packages from $here"
  sudo pacman -S --needed --noconfirm base-devel git
  mkdir -p "$cache"/{build,pkg,src}
  rm -f "$cache"/pkg/*.pkg.tar.*
  # the packages are built for the system's Python, not a pyenv, conda or venv one ahead of it
  (cd "$here/packaging/arch" &&
    PATH="/usr/bin:$PATH" BUILDDIR="$cache/build" PKGDEST="$cache/pkg" SRCDEST="$cache/src" \
      makepkg --syncdeps --force --cleanbuild --noconfirm)
  local files=()
  for name in "${PACKAGES[@]}"; do
    files+=("$cache"/pkg/"$name"-[0-9]*.pkg.tar.*)
  done
  say "Installing ${PACKAGES[*]}"
  sudo pacman -U --noconfirm "${files[@]}" # same version, newer commit: reinstall
  sudo pacman -S --needed --noconfirm avahi nss-mdns
}

discovery() {
  say "Making nodes on this network findable (Avahi, mDNS)"
  if [[ -f /etc/nsswitch.conf ]] && ! grep -q '^hosts:.*mdns' /etc/nsswitch.conf; then
    sudo cp -n /etc/nsswitch.conf /etc/nsswitch.conf.before-wraithdock
    mdns_hosts /etc/nsswitch.conf | sudo tee /etc/nsswitch.conf.wraithdock >/dev/null
    sudo mv /etc/nsswitch.conf.wraithdock /etc/nsswitch.conf
  fi
  if systemctl is-active --quiet systemd-resolved; then # its own responder would hold port 5353
    sudo install -Dm644 /dev/stdin /etc/systemd/resolved.conf.d/wraithdock-avahi.conf <<'EOF'
# Avahi answers mDNS on this PC (WraithDock install.sh)
[Resolve]
MulticastDNS=no
EOF
    sudo systemctl restart systemd-resolved
  fi
  sudo systemctl enable --now avahi-daemon.service
  if systemctl is-active --quiet firewalld; then
    sudo firewall-cmd --permanent --add-service=mdns >/dev/null
    sudo firewall-cmd --reload >/dev/null
  elif command -v ufw >/dev/null && sudo ufw status | grep -q '^Status: active'; then
    sudo ufw allow 5353/udp comment 'mDNS (WraithDock)' >/dev/null
  fi
}

service() {
  say "Starting the WraithDock user service"
  systemctl --user daemon-reload
  systemctl --user enable wraithdock.service
  # a running one keeps the old code until restarted; its relays run apart and stay up
  systemctl --user restart wraithdock.service
  if command -v update-desktop-database >/dev/null; then
    sudo update-desktop-database -q /usr/share/applications || true
  fi
}

widget() {
  # the node status widget for this computer and the bound nodes (DESK-20), on tileWin desktops
  if [[ -d "$HOME/.config/tileWin" ]]; then
    say "Installing the status widget for tileWin"
    wraithdock widget
  fi
}

main() {
  if [[ $EUID -eq 0 ]]; then
    echo "Run install.sh as your own user, not as root: it asks for sudo itself." >&2
    exit 1
  fi
  if ! command -v pacman >/dev/null; then
    echo "install.sh sets up Arch Linux (and derivatives with pacman)." >&2
    exit 1
  fi
  build
  discovery
  service
  widget
  say "Done. Open WraithDock Manager from the application menu, or run 'wraithdock-ui'."
  echo "    To make a stick: WraithDock Stick Creator in the menu (or 'Create a stick…' in the app)."
  echo "    Nodes on this network appear by themselves; one elsewhere: Add node, then its address."
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
