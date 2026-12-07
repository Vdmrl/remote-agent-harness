# Mount Manager

`src/rah/mount_manager.py` accepts per-session reverse SSH tunnels and mounts client directories with SSHFS. It shares the mount with the Worker and detaches it on release or disconnect. Built from the root Dockerfile `mount-manager` target. See [ADR 0004](../../docs/adr/0004-mounting.md).
