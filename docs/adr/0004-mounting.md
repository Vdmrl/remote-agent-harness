# 0004 — Reverse SFTP and SSHFS workspace

Status: Accepted, 2026-11-20.

## Decision

Add a live `mount` workspace mode to the existing v0 session API. The original `seed` workspace remains the default for fixture upload and replay.

1. The authenticated Gateway forwards a mount provision request through Harness and Sandbox Manager. Mount Manager issues a short-lived session token, SSH port and pinned public host key. The token permits one outbound SSH connection and one dynamically allocated reverse listener bound to the manager's loopback interface.
2. The client listens for SFTP on its own loopback interface and opens the SSH connection to Mount Manager. The reverse listener carries traffic to the client's SFTP server. This connection direction supports clients behind NAT. The attach request supplies the ephemeral SFTP host key for SSHFS to verify.
3. Mount Manager runs SSHFS in the foreground and waits for the FUSE mount. Its daemon-native `MOUNT_ROOT` is bound to `/mounts:rshared`. When `/mounts/<session-id>` appears as `fuse.sshfs`, the Docker daemon can bind that point into the worker as `/work:rslave`. Sandbox Manager checks that the worker sees `fuse.sshfs` before accepting the attachment.
4. Only Mount Manager has `SYS_ADMIN` and `/dev/fuse`. Sandbox Manager owns Docker lifecycle operations. The worker remains UID/GID `10001:10001`, with a read-only root filesystem, all capabilities dropped, no-new-privileges and no network. In `ro`, both SSHFS and the Docker bind are read-only as well as the SFTP export.

The client-side SFTP jail confines operations to the chosen directory. It rejects traversal, symbolic links, Windows reparse points, hardlinked files, and special files. `.git`, `.rah`, `.env` and `.env.*` are hidden from listings and denied, including within nested directories. In `ro`, mutation requests return SFTP permission denied. In `rw`, changes are immediately visible after the writing operation closes. Concurrent edits follow filesystem semantics. A disconnect during an in-place write can leave a partial write.

SSHFS disables directory, metadata and page caching. Both SSH layers use three-second keepalives with two missed responses allowed. Release, cancellation, execution timeout or tunnel loss detach the mount and close the connection. Mount Manager removes the empty point and notifies Sandbox Manager on disconnect. Sandbox Manager removes the worker and clears mounted operation results. The mount path contains no server-side fixture snapshot. File contents read during a run can enter transient tool results and the configured model conversation.

## Alternatives

| Design | Consequence |
|---|---|
| Custom FUSE over RPC | Full control over authorization and consistency. Requires implementing filesystem operations, permissions, metadata, error mapping and reconnection across two processes. |
| WebDAV with rclone mount | HTTP transport and broad tooling. rclone's VFS cache and WebDAV's filesystem semantics require extra work to enforce immediate visibility and avoid local staging of writes. |
| Reverse SFTP with SSHFS | Reuses OpenSSH, AsyncSSH and Linux FUSE. The limited SFTP surface and read-only checks remain on the client. Requires a daemon-native shared root and FUSE on the server. |

## Host requirements

Native Linux requires a shared mount root on the daemon host and an available `/dev/fuse`. Docker Desktop compatibility is specific to the backend. The Windows WSL2 backend used here shares a path created in the Linux daemon's filesystem. Windows host filesystem paths are outside the tested configuration.

Use TLS or a trusted tunnel for API access when the machines differ. The API delivers the initial SSH identity and its trust starts at the authenticated API connection.

## Verification

The live Docker suite checks both directions, Docker bind permissions, protected paths, tunnel loss during worker I/O, and removal of the worker and the mount point. The measurements in [mount-bench.json](../../results/mount-bench.json) use the Windows client and Linux worker on the same Docker Desktop host. Each operation has ten raw timings taken inside the worker. Median and nearest-rank p95 exclude control-plane calls and process startup. The native Linux CI job prepares its own shared mount root and runs the same live suite.
