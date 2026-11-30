"""Manage the devgate block inside /etc/hosts (idempotent, never touches
anything outside the marked block)."""

from __future__ import annotations

import os
import socket
import subprocess
import tempfile

HOSTS = "/etc/hosts"
BEGIN = "# BEGIN devgate managed"
END = "# END devgate managed"


def render_block(domains):
    lines = [BEGIN, "# 由 devgate 维护，块外内容不会被改动"]
    lines += ["127.0.0.1 %s" % d for d in domains]
    lines.append(END)
    return "\n".join(lines)


def current(path: str = HOSTS) -> str:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except PermissionError:
        raise SystemExit("读 %s 权限不足，请用 sudo 运行" % path)


def strip_block(text: str) -> str:
    out, skipping = [], False
    for line in text.splitlines():
        if line.strip() == BEGIN:
            skipping = True
            continue
        if line.strip() == END:
            skipping = False
            continue
        if not skipping:
            out.append(line)
    return "\n".join(out).rstrip("\n") + "\n"


def desired(domains, path: str = HOSTS) -> str:
    base = strip_block(current(path))
    return base + "\n" + render_block(domains) + "\n"


def in_sync(domains, path: str = HOSTS) -> bool:
    text = current(path)
    return render_block(domains) in text


def sync(domains, path: str = HOSTS, dry_run: bool = False) -> bool:
    """Write the block. Needs root for /etc/hosts; uses sudo interactively."""
    if in_sync(domains, path):
        return True
    content = desired(domains, path)
    if dry_run:
        print(content)
        return True
    fd, tmp = tempfile.mkstemp(prefix="devgate-hosts-")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.chmod(tmp, 0o644)
    try:
        subprocess.run(["sudo", "cp", tmp, path], check=True)
        subprocess.run(["sudo", "dscacheutil", "-flushcache"], check=False)
    except OSError as exc:
        # 常见于 agent / 沙箱环境：拿不到 tty，sudo 直接被拒
        print("无法调用 sudo（%s）" % exc)
        print("请在 Terminal.app 里手动运行：devgate hosts sync")
        return False
    finally:
        os.unlink(tmp)
    return in_sync(domains, path)


def resolves(domain: str) -> bool:
    try:
        return socket.gethostbyname(domain) == "127.0.0.1"
    except OSError:
        return False
