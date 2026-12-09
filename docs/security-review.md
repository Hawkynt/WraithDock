# Security review

CHECKLIST 8.2. It covers pairing, renewal and signing, the client's bind and unbind, launcher and
Exec handling, the node rpc, session launch, and how stick creation handles secrets. The review
was done on 2026-12-09 against branch `37-node-trust` by a reviewer who did not write the code
under review. An external review is still welcome before 1.0. Every finding below is fixed with
a test that failed before the fix, unless the table says otherwise.

## Findings

| # | Severity | Where | Finding | Resolution |
| --- | --- | --- | --- | --- |
| 1 | High | `client/ui.py`, `client/cli.py` bind | The GUI showed a hard-coded fingerprint and passed `--yes`, which skipped the comparison. A spoofed mDNS answer could get its host key pinned and receive the pairing code (TRUST-06). | Fixed. The dialog shows the key the network presents. `bind` compares `--fingerprint` whatever `--yes` says, and `--yes` with nothing to compare is a usage error. `test_bind_security.py` |
| 2 | High | `client/cli.py` `register` | The enrollment reply's `node_id` was trusted. A node could answer as another bound node and take over its registry entry and keys (TRUST-19). | Fixed. The id must be a UUID, must match the invitation's id when known, and must not belong to a node bound under another host key. Nothing is stored before these checks. `test_bind_security.py` |
| 3 | High | `client/service.py` launchers, `registry.keys` | That `node_id` also reached launcher file names and `Exec=` lines, and the key directory path, unescaped. Line breaks could inject keys, and `../` could escape the key folder. | Fixed. The registry refuses ids that are not plain words in `save()` and `keys()`, and `register` requires a UUID. `test_bind_security.py` |
| 4 | Medium | `client/cli.py` unbind | An offline unbind deleted the enrollment key, the only credential `revoke-self` accepts, and nothing retried (TRUST-17). | Fixed. The enrollment key stays until the node confirms. The client service retries with backoff, then removes the key and the entry. `test_bind_security.py` |
| 5 | Low | `node/cli.py` `sign_helper` | The helper read until EOF with no bound, so any local account could feed it unlimited data. | Fixed. A request is read in at most `LIMIT` bytes within 10 s. Residual: a local account can still hold the four `MaxConnections` slots for up to 10 s each. `test_hardening.py` |
| 6 | Low | `node/trust.py` `pam_verify` | Reading and writing the pairing state was not atomic. Parallel attempts could lose failure counts or both succeed with the same code (TRUST-04). | Fixed. Attempts take turns under `flock`. `test_hardening.py` runs four parallel submissions twenty times. |
| 7 | Low | `client/ssh.py` `renewal_due` | A node's unparsable `cert_valid_before` raised an error and stopped probing every node. | Fixed. An unparsable expiry means "renew". `test_hardening.py` |
| 8 | Low | `client/ssh.py` `runtime_dir` | Without `XDG_RUNTIME_DIR`, the fallback `/tmp/wraithdock` could be created by another account first. | Fixed. The fallback is per uid and must be owned by the user with mode 0700. `test_hardening.py` |
| 9 | Info | `node/cli.py` `prebind` | The reply was written as root to a path the user chose, following links. | Fixed. The reply is opened with `O_EXCL` and `O_NOFOLLOW`, and the stick tool refuses an existing reply file. |
| 10 | Info | `node/unlock.py` | Revoking a pre-bound client does not remove its key from the initramfs `authorized_keys`, so it can still reach the unlock prompt. | Accepted. The prompt still needs the LUKS passphrase. Removing the key needs a new initramfs, which happens at the next kernel or `mkinitcpio` run. Documented in the README's remote-unlock text. |

## Reviewed, no finding

- **Pairing:**
  - The code has 60 bits from `secrets` and the QR token 128 bits. Both are compared with `hmac.compare_digest`, and a used code is overwritten with random values.
  - The window is clamped to 60–900 s, expiry is checked in PAM, and the window closes at the fifth failure. The PAM lines apply only to `wd-enroll`.
  - The sshd drop-in sets every TRUST-03 restriction plus `ForceCommand`. The account expiry is toggled with the window.
  - The pairing file lives in a 0700 tmpfs folder, and the code appears only on the console.
- **Signing helper:**
  - The caller is identified by `SO_PEERCRED`, and each account has its own allow-list of operations.
  - `client_id` comes from the forced command, not from the client.
  - A request must have exactly its four fields, Ed25519 keys only, and distinct enrollment and login keys.
  - `ssh-keygen` runs from argv lists. A rebind with another login key is refused.
  - Revocation updates the KRL, the principals and `renew_keys`. Signing is blocked on the moved-or-cloned warning.
- **Client:**
  - The pairing code reaches ssh only through a FIFO and an askpass helper, never argv, the environment or a file.
  - A QR binding compares `hk`, and the reply's host key is compared with the scanned one.
  - `ssh_config` values pass an allow-list.
  - `StrictHostKeyChecking yes`, `UpdateHostKeys no`, `IdentitiesOnly` and `HostKeyAlias` are set.
  - Files are written with 0600 and 0700 modes. Renewal uses `-F none` and the pinned `known_hosts`.
- **Launchers and rpc:**
  - Names are reduced to printable characters on one line, with `%` escaped. Favourite app ids are reduced to `[A-Za-z0-9._-]`.
  - Only files that carry the managed marker are removed.
  - The rpc reads size-limited JSON. `launch` accepts only a list of strings or an `app_id` lookup. Exec lines are `shlex`-split with field codes dropped.
  - `systemd-run`, `tmux` and `xpra` get argv lists after `--`.
  - mDNS parsing keeps only allow-listed keys and requires a UUID.
- **Stick secrets:**
  - The passphrase, passwords and Wi-Fi keys come from a TTY, inherited fds, or wizard pipes. They reach `cryptsetup`, `systemd-cryptenroll`, `chpasswd` and `install` on stdin only.
  - Plan and log text name the feed, never the value.

## Not covered

`relay/xpra_6.py` input handling and `stick/sources.py` (which runs builds as an unprivileged
user in a clean chroot) are left for the next review.
