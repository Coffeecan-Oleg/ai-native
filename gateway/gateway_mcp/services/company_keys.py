"""Company-only grants. The service reads a private, atomically replaced hash file."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time

MAX_DAYS = 90
MAX_BYTES = 16384
TOKEN = re.compile(r"akmco1_[A-Za-z0-9_-]{43}")


def load(path):
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("An absolute company policy file is required")
    with path.open("rb") as stream:
        if os.name == "posix" and os.fstat(stream.fileno()).st_mode & 0o022:
            raise ValueError("Policy must not be writable by group or others")
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Oversized company policy")
    data = json.loads(raw.decode("utf-8"))
    validate(data)
    return data


def validate(data):
    fields = {"version", "tokens", "bundled", "owner_publications", "exclude", "company"}
    if not isinstance(data, dict) or set(data) - {"packages", "skill_tokens"} != fields or type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("Unknown company policy")
    packages = data.get("packages", {})
    if not isinstance(packages, dict) or any(
        not isinstance(k, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", k)
        or not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v)
        for k, v in packages.items()
    ):
        raise ValueError("Invalid package approvals")
    if any(type(data[k]) is not bool for k in ("bundled", "owner_publications")):
        raise ValueError("Explicit sharing flags required")
    if not isinstance(data["exclude"], list) or not all(
        isinstance(s, str) and re.fullmatch(r"[a-z0-9_-]{1,128}", s) for s in data["exclude"]
    ):
        raise ValueError("Invalid exclusion")
    if not isinstance(data["company"], str) or len(data["company"]) > 2500:
        raise ValueError("Invalid approved summary")
    for grants in (data["tokens"], data.get("skill_tokens", [])):
        if not isinstance(grants, list) or len(grants) > 2:
            raise ValueError("At most two grants per profile during rotation")
    ids = set()
    for g in data["tokens"] + data.get("skill_tokens", []):
        if not isinstance(g, dict) or set(g) != {"sha256", "issued", "expires"}:
            raise ValueError("Invalid grant")
        if not isinstance(g["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", g["sha256"]):
            raise ValueError("Invalid digest")
        key = g["sha256"][:16]
        if (key in ids or type(g["issued"]) is not int or type(g["expires"]) is not int
                or not 0 < g["expires"] - g["issued"] <= MAX_DAYS * 86400):
            raise ValueError("Duplicate or invalid grant")
        ids.add(key)


def authorize(policy, authorization):
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not TOKEN.fullmatch(value):
        return None
    digest = hashlib.sha256(value.encode("ascii")).hexdigest()
    now = time.time()
    for grant in policy["tokens"] + policy.get("skill_tokens", []):
        if hmac.compare_digest(grant["sha256"], digest) and grant["issued"] <= now < grant["expires"]:
            return digest[:16]
    return None


def skills_only(policy, key):
    """Only treat explicitly listed existing company keys as full company grants."""
    return not any(hmac.compare_digest(g["sha256"][:16], key) for g in policy["tokens"])


def update(path, *, revoke=None, output=None, days=30, skill_access=False):
    """Run on the host. A new secret is written once outside the mounted directory."""
    if (revoke is None) == (output is None):
        raise ValueError("Choose issue or revoke")
    if type(skill_access) is not bool:
        raise ValueError("Invalid grant profile")
    bucket = "skill_tokens" if skill_access else "tokens"
    lock = path.with_suffix(path.suffix + ".lock")
    with lock.open("x") as guard:
        try:
            policy = load(path)
            now = int(time.time())
            if revoke is not None:
                before = policy.get(bucket, [])
                policy[bucket] = [g for g in before if g["sha256"][:16] != revoke]
                if len(before) == len(policy[bucket]):
                    raise ValueError("Grant not found")
                if skill_access and not policy[bucket]:
                    del policy[bucket]
                receipt = {"revoked": revoke}
            else:
                if not output.is_absolute() or output.resolve().is_relative_to(path.parent.resolve()):
                    raise ValueError("Choose an absolute private output outside the mounted directory")
                policy[bucket] = [g for g in policy.get(bucket, []) if g["expires"] > now]
                value = "akmco1_" + secrets.token_urlsafe(32)
                digest = hashlib.sha256(value.encode("ascii")).hexdigest()
                expires = now + days * 86400
                policy[bucket].append({"sha256": digest, "issued": now, "expires": expires})
                receipt = {"issued": digest[:16], "expires": expires}
            validate(policy)
            encoded = (json.dumps(policy, ensure_ascii=False, indent=2) + "\n").encode()
            if len(encoded) > MAX_BYTES:
                raise ValueError("Oversized company policy")
            original = path.stat()
            temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
            try:
                with temp:
                    if os.name == "posix":
                        os.fchown(temp.fileno(), original.st_uid, original.st_gid)
                        os.fchmod(temp.fileno(), stat.S_IMODE(original.st_mode) & 0o640)
                    temp.write(encoded)
                    temp.flush()
                    os.fsync(temp.fileno())
                if output is not None:
                    fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    with os.fdopen(fd, "w", encoding="ascii") as dest:
                        dest.write(value)
                        dest.flush()
                        os.fsync(dest.fileno())
                os.replace(temp.name, path)
                return receipt
            finally:
                Path(temp.name).unlink(missing_ok=True)
        finally:
            guard.close()
            lock.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--issue-to", type=Path)
    choice.add_argument("--revoke", metavar="ID")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--skills-only", action="store_true", help="Issue or revoke only in the skills profile")
    args = parser.parse_args()
    print(json.dumps(update(args.policy, revoke=args.revoke, output=args.issue_to, days=args.days,
                            skill_access=args.skills_only)))
