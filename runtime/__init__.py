"""comcon-node's stand-alone helper scripts (supervisor, ownership lease, boot
console, boot recovery guard, OS lifecycle probe, app-control parser). Each is
stdlib-only and loaded BY PATH by the supervisor / prestartup; the package
imports of os_lifecycle, app_control and boot_recovery_guard go through here.
Shared files of the node (core/, connection/) resolve from NODE_ROOT."""
