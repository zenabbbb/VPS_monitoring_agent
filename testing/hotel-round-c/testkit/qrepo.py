"""Apply a release branch to a copy of vpsmon's code repo the way vpsmon records it: only files vpsmon tracks
(no vendor/ or x509/), Windows line endings like the deployed copy, one commit whose message is just the time.
usage: qrepo.py <hotel repo> <branch> <target repo> <ISO time UTC>"""
import os, subprocess, sys

src, branch, dst, at = sys.argv[1:5]
skip = ("vendor/", "x509/")
out = subprocess.run(["git", "-C", src, "diff", "--name-status", "--no-renames", "main", branch],
                     capture_output=True, text=True, check=True).stdout
for line in out.splitlines():
    status, path = line.split("\t", 1)
    if path.startswith(skip):
        continue
    full = os.path.join(dst, *path.split("/"))
    if status == "D":
        if os.path.exists(full):
            os.remove(full)
        continue
    data = subprocess.run(["git", "-C", src, "show", f"{branch}:{path}"], capture_output=True, check=True).stdout
    data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(data)
env = dict(os.environ, GIT_AUTHOR_DATE=at, GIT_COMMITTER_DATE=at)
g = ["git", "-C", dst, "-c", "safe.directory=*", "-c", "core.autocrlf=false", "-c", "user.name=vpsmon", "-c", "user.email=vpsmon@localhost"]
subprocess.run(g + ["add", "-A"], check=True, env=env)
subprocess.run(g + ["commit", "-q", "-m", at[:16].replace("T", " ")], check=True, env=env)
print(subprocess.run(g + ["log", "--format=%h %s %an", "-3"], capture_output=True, text=True).stdout)
