# PRD-04 — Enrollment, SSH certificates, renewal and revocation

**Status:** Draft · **Milestone:** M2 · **Source:** README "Pairing", "OpenSSH credentials"

## Purpose

Bind a client to a node once, using physical presence. After that, keep the client's SSH access valid without user interaction, entirely with stock OpenSSH user certificates. Every binding must be revocable, and revocation must survive reboot.

## Threat model (summary)

In scope: LAN attackers who spoof mDNS names and UUIDs, replay or brute-force pairing codes, or steal a powered-off USB stick. Also clients holding a revoked binding, and log/multicast leakage. Out of scope: an attacker with root on the node or the client, and malicious users the owner deliberately granted admin rights.

## Key material

| Item | Where | Purpose |
| --- | --- | --- |
| Node host key | node `/etc/ssh` | Identity, pinned by the client under `HostKeyAlias wraithdock-<uuid8>` |
| Node user CA | node `/var/lib/wraithdock/ca` | Signs client login certificates; never leaves the node |
| Client enrollment key (Ed25519) | client | Renewal only; authorized for the renewal account with `restrict,command=` |
| Client login key (Ed25519) + cert | client | Interactive SSH, Xpra, SFTP, Git |

## Requirements — pairing

| ID | Requirement |
| --- | --- |
| TRUST-01 | **MUST** open pairing only by local action (NODE-16), for 5 minutes by default (configurable, max 15). |
| TRUST-02 | **MUST** show on the console: host key SHA256 fingerprint, a 12-character base32 one-time code (60 bits, CSPRNG), and a QR code containing `wraithdock://pair?v=1&id=<uuid>&h=<host>&p=<port>&hk=<host pubkey>&t=<128-bit token>`. |
| TRUST-03 | **MUST** carry out enrollment over sshd with `Match User wd-enroll` (or equivalent) and: `AuthenticationMethods keyboard-interactive`, `ForceCommand wraithdock-node enroll`, `PermitTTY no`, `AllowTcpForwarding no`, `X11Forwarding no`, `AllowAgentForwarding no`, `PermitTunnel no`, `AllowStreamLocalForwarding no`, `PermitUserRC no`. The account has no usable shell outside the forced command. |
| TRUST-04 | **MUST** check the code with a PAM module stack for `wd-enroll` only (e.g. `pam_exec.so expose_authtok` calling a verifier). Constant-time comparison, single use (consumed atomically, even on failure past the throttle), and ≤ 5 attempts per window before the window closes. |
| TRUST-05 | **MUST** have the `sshd_config` drop-in absent, or the account locked, outside an open window. The pairing surface is closed by default. |
| TRUST-06 | **MUST** have the client verify the host key against the QR's `hk`, or against the full fingerprint the user confirms manually, **before** sending the code. |
| TRUST-07 | **MUST** have the forced command read only a bounded JSON request: `{client_id, client_name, enrollment_pubkey, login_pubkey}`. It validates the key types (Ed25519 only) and then calls the privileged signing helper over a narrow interface (sudo rule for one command, or a socket-activated unit). |
| TRUST-08 | **MUST** reply with `{node_id, host_pubkey, principal, login_cert, cert_valid_before, ssh_port, user}`. |
| TRUST-09 | **MUST NOT** pass codes in argv, logs, the environment of child processes, or mDNS. The console screen is the only output. |
| ~~TRUST-10~~ | ~~Unattended bootstrap secret per stick.~~ *Retired: pre-binding at stick creation (TRUST-20) covers this with no shared secret.* |

## Requirements — pre-binding at stick creation

The stick is created on a trusted machine by its owner, so physical presence is already proven. The
node identity is generated inside the build (IMG-18), which means the creating client can be bound
before the stick ever boots.

