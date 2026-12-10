"""Server workloads listen on localhost only (PRD-08 PROF-19).

A node is no public server: nginx, Apache and MariaDB are bound to 127.0.0.1 at creation, so a
service the user starts at boot is reachable from the node itself (and through an SSH tunnel from
the client), not from the network the stick happens to be on. Opening one up is the user's own
explicit edit of the file named here. With php-fpm installed, nginx's default server also
hands `*.php` to it (AC-11). PostgreSQL (`listen_addresses = 'localhost'`), Valkey
(`bind 127.0.0.1 -::1`) and PHP-FPM (a Unix socket) already default to that and are left alone.

Sourcing: rung 0. The servers' own configuration files; this only edits their listen lines.
"""

from __future__ import annotations

import re
from pathlib import Path

NOTE = "WraithDock: localhost only (PROF-19); edit to open"
NGINX = re.compile(r"^(\s*listen\s+)(\d+)(\s[^;\n]*)?;", re.MULTILINE)
HTTPD = re.compile(r"^Listen (\d+)$", re.MULTILINE)
MARIADB = "etc/my.cnf.d/wraithdock-localhost.cnf"
PHP = """        location ~ \\.php$ {  # WraithDock: PHP through php-fpm (AC-11)
            root           /usr/share/nginx/html;
            fastcgi_pass unix:/run/php-fpm/php-fpm.sock;
            include        fastcgi.conf;
        }
"""
ROOT_LOCATION = re.compile(r"^\s*location / \{", re.MULTILINE)


def localhost_only(root: Path) -> list[str]:
    """Binds what `root` has installed to 127.0.0.1; returns the files that do so."""
    done = []
    nginx = root / "etc/nginx/nginx.conf"
    if nginx.exists():
        text = nginx.read_text()
        text = NGINX.sub(lambda m: f"{m[1]}127.0.0.1:{m[2]}{m[3] or ''};", text)
        php = (root / "etc/php/php-fpm.d").is_dir() and "fastcgi_pass unix:" not in text
        if php and (first := ROOT_LOCATION.search(text)):
            text = text[: first.start()] + "\n" + PHP.rstrip("\n") + text[first.start() :]
        nginx.write_text(text)
        done.append(str(nginx.relative_to(root)))
    httpd = root / "etc/httpd/conf/httpd.conf"
    if httpd.exists():
        httpd.write_text(HTTPD.sub(r"Listen 127.0.0.1:\1", httpd.read_text()))
        done.append(str(httpd.relative_to(root)))
    if (root / "etc/my.cnf.d").is_dir():
        (root / MARIADB).write_text(f"# {NOTE}\n[mysqld]\nbind-address=127.0.0.1\n")
        done.append(MARIADB)
    return done
