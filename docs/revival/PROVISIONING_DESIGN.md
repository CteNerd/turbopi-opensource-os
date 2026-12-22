# Reproducible Provisioning Design (draft)

- Status: Proposed. Revision 2 (2026-12-22) adds §9 for review remediation R08. Implements [ADR-0002](./adr/0002-ansible-provisioning-before-image-build.md). Epic E3, with security roles in E5.

## 1. Principles

1. **Idempotent and convergent.** The second run makes no changes, and `--check --diff` is always safe.
2. **Everything traceable.** Every managed file is rendered from a role template or an encrypted secret. Hand edits are drift, and drift is reported.
3. **Public/private split.** Public roles live in this repository. Private inputs come from `~/jarvis-private/` on the Mac and are never committed: vendor components (interim only), unit calibration, Wi-Fi credentials, the recovery-AP password, and pinned release keys.
4. **No surprise reboots, restarts, network changes or actuation.** The playbook never reboots, never restarts a running service and never applies network changes without an explicit authorization variable for that run (§9.3). It reports `reboot_required` and `restart_required`. It never configures a hardware backend other than `sim` unless the host is authorized for the ADR-0012 level that needs it.
5. **Safe defaults.** Boot disarmed, `sim` backends, SSH key-only, no service user with sudo.

## 2. Control node (Mac)

- Install `ansible-core` in an isolated environment (`pipx install ansible-core`), plus `ansible-lint`. **Requires owner approval** (software install on the Mac).
- Secrets: `ansible-vault` for simplicity (recommended), or `sops` with `age`. Vault password from the owner's password manager via `--ask-vault-pass`, or a helper script that reads the macOS Keychain (owner choice).

## 3. Layout

```
provision/
  ansible.cfg
  inventory/
    dev.yml                 # jarvis-dev.local (no secrets)
  group_vars/
    all.yml                 # public defaults (versions, paths, feature flags)
  host_vars/
    jarvis-dev/
      main.yml              # public per-host overrides
      vault.yml -> symlink into ~/jarvis-private/provision/jarvis-dev/vault.yml (gitignored)
  site.yml
  roles/
    base/        # apt manifest (pinned major versions), chrony, journald persistent + size cap,
                 # locale/TZ/regdom (vars), removal of nothing (Lite is minimal), apt policy
    hardware/    # config.txt managed block: dtparam=uart0=on, i2c_arm=on; serial console off UART0;
                 # udev rule /dev/jarvis-board-uart (0600 jarvis-board); reboot_required fact
    users/       # jarvis-api, jarvis-board, jarvis-updater, jarvis-ui (system, no shell, no sudo);
                 # dev user: SSH key only, sudo with password; sshd hardening drop-in
    runtime/     # /opt/jarvis/releases/<v>, current/previous symlinks; release signature verify (E5)
    config/      # /etc/jarvis/jarvis.env (template), secrets.env (vault, 0600), calibration.yaml (private)
    services/    # jarvis-board, jarvis-api, jarvis-ui, jarvis-updater units + hardening; enable, never restart
                 # unless content changed
    identity/    # first-run device key + TLS cert generation on device (never copied off) — E5
    network/     # NetworkManager profiles (home from vault, recovery AP, ethernet fallback) — E5
    private_vendor/  # OPTIONAL, interim, BENCH only: install vendor SDK from ~/jarvis-private (ADR-0008)
  tests/
    check-drift.yml         # assert no unmanaged files under managed roots; report diffs
```

## 4. Run flow

1. The DEV card is flashed by the owner (checklist Phase G, Gate G3). Raspberry Pi Imager sets the hostname, the dev user and the SSH key.
2. `ansible-playbook -i inventory/dev.yml site.yml --check --diff -K` gives a dry-run report.
3. `ansible-playbook -i inventory/dev.yml site.yml -K` converges. The playbook prints `reboot_required` if boot config changed. The owner reboots manually.
4. The second run must report `changed=0`.
5. `tests/check-drift.yml` produces the drift report.

