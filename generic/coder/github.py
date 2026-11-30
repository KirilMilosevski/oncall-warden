"""The GitHub side of the gate: the App's JWT, the REST calls with the App token, a pull request's CI results,
and the token-carrying git commands."""
import base64
import json
import os
import subprocess
import urllib.error
import urllib.request

import ci_text
from common import Problem, clean, git

API = "https://api.github.com"
# CI failures. Only a pull_request run is read: a push, deploy, schedule or pull_request_target run can
# print things a PR run does not, and none of them is a PR's to fix.
CI_EVENT = "pull_request"
CI_FAILED = ("failure", "timed_out", "startup_failure")
MAX_CI_CHECKS = 3
READ = {"actions": "read", "contents": "read", "pull_requests": "read"}
WRITE = {"contents": "write", "pull_requests": "write"}


def git_with_token(token, repo, *args):
    """The token goes in the child's environment only, so it is never in a command line."""
    header = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": "1",
           "GIT_CONFIG_KEY_0": "http.extraHeader", "GIT_CONFIG_VALUE_0": f"Authorization: Basic {header}"}
    done = git(repo, *args, env=env)
    if done.returncode:
        raise Problem(f"git {args[0]} exited {done.returncode}.")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib copies the Authorization header to the new host; the gate follows by hand.


NO_REDIRECT = urllib.request.build_opener(_NoRedirect)


def open_no_redirect(request, timeout):
    return NO_REDIRECT.open(request, timeout=timeout)


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt(app_id, key, now):
    signing = ".".join(b64url(json.dumps(part, separators=(",", ":")).encode()) for part in (
        {"alg": "RS256", "typ": "JWT"}, {"iat": int(now) - 60, "exp": int(now) + 540, "iss": app_id}))
    signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key)], input=signing.encode(),
                               capture_output=True, check=True, timeout=10).stdout
    return f"{signing}.{b64url(signature)}"


def gh(method, path, token, body=None, missing_ok=False):
    request = urllib.request.Request(
        API + path, method=method, data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "hermes-coder-gate"})
    try:
        with open_no_redirect(request, 30) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        if missing_ok and error.code == 404:
            return None
        if 300 <= error.code < 400:
            raise Problem(f"GitHub answered {method} {path} with a redirect ({error.code}), which the gate "
                          "does not follow: the token would go to the new address.") from None
        raise Problem(f"GitHub answered {error.code} to {method} {path}.") from None


def job_log(repo, job_id, token):
    """The end of a job's failed step. GitHub answers with a redirect to a signed download URL, which is
    fetched without the App token."""
    request = urllib.request.Request(API + f"/repos/{repo}/actions/jobs/{job_id}/logs", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "hermes-coder-gate"})
    try:
        open_no_redirect(request, 30).close()
        return ["(GitHub sent the log without a redirect, which the gate does not expect)"]
    except urllib.error.HTTPError as error:
        location = error.headers.get("Location", "") if error.code in (301, 302, 303, 307, 308) else ""
        error.close()
        if not location.startswith("https://"):
            return [f"(GitHub answered {error.code} for the log)"]
    except OSError:
        return ["(the log could not be fetched)"]
    try:
        with urllib.request.urlopen(urllib.request.Request(location, headers={"User-Agent": "hermes-coder-gate"}),
                                    timeout=30) as stream:
            return ci_text.log_excerpt(stream)
    except OSError:
        return ["(the log could not be fetched)"]


def ci_failures(repo, sha, token):
    """The failed jobs of the pull_request runs on one commit: state, and masked text for the card and the job."""
    runs = (gh("GET", f"/repos/{repo}/actions/runs?head_sha={sha}&event={CI_EVENT}&per_page=50", token)
            or {}).get("workflow_runs", [])
    runs = [r for r in runs if r.get("event") == CI_EVENT and r.get("head_sha") == sha]
    if not runs:
        return {"state": "none"}
    if any(r.get("status") != "completed" for r in runs):
        return {"state": "pending"}
    failed = [r for r in runs if r.get("conclusion") in CI_FAILED]
    if not failed:
        return {"state": "passing"}
    parts = []
    for run in failed:
        jobs = gh("GET", f"/repos/{repo}/actions/runs/{int(run['id'])}/jobs?filter=latest&per_page=100", token)
        for job in (jobs or {}).get("jobs", []):
            if job.get("conclusion") not in CI_FAILED or len(parts) >= MAX_CI_CHECKS:
                continue
            steps = [s.get("name", "") for s in job.get("steps") or [] if s.get("conclusion") in CI_FAILED]
            name = clean(f"{run.get('name', '')} / {job.get('name', '')}", 120)
            step = f" (step: {clean(steps[0], 100)})" if steps else ""
            lines = job_log(repo, int(job["id"]), token) if steps else []
            parts.append(f"- {name}{step}\n" + ("\n".join(lines) if lines else "(no log: the job did not run a step)"))
    if not parts:
        parts = [f"- {clean(r.get('name', ''), 120)}: {clean(r.get('conclusion', ''), 40)}" for r in failed[:MAX_CI_CHECKS]]
    return {"state": "failing", "text": ci_text.ci_text(parts)}
