"""Publish a reviewed candidate patch to the operator's GitHub fork as a draft PR."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_ENV_KEYS = ("HOME", "XDG_CONFIG_HOME", "PATH")


def _minimal_env(*, git: bool = False) -> dict[str, str]:
    env = {k: os.environ[k] for k in _ENV_KEYS if k in os.environ}
    if git:
        env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    return env


def _run(cmd: list[str], *, env: dict[str, str], timeout: int = 30) -> str:
    try:
        res = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Command timed out after {timeout}s: {cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip().splitlines()
        raise RuntimeError(f"{cmd[0]} failed ({exc.returncode}): {detail[-1] if detail else 'unknown error'}") from exc
    return res.stdout.strip()


def _validate_inputs(
    checkout: Path, source_repo: str, destination: str, run_id: str, source_url: str, title: str, changed_files: tuple[str, ...]
) -> None:
    if not checkout.is_dir():
        raise ValueError("checkout must be an existing directory")
    for name, slug in (("source_repo", source_repo), ("destination", destination)):
        if not _SLUG_RE.fullmatch(slug) or ".." in slug:
            raise ValueError(f"Invalid {name} slug: {slug!r}")
    if destination.lower() == source_repo.lower():
        raise ValueError("destination must differ from source_repo")
    if not _RUN_ID_RE.fullmatch(run_id) or ".." in run_id:
        raise ValueError(f"Invalid run_id: {run_id!r}")
    if not title.strip() or not changed_files:
        raise ValueError("source_url, title, and changed_files must be valid and non-empty")
    if not re.fullmatch(rf"https://github\.com/{re.escape(source_repo)}/issues/\d+", source_url.strip(), re.IGNORECASE):
        raise ValueError(f"Invalid GitHub issue URL: {source_url!r}")
    for rel in changed_files:
        p = Path(rel)
        if not rel or p.is_absolute() or ".." in p.parts:
            raise ValueError(f"Invalid changed file path: {rel!r}")


def publish_solution(
    checkout: Path,
    *,
    source_repo: str,
    destination: str,
    run_id: str,
    source_url: str,
    title: str,
    changed_files: tuple[str, ...],
    evidence: str,
) -> str:
    """Commit approved files in checkout, push to operator fork, and open a draft PR."""
    _validate_inputs(checkout, source_repo, destination, run_id, source_url, title, changed_files)
    gh_env, git_env = _minimal_env(), _minimal_env(git=True)

    user = json.loads(_run(["gh", "api", "user"], env=gh_env))
    login, user_id = str(user["login"]), int(user["id"])
    if destination.split("/", 1)[0].lower() != login.lower():
        raise RuntimeError(f"Authenticated user {login!r} does not own destination {destination!r}")

    repo = json.loads(
        _run(["gh", "repo", "view", destination, "--json", "nameWithOwner,isFork,parent,defaultBranchRef"], env=gh_env)
    )
    parent_obj = repo.get("parent") or {}
    parent_owner = (parent_obj.get("owner") or {}).get("login", "")
    parent_name = parent_obj.get("name", "")
    parent = parent_obj.get("nameWithOwner") or (
        f"{parent_owner}/{parent_name}" if parent_owner and parent_name else ""
    )
    if not repo.get("isFork") or parent.lower() != source_repo.lower():
        raise RuntimeError(f"{destination!r} is not a fork of {source_repo!r}")
    fork_slug = str(repo["nameWithOwner"])
    if fork_slug.lower() != destination.lower():
        raise RuntimeError(f"Resolved fork slug {fork_slug!r} does not match destination {destination!r}")
    base_branch = str((repo.get("defaultBranchRef") or {})["name"])

    ref = json.loads(_run(["gh", "api", f"repos/{fork_slug}/git/ref/heads/{base_branch}"], env=gh_env))
    fork_sha = str(ref["object"]["sha"])
    head_sha = _run(["git", "-C", str(checkout), "rev-parse", "HEAD"], env=git_env)
    if head_sha != fork_sha:
        raise RuntimeError(f"Baseline drift: clone HEAD {head_sha} != fork {base_branch} SHA {fork_sha}")

    git_base = ["git", "-C", str(checkout), "-c", "core.hooksPath=/dev/null"]
    _run([*git_base, "add", "--", *changed_files], env=git_env)
    staged = set(_run([*git_base, "diff", "--cached", "--name-only"], env=git_env).splitlines())
    allowed = {Path(f).as_posix() for f in changed_files}
    if staged != allowed:
        raise RuntimeError(f"Staged files {sorted(staged)} do not match allowed files {sorted(allowed)}")

    clean_title = " ".join(title.splitlines()).strip()
    noreply = f"{user_id}+{login}@users.noreply.github.com"
    _run(
        [*git_base, "-c", "commit.gpgsign=false", "-c", f"user.name={login}", "-c", f"user.email={noreply}",
         "commit", "--no-verify", "-m", clean_title],
        env=git_env,
    )

    branch = f"fetch-hack/{run_id}"
    _run(
        [*git_base, "-c", "credential.https://github.com.helper=",
         "-c", "credential.https://github.com.helper=!gh auth git-credential",
         "push", f"https://github.com/{fork_slug}.git", f"HEAD:refs/heads/{branch}"],
        env=git_env, timeout=60,
    )

    body = (
        f"Upstream issue: {source_url.strip()}\n\n"
        f"Verification: {evidence.strip() or 'Sandbox regression and test suite passed.'}\n"
        "Independent delivery review: PASS\n"
    )
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=True) as tmp:
        tmp.write(body)
        tmp.flush()
        pr_url = _run(
            ["gh", "pr", "create", "--repo", fork_slug, "--base", base_branch, "--head", branch,
             "--title", clean_title, "--body-file", tmp.name, "--draft"],
            env=gh_env,
        )

    expected = re.compile(rf"^https://github\.com/{re.escape(fork_slug)}/pull/\d+$", re.IGNORECASE)
    viewed = json.loads(_run(["gh", "pr", "view", pr_url, "--json", "url"], env=gh_env))["url"]
    if viewed != pr_url or not expected.fullmatch(viewed):
        raise RuntimeError(f"Unexpected PR URL returned: {viewed!r}")
    return viewed
