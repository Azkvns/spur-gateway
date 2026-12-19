# Native runtime migration (in progress)

The native implementation is not yet a Windows desktop distribution. Use the
existing Docker installation for the complete gateway feature set. There are no
installer, service, tray, or system proxy integration artifacts in this change.

## Architecture and migration plan

The Python supervisor in `spur_gateway/runtime.py` shares the existing VLESS,
Reality and XHTTP subscription renderer with Docker. It owns a single child
process, with file locking, validated atomic configuration replacement, loopback
listeners and bounded exponential restart delay. Only the child process handle
is used for termination. A bearer authenticated loopback control endpoint exposes
status and stop operations; requests with an Origin header are rejected.

Migration steps still required before acceptance:

1. Port the Bash selection policy, health probes, subscription refresh, pin,
   persistent lock, allowlist, failover and soft rotation into shared Python modules.
2. Adapt the existing web administrator to those modules; implement graphical
   onboarding, settings and Russian/English translations.
3. Implement Windows user proxy ownership journal and crash recovery, preserving
   PAC, bypass and automatic detection, with compare-before-restore semantics.
4. Add tray, independent autostart/autoconnect preferences, SCM service and
   cross-account IPC with Windows ACLs. The current endpoint is per-user only.
5. Produce pinned, integrity-checked sing-box-extended bundles, frozen executables,
   installers, GPL source/license handoff and signed builds when credentials exist.
6. Run real dependency and Windows integration tests, then migrate Docker onto
   the shared supervisor after behavior parity. Existing Docker scripts remain.

## Development usage

Python 3.12 or newer and a separately installed **sing-box-extended** are required.
Stock sing-box is not an approved replacement. This development runtime does not
verify binary provenance. Do not treat it as an installer.

```text
python -m spur_gateway --binary /absolute/path/to/sing-box up
python -m spur_gateway status
python -m spur_gateway logs
python -m spur_gateway down
python -m spur_gateway exec git pull
```

Configure `SPUR_SUB_URL` (HTTPS), `SOCKS_PORT`, `HTTP_PORT`, or `SPUR_MOCK=1`
using the environment, or a `settings.json` object in the data directory. Settings
from the file take precedence. `--data-dir` overrides the directory. Windows uses
`%LOCALAPPDATA%\Spur Gateway`; Unix uses `$XDG_STATE_HOME/spur-gateway` or
`~/.local/state/spur-gateway`. Files contain secrets: Windows currently inherits
the parent ACL; use only a private user directory. Unix-created JSON files use
mode 0600. The native ports are loopback-only, including Clash on port 9090.

`connected` currently means the child is alive and both inbound sockets accept
connections. It does **not** certify tunnel health or change the Windows proxy.
The supervisor discards core output to avoid accidentally recording credentials;
`runtime.log` records supervisor restart events with rotation. Use `_serve` in the
foreground for startup diagnostics. `doctor` checks default ports only. A timeout
from `up` can leave a retrying supervisor; use `status` and `down`.

## Validation and release boundary

The native CI matrix runs Python unit tests on Windows x64/ARM64, Linux x64/ARM64
and macOS Intel/Apple Silicon. It does not yet build standalone executables or
exercise a real sing-box-extended binary. Windows proxy recovery, SCM, update and
uninstall tests remain required; no release artifacts are published by this job.
Docker release workflows are unchanged.