Tags: `base`, `hardware`, `users`, `runtime`, `config`, `services`, `identity`, `network`, `private_vendor`. Network changes run only with an explicit `--tags network` **and** `-e jarvis_authorize_network=<run-id>`, because they can drop the SSH session. Ethernet or console recovery must be verified first.

## 5. Safety gates in variables

```yaml
jarvis_board_backend: sim          # sim | vendor-private | native
jarvis_allow_hardware: false       # must be true AND backend != sim to open the UART
jarvis_modes_enabled: [SIM]        # BENCH added after E1+E5; NORMAL/AUTONOMY only via signed release metadata
```

The playbook **fails** if `jarvis_allow_hardware: true` while any of these is true:
- `security_baseline_complete` is false (E5).
- `reference_preserved` is false (E1).
- The host's `jarvis_authorization_level` is below L2 (ADR-0012).
- The calibration file has `provenance: synthetic`, or `null` safety values, for the requested modes.

## 6. Config migration

The `jarvis-migrate` tool runs on the Mac. Its inputs are the E1.4 private extract. Its outputs:
- `host_vars/<host>/main.yml`: non-secret settings.
- `vault.yml`: secrets.
- `~/jarvis-private/calibration/<host>.yaml`: unit data.

Vendor-only keys are dropped and every mapping is logged. Values still marked `null` block hardware modes (interface §7).

## 7. Validation (CI and DEV)

- CI: `ansible-lint`, a syntax check, and a check-mode run against a Debian arm64 container. The `hardware` and `network` roles run in check mode only.
- DEV: two fresh-card installs give `changed=0` on the second run and an empty drift report (E3 acceptance).

## 8. Path to image building (E9)

The image builder runs the same roles in a chroot or build stage, with `identity` deferred to first boot. Private roles are excluded from public images.

## 9. Review remediation R08 (2026-12-22)

### 9.1 Secrets never reach logs or diffs
- Every task that templates, copies or reads a secret sets `no_log: true` **and** `diff: false`. This covers the vault, Wi-Fi PSKs, the recovery-AP password, tokens, HMAC keys and calibration.
- An `ansible-lint` custom rule fails CI when a task references a `vault_*` or `secret_*` variable without both settings.
- `ANSIBLE_DISPLAY_ARGS_TO_STDOUT=false`, and callback plugins that could echo variables are disabled. Ansible's `log_path` is unset, or points to private storage.
- `--check --diff` runs are safe because secret tasks suppress their diffs. CI verifies this with a canary secret that must never appear in output.

### 9.2 Target identity verification (before any change)
- The first play, `preflight`, is read-only. It runs on every invocation and **aborts the run** unless **all** of these match the inventory's expected values for that host:
  - the hostname;
  - the SSH host key fingerprint (pinned in inventory; strict host key checking on);
  - the board serial / `machine-id` recorded at enrolment (private host_vars);
  - the root filesystem UUID **and** a provisioning marker file `/etc/jarvis/target-id`, written only by an enrolment play that the owner runs once on DEV.
- **REF and RECOVERY protection.**
  - The root filesystem UUID of the reference image, which RECOVERY shares, is on a **deny-list** in public defaults (as a hash, not the raw ID).
  - Any host presenting it, or presenting the vendor image markers (vendor home tree, vendor unit files, vendor reference issue string), aborts with "reference media detected; provisioning refused". **No variable overrides this.**
  - The enrolment play also refuses these hosts.
- The inventory contains only DEV hosts. A host without a `target-id` marker can only run `enrol`, and `enrol` requires an interactive owner confirmation of the host key fingerprint.

### 9.3 Explicit authorization for disruptive actions
| Action | Required variable for the run | Default |
|---|---|---|
| Network profile changes | `jarvis_authorize_network=<run-id>` | off; tasks skipped and reported |
| Restarting any service | `jarvis_authorize_restart=<run-id>` | off; `restart_required` reported |
| Reboot | Never performed by the playbook; the owner reboots manually | — |
| Hardware backend enablement | `jarvis_allow_hardware` + the level checks of §5 | off |

The `<run-id>` must match a value the owner types at the prompt (`vars_prompt`), so a stale command line cannot authorize a later run.