| ID | Requirement |
| --- | --- |
| TRUST-20 | **SHOULD** let `wraithdock-stick` pre-bind the creating client when the user opts in (wizard page "Pairing"). The client generates its enrollment and login keys locally, the build signs the login certificate with the new node CA, installs the renewal key and principal on the stick, and registers the node in the client registry with the pinned host key. The CA private key exists only inside the encrypted root afterwards. |
| TRUST-21 | **SHOULD** authorize every bound client's login key for initramfs remote unlock (IMG-32), restricted to the unlock command, and send the unlock host key with every enrollment and renewal reply so the client pins it apart from the node's own. The keys follow the bindings: a new or revoked binding rebuilds the initramfs. While a node answers with that pinned key, the client shows it as `locked`, not as a host key mismatch, and finds this out from the host key alone (`ssh-keyscan`), without logging in. |
| TRUST-22 | **MUST** still let other clients bind later through the normal pairing flow (TRUST-01…09). Pre-binding is a shortcut, not a second trust model. |
| TRUST-23 | **SHOULD** let a client that has just unlocked a node with the passphrase ask, over its renewal key, for a disk key of its own: the node adds a LUKS keyslot for a random key and returns the key, which the client keeps like its login key (0600, its own directory). A client with a disk key unlocks the node by itself when it finds it `locked`, unless turned off in its settings. Revoking the binding wipes the keyslot; the last keyslot is never wiped. This is the one saved secret besides the SSH keys: losing the client means revoking it from the node, as for its login key. |

## Requirements — certificates and renewal

| ID | Requirement |
| --- | --- |
| TRUST-11 | **MUST** sign login certificates with `ssh-keygen -s ca -I <client_id>:<serial> -n <principal> -V -5m:+90d -O no-agent-forwarding -O no-x11-forwarding -O no-port-forwarding` (port forwarding withheld by default; enable later only if a test proves it is needed). |
| TRUST-12 | **MUST** configure sshd with `TrustedUserCAKeys`, `AuthorizedPrincipalsFile` per binding principal, and `RevokedKeys` pointing to a KRL. |
| TRUST-13 | **MUST** add renewal through `wd-renew`: `authorized_keys` entries `restrict,command="wraithdock-node renew <client_id>" <enrollment_pubkey>`. Renewal signs a new cert **only for the registered login key**, even when the previous cert has expired. |
| TRUST-14 | **MUST** renew from the client once 50 % of validity has passed, on resume/network-change events, and on demand (`wraithdock ssh`). Report clock skew > 2 min as its own failure state. |
| TRUST-15 | **MUST** assign each binding a unique principal `wd-<client_id8>` so a single binding can be revoked. |

## Requirements — revocation and unbinding

| ID | Requirement |
| --- | --- |
| TRUST-16 | **MUST** revoke a binding with `wraithdock-node revoke <client_id>` (console or an authenticated admin), which removes the renewal key and principal and adds the login key to the KRL. It persists across reboot. |
| TRUST-17 | **MUST** have client `unbind` try remote self-revocation over the renewal account (`revoke-self`). When offline, it records `pending-revocation` and retries. Local data is removed immediately. |
| TRUST-18 | **MUST** state in the docs and UI that revocation does not end existing SSH sessions, and offer an explicit "terminate sessions of binding" action. |
| TRUST-19 | **MUST** reject a host key mismatch for a known UUID, with no automatic replacement. Recovery is an explicit re-bind with fingerprint verification. |

## Acceptance criteria (adversarial; all automated against real sshd)

- **AC-1** The enrollment account cannot get a PTY, shell, port/agent/X11 forwarding, a subsystem (`sftp`) or a non-forced command. Each attempt is tested and fails.
- **AC-2** A code is single use; after expiry it fails; the 6th attempt closes the window; it never appears in journal, process list or TXT records (scan).
- **AC-3** A spoofed node (same UUID and name, different host key) is rejected before any code is sent.
- **AC-4** An expired cert gets renewed with no user action. A renewal attempt for a different login key is refused.
- **AC-5** After revocation and node reboot: login and renewal both fail with distinct, correctly reported client states.
- **AC-6** Plain `ssh wd-<name>`, `sftp`, `git clone wd-<name>:repo` and `xpra attach ssh://wd-<name>/N` all work with the issued credentials.
- **AC-7** Replay a captured enrollment request with a used code: refused.
- **AC-8** A pre-bound stick boots in QEMU, and the creating client reaches `ONLINE` and opens a terminal with no pairing step. A second client binds through the normal pairing flow.

## Open questions

1. PAM verifier vs `AuthorizedKeysCommand`-based token flow. PAM is the README's choice. Confirm that `pam_exec` exposes the keyboard-interactive response on the Arch sshd build.
2. Sudo rule vs socket-activated helper for the signer. *Recommendation:* socket-activated `wraithdock-signer.socket` reachable only by `wd-enroll`/`wd-renew` (SO_PEERCRED check). This removes the dependency on sudo.
3. Certificate validity default: 90 days (README), so nodes moved around for weeks stay usable. Should it be configurable per binding?
