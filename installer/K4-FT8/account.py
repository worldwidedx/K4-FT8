"""Reuse the K4 mapper's restricted identity without changing its home or grants."""
import grp
import os
from pathlib import Path
import pwd
import shutil
import subprocess


USER = "k4user"
HOMES = ("/nonexistent", "/opt/k4-user-mapper/home")
SHELLS = ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false", "/usr/bin/false")


def _locked():
    # Request only the status flag. Never open shadow or obtain a login hash.
    tool = shutil.which("passwd")
    if not tool:
        raise RuntimeError("Cannot check the k4user lock status on this target.")
    result = subprocess.run([tool, "-S", USER], env=dict(os.environ, LC_ALL="C"),
                            stdout=subprocess.PIPE, text=True)
    return result.returncode == 0 and result.stdout.split()[:2] in ([USER, "L"], [USER, "LK"])


def lookup_account():
    """Return the existing limited identity, or None if it is absent."""
    try:
        account = pwd.getpwnam(USER)
    except KeyError:
        return None

    uid, gid = account.pw_uid, account.pw_gid
    try:
        suitable = (account.pw_name == USER and uid > 0 and gid > 0
                    and account.pw_dir in HOMES and account.pw_shell in SHELLS
                    and pwd.getpwuid(uid).pw_name == USER
                    and grp.getgrnam(USER).gr_gid == gid
                    and grp.getgrgid(gid).gr_name == USER
                    and set(os.getgrouplist(USER, gid)) == {gid}
                    and _locked())
    except KeyError:
        suitable = False
    if not suitable:
        raise RuntimeError("Existing k4user is not a locked, limited K4 service account. "
                           "The installer will not change or use it.")
    return account


def _offline():
    return (os.geteuid() == 0 and Path(__file__).resolve().parent == Path("/run/k4-ft8-installer")
            and not Path("/run/systemd/private").exists())


def ensure_account():
    """Create a non-login system identity once, only inside the offline target."""
    account = lookup_account()
    if account is not None:
        return account
    if not _offline():
        raise RuntimeError("Use the FT8/FT4 installer on the SystemRescue USB.")
    try:
        grp.getgrnam(USER)
    except KeyError:
        pass
    else:
        raise RuntimeError("A group named k4user already exists without its service account.")
    tool = shutil.which("useradd")
    shell = next((path for path in SHELLS if os.access(path, os.X_OK)), None)
    if not tool or not shell or not shutil.which("passwd"):
        raise RuntimeError("The K4 is missing a tool required to create a locked service account.")
    subprocess.run([tool, "--system", "--user-group", "--no-create-home",
                    "--home-dir", "/nonexistent", "--shell", shell,
                    "--password", "!", USER], check=True)
    account = lookup_account()
    if account is None:
        raise RuntimeError("Could not verify the new k4user service account.")
    return account
