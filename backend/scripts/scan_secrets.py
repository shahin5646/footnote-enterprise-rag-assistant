"""Scan full git history blobs for secret patterns without printing any matched values."""

from __future__ import annotations

import collections
import re
import subprocess

PATTERNS: dict[str, re.Pattern[str]] = {
    "openai_sk": re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    "jwt_token": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "db_url_creds": re.compile(r"postgres(?:ql)?(?:\+\w+)?://[^:\s]+:[^@\s]+@[^\s\"'`]+"),
    "redis_url_creds": re.compile(r"redis(?:s)?://[^:\s]*:[^@\s]+@[^\s\"'`]+"),
    "langfuse_sk": re.compile(r"\bsk-lf-[A-Za-z0-9_-]{10,}"),
    "langfuse_pk": re.compile(r"\bpk-lf-[A-Za-z0-9_-]{10,}"),
    "supabase_pat": re.compile(r"\bsbp_[A-Za-z0-9]{20,}"),
    "supabase_secret": re.compile(r"\bsb_secret_[A-Za-z0-9_-]{10,}"),
    "aws_akid": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private_key_pem": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
}

# Only local defaults, example templates, and test fixtures are allowlisted.
ALLOWLIST_FRAGMENTS = (
    "example.com",
    "your-",
    "placeholder",
    "localhost",
    "footnote_test",
    "postgres:postgres@",
    "127.0.0.1",
    "test-jwt",
    "dummy",
    "fake",
    "sk-test",
    "sk-mock",
    "sk-prod",
    "sk-secret",
)


def main() -> None:
    """Scan all reachable git commits and print aggregate match counts and paths only."""
    revs = subprocess.check_output(["git", "rev-list", "--all"], text=True).splitlines()
    env_files = subprocess.check_output(
        ["git", "log", "--all", "--name-only", "--pretty=format:", "--", "*.env*", "**/.env*"],
        text=True,
    ).splitlines()
    tracked_env = sorted({p.strip() for p in env_files if p.strip()})

    seen_blobs: set[tuple[str, str]] = set()
    total_counts: collections.Counter[str] = collections.Counter()
    non_placeholder_counts: collections.Counter[str] = collections.Counter()
    all_paths: dict[str, set[str]] = collections.defaultdict(set)
    flagged_paths: dict[str, set[str]] = collections.defaultdict(set)

    for rev in revs:
        ls_out = subprocess.check_output(["git", "ls-tree", "-r", rev], text=True)
        for line in ls_out.splitlines():
            meta, path = line.split("\t", 1)
            blob = meta.split()[2]
            if (blob, path) in seen_blobs:
                continue
            seen_blobs.add((blob, path))
            raw = subprocess.check_output(["git", "cat-file", "-p", blob])
            text = raw.decode("utf-8", errors="ignore")
            for pname, pat in PATTERNS.items():
                for match in pat.finditer(text):
                    total_counts[pname] += 1
                    all_paths[pname].add(path)
                    candidate = match.group(0).lower()
                    if not any(frag in candidate for frag in ALLOWLIST_FRAGMENTS):
                        non_placeholder_counts[pname] += 1
                        flagged_paths[pname].add(path)

    print(f"commits_scanned={len(revs)} unique_blob_path_pairs={len(seen_blobs)}")
    print(f"env_paths_in_history={tracked_env}")
    for pname in sorted(PATTERNS):
        print(
            f"{pname}: total_matches={total_counts[pname]} "
            f"non_placeholder_matches={non_placeholder_counts[pname]} "
            f"paths={sorted(all_paths[pname])} "
            f"flagged_paths={sorted(flagged_paths[pname])}"
        )


if __name__ == "__main__":
    main()
