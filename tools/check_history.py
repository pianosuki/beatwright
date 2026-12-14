"""Check Beatwright commit messages and the signed history ready to push."""

import argparse
import os
import re
import subprocess
from pathlib import Path

TYPES = "feat|fix|perf|refactor|test|docs|build|ci|chore"
SCOPES = "beatwright|engine|author|compiler|project|preview|playback|lyrics|osu|video|web|cli|examples|repo|tools"
HEADER = re.compile(rf"(?P<type>{TYPES})\((?:{SCOPES})\)!?: (?P<summary>[a-z].*)")
SIGNOFF = re.compile(r"Signed-off-by: .+ <[^<>\s]+@[^<>\s]+>")
TRAILER = re.compile(r"(?:[A-Za-z][A-Za-z-]*: |BREAKING CHANGE: |(?:Fixes|Closes|Refs) #)")
REVERT = re.compile(r"This reverts commit [0-9a-f]{40}(?:[0-9a-f]{24})?\.")


def message_errors(message: str, *, author: str | None = None) -> list[str]:
    """Report commit message and sign-off violations."""
    lines = [line for line in message.strip("\n").splitlines() if not line.startswith("#")]
    if not lines:
        return ["commit message is empty"]
    errors = []
    subject, *rest = lines
    header = HEADER.fullmatch(subject.removeprefix("revert: "))
    if not header or len(subject) > 72 or subject.endswith("."):
        errors.append("use type(scope): imperative summary, at most 72 characters")
    if not rest or rest[0]:
        errors.append("leave a blank line after the subject")
    if not SIGNOFF.fullmatch(lines[-1]):
        errors.append("end the message with a DCO sign-off (git commit -s)")
    elif (
        author and f"Signed-off-by: {author}" not in "\n".join(lines).split("\n\n")[-1].splitlines()
    ):
        errors.append("include a DCO sign-off that matches the commit author")
    body = [line for line in lines[2:] if line.strip() and not TRAILER.match(line)]
    if subject.startswith("revert: "):
        if len(body) < 2 or not REVERT.fullmatch(body[0]):
            errors.append("give the full original commit ID and a reason for the revert")
    elif header and header["type"] not in {"docs", "chore"} and not body:
        errors.append("explain why the change belongs in the commit")
    return errors


def git(*arguments: str) -> bytes:
    """Run Git and return its raw output."""
    return subprocess.check_output(["git", *arguments])


def commit_id(ref: str) -> str | None:
    """Resolve a Git reference to a commit ID, or None when it is absent."""
    try:
        return (
            git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()
        )
    except subprocess.CalledProcessError:
        return None


def check_range(head: str, base: str, verify_signatures: bool) -> int:
    """Check messages, sign-offs, and SSH signatures in the selected range."""
    resolved_head = commit_id(head)
    if resolved_head is None:
        print(f"unknown head: {head}")
        return 1
    resolved_base = commit_id(base) if base and set(base) != {"0"} else None
    if base and set(base) != {"0"} and resolved_base is None:
        print(f"base {base} is not in this history; checking {resolved_head[:12]} only")
    revision = f"{resolved_base}..{resolved_head}" if resolved_base else resolved_head
    commits = git("rev-list", "--reverse", revision).decode().splitlines()
    failures = 0
    for commit in commits:
        headers, _, message = git("cat-file", "commit", commit).partition(b"\n\n")
        author = next(line[7:] for line in headers.splitlines() if line.startswith(b"author "))
        identity = author.rsplit(b" ", 2)[0].decode()
        errors = message_errors(message.decode(), author=identity)
        if headers.count(b"\nparent ") > 1:
            errors.append("keep the history linear")
        if b"\ngpgsig -----BEGIN SSH SIGNATURE-----\n" not in headers:
            errors.append("sign the commit with an SSH key")
        elif verify_signatures and subprocess.call(["git", "verify-commit", commit]):
            errors.append("signature verification failed")
        for error in errors:
            print(f"{commit[:12]}: {error}")
        failures += bool(errors)
    if not failures:
        print(f"Checked {len(commits)} commits")
    return int(bool(failures))


def main() -> int:
    """Run the commit-message hook or inspect a range of release commits."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--message", type=Path)
    parser.add_argument("--head", default=os.environ.get("HISTORY_HEAD") or "HEAD")
    parser.add_argument("--base", default=os.environ.get("HISTORY_BASE") or "")
    parser.add_argument("--verify-signatures", action="store_true")
    args = parser.parse_args()
    if args.message:
        errors = message_errors(args.message.read_text(encoding="utf-8"))
        for error in errors:
            print(error)
        return int(bool(errors))
    return check_range(args.head, args.base, args.verify_signatures)


if __name__ == "__main__":
    raise SystemExit(main())
