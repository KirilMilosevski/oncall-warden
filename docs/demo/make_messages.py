#!/usr/bin/env python3
"""Writes the demo's chat text into docs/demo/index.html, from the code that writes the real messages. All data is made up.

    python3 docs/demo/make_messages.py            rewrite the MESSAGES block
    python3 docs/demo/make_messages.py --check    exit 1 if the block is stale

Three kinds of text, marked in the block by `by`:
- "code": the output of the real function (aws_tools.alarm_text; alarm-link's link; the note gate's card and its edit after a
  tap; the coder gate's new_job, tests_report and report_head). Typed here: the note "Approved, running." and the two lines of
  the job report that say what was opened. The test's seconds read N.
- "model": what the AI words. No model runs here. The sample is written by hand, after what the real scripts and tools print
  for the made-up data (kept in FACTS). Messages that follow a layout use hermes_msg.compose.
- "you": what the person types, written by hand.
"""
import datetime as dt
import importlib.util
import json
import os
import re
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
GENERIC = HERE.parents[1] / "generic"
PAGE = HERE / "index.html"
BLOCK = re.compile(r"(/\* MESSAGES: written by make_messages\.py \*/\n).*?(\n/\* END MESSAGES \*/)", re.S)
for folder in ("lib", "aws-tools", "github-tools", "coder", "notes", "security", "scripts"):
    sys.path.insert(0, str(GENERIC / folder))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, GENERIC / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


aws_tools = load("aws-tools/aws_tools.py", "aws_tools")
gate = load("coder/gate.py", "gate")
explain = load("scripts/alarm-explain.py", "alarm_explain")
link = load("scripts/alarm-link.py", "alarm_link")
offer = load("scripts/alarm-investigate-ask.py", "alarm_investigate_ask")
investigate = load("scripts/alarm-investigate.py", "alarm_investigate")
infra_state = load("scripts/infra-state.py", "infra_state")
morning = load("scripts/chief-morning.py", "chief_morning")
github_tools = load("github-tools/github_tools.py", "github_tools")
notes_gate = load("notes/notes_gate.py", "notes_gate")
import hermes_msg  # noqa: E402
import security_rank  # noqa: E402
import security_tools  # noqa: E402

ALARM, REPO, JOB = "demo-api-5xx", "demo-org/demo-api", "t20260115-ab12"
AT = "2026-01-15 14:24"
BRANCH = f"hermes/{JOB}"
TASK = "Set the cache timeout back to 2 s and add a test for it."
RUNBOOK = """Type: Runbook
Alarm: demo-api-5xx
Meaning: the API answered requests with server errors.
Check 1: read the API's recent error lines.
Cause: not one fixed cause; find it from the logs."""
FINDING = {"repo": "demo-api", "id": "5e6f7a8b", "kind": "dependency", "severity": "critical", "package": "example-parser",
           "version": "1.4.0", "file": "requirements.txt", "advisories": 1, "kev": True, "kev_cves": ["CVE-DEMO-0001"],
           "cves": ["CVE-DEMO-0001"], "target": "1.4.2", "exposure": "internet"}


class Chat:
    """Stands in for Telegram: keeps the text the gate sends."""

    def send(self, text, buttons=None, fold=None):
        self.text = text
        return 1


def gate_texts():
    chat = Chat()
    fake = types.SimpleNamespace(tg=chat, jobs={}, now=lambda: 0, save=lambda: None, new_id=lambda: JOB)
    fake.add_job = types.MethodType(gate.Gate.add_job, fake)
    gate.Gate.new_job(fake, REPO, TASK)
    job = fake.jobs[JOB]
    tests, _ = gate.Gate.tests_report(fake, {**job, "test_cmd": "./test.sh"}, {"tests": {"exit": 0, "seconds": 3, "tail": ""}})
    tests = tests.replace("(exit 0, 3 s)", "(exit 0, N s)")
    if "N s" not in tests:
        raise SystemExit("the gate's test line changed: hide its seconds again")
    report = gate.report_head({**job, "tests_ok": True}, (
        f"opened https://github.example/{REPO}/pull/143\n2 commits on {BRANCH}.\n\n{tests}"))
    return chat.text, f"{job['card']}\n\nApproved, running.", report


def facts():
    with tempfile.TemporaryDirectory() as vault:
        os.mkdir(os.path.join(vault, "reviewed"))
        Path(vault, "reviewed", explain.runbook_name(ALARM)).write_text(RUNBOOK)
        alarm = explain.facts_for(ALARM, AT, [{"alarm": ALARM, "at": AT, "to": "ALARM"}],
                                  {f"{ALARM} {AT}": ["demo-api#142 (26 min before)"]}, vault, explain.when("2026-01-15 14:31"))
    if security_rank.tier(FINDING) != "immediate":
        raise SystemExit("the sample finding would not send a message: pick another")
    cloud = aws_at("2026-01-15 14:43")
    run = "\n\n".join((
        investigation()[2], cloud.alarm_history(ALARM), cloud.recent_logs("api"),
        github_at("2026-01-15 14:43").pr_files("demo-api", 142)))
    spent = aws_at("2026-01-15 09:05")
    return {"explain": alarm, "security": security_rank.facts([FINDING], [], []),
            "attention": security_tools.findings({"items": [FINDING]}, 4.2), "investigate": run,
            "morning": morning_facts(), "spend": f"{spent.budget()}\n\n{spent.asg_activity('demo-dev-app')}"}


def utc(text):
    return dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc)


class Cloud:
    """Stands in for the AWS client: fixed answers with made-up data."""

    def describe_alarms(self, StateValue="", **_):
        found = [{"AlarmName": f"demo-alarm-{n}", "StateValue": "OK", "StateUpdatedTimestamp": utc("2026-01-14 10:00")}
                 for n in range(1, 7)]
        return {"MetricAlarms": [a for a in found if StateValue in ("", a["StateValue"])]}

    def describe_alarm_history(self, **_):
        return {"AlarmHistoryItems": [
            {"Timestamp": utc(at), "HistorySummary": f"Alarm updated from {old} to {new}"}
            for at, old, new in (("2026-01-15 14:41", "ALARM", "OK"), ("2026-01-15 14:24", "OK", "ALARM"))]}

    def filter_log_events(self, **_):
        return {"events": [{"timestamp": int(utc(at).timestamp() * 1000), "message": "ERROR cache timeout"}
                           for at in ("2026-01-15 14:22:07", "2026-01-15 14:31:40", "2026-01-15 14:39:12")]}

    def describe_budget(self, **_):
        return {"Budget": {"BudgetName": "demo-monthly", "TimeUnit": "MONTHLY", "BudgetLimit": {"Amount": "50"},
                           "CalculatedSpend": {"ActualSpend": {"Amount": "62"}, "ForecastedSpend": {"Amount": "71"}}}}

    def describe_scaling_activities(self, **_):
        return {"Activities": [
            {"StartTime": utc(at), "StatusCode": "Successful", "Description": "Launching a new EC2 instance",
             "Cause": "an instance was launched to replace an unhealthy instance"}
            for at in ("2026-01-15 06:30", "2026-01-15 01:47", "2026-01-14 18:12")]}


def aws_at(at):
    return aws_tools.Tools(aws_tools.Aws(lambda service: Cloud(), os.devnull), "demo-account", "demo-dev",
                           ("demo-monthly",), now=lambda: utc(at))


def github_at(at):
    """The real GitHub tools over made-up API answers."""
    def pr(number, title, **more):
        return {"number": number, "title": title, "user": {"login": "demo-dev"}, "base": {"ref": "main"}, **more}

    merged = pr(142, "Tune the cache timeout", merged_at="2026-01-15T13:58:00+00:00", updated_at="2026-01-15T13:58:00+00:00",
                changed_files=3)
    waiting = [pr(n, title, created_at="2026-01-13T10:00:00+00:00") for n, title in
               ((144, "Add a health check"), (145, "Update the README"))]

    def send(url, headers, timeout, data):
        path = url.removeprefix(github_tools.BASE).split("?")[0]
        if path == "/graphql":
            state = "FAILURE" if json.loads(data)["variables"]["number"] == 144 else "SUCCESS"
            rollup = {"state": state, "contexts": {"totalCount": 2}}
            body = {"data": {"repository": {"pullRequest": {"commits": {"nodes": [
                {"commit": {"statusCheckRollup": rollup}}]}}}}}
        elif path.endswith("/files"):
            body = [{"status": "modified", "filename": f} for f in ("src/cache.py", "config/cache.yml", "tests/test_cache.py")]
        elif path.endswith("/reviews"):
            body = []
        elif path.endswith("/pulls"):
            body = [merged] if "state=closed" in url else waiting
        else:
            body = {p["number"]: p for p in [merged, *waiting]}[int(path.rsplit("/", 1)[1])]
        return 200, {}, json.dumps(body).encode()

    gh = github_tools.Github("demo", os.devnull, transport=send)
    return github_tools.Tools(gh, ["*"], [REPO], now=lambda: utc(at))


def lead_text():
    tools = github_at("2026-01-15 14:25")
    return link.link(lambda name, args: getattr(tools, name)(**args), ALARM, AT, tools.merged_prs(2))


def investigation():
    """The request the script drafts, the note gate's card, the same card after Approve, and what the run then gets."""
    notes, sent, shown = [], [], []
    offer.tick({"baseline": True}, [{"alarm": ALARM, "at": AT, "to": "ALARM"}], utc("2026-01-15 14:30"),
               lambda name, text: notes.append(text))
    notes_gate.secrets = types.SimpleNamespace(token_hex=lambda n: "9f3c1a2b")  # a fixed note id, so --check can compare
    with tempfile.TemporaryDirectory() as root:
        reviewed = Path(root, "vault", "reviewed")
        reviewed.mkdir(parents=True)
        (reviewed / investigate.runbook_name(ALARM)).write_text(RUNBOOK)
        note_gate = notes_gate.Gate(root, Path(root, "state"), lambda text, buttons: sent.append((text, buttons)),
                                scan=lambda text: False, now=lambda: utc("2026-01-15 14:34"))
        note_gate.held.parent.mkdir()
        note_gate.admit(notes_gate.REQUEST_BOT, notes[0])
        note_gate.notify_held()
        text, buttons = sent[0]
        card = text.rstrip()  # Telegram drops the final newline
        press = {"data": buttons[0][1], "message": {"chat": {"id": 1}, "message_id": 1, "text": card}}
        phone = types.SimpleNamespace(show_view=shown.append, answer=lambda press, reply: None)
        notes_gate.handle_press(phone, note_gate, press)
        run = investigate.main({"HERMES_HOME": root, "REQUESTS": str(note_gate.requests), "VAULT": str(reviewed.parent)},
                               utc("2026-01-15 14:43"), dry_run=True)
    if [label for label, _ in buttons] != ["Approve", "Reject"] or not run:
        raise SystemExit("the note gate's card or the approved run changed: look at the investigate story again")
    # The picture shows no bot's own name: the profile name in the card reads as its role.
    card, after = (text.replace("chief", "the on-call bot") for text in (card, shown[0][1]["text"]))
    return card, after, run


def morning_facts():
    cloud, github = aws_at("2026-01-15 08:50"), github_at("2026-01-15 09:00")
    with tempfile.TemporaryDirectory() as home:
        reports, output = Path(home, "reports"), Path(home, "cron", "output", "demo")
        output.mkdir(parents=True)
        snap = infra_state.collect(lambda name, args=None: getattr(cloud, name)(**(args or {})), utc("2026-01-15 08:50"))
        infra_state.save(snap, str(reports), utc("2026-01-15 08:50"))
        (reports / "deploys.json").write_text(json.dumps({"checked": "2026-01-15T08:45:00+00:00"}))
        last = output / "digest.md"  # an earlier digest, worded by a model: typed by hand
        last.write_text("# Cron Job: infra-digest\n**Run Time:** 2026-01-14 09:00:00\n\n## Response\n\n"
                        "🟠 Dev budget forecast is over · demo-monthly\n")
        ran = utc("2026-01-14 09:00").timestamp()
        os.utime(last, (ran, ran))
        return morning.facts(lambda name: getattr(github, name)(), utc("2026-01-15 09:00"), home)


def messages():
    notice = aws_tools.alarm_text(json.dumps({"Subject": "", "Message": json.dumps({
        "AlarmName": ALARM, "NewStateValue": "ALARM", "NewStateReason": "Threshold crossed: 1 datapoint [7.0] >= 5",
        "StateChangeTime": "2026-01-15T14:24:00Z"})}))
    explained = hermes_msg.compose(
        "act", "The API answered with server errors", ALARM, "Read the API's recent error lines (reviewed/runbook-demo-api-5xx.md)",
        why="unknown. demo-api#142 merged 26 min before. That is a lead, not a cause.", seen="no earlier incident").plain()
    answer = "\n".join((
        "- Error lines say \"cache timeout\" [recent_logs api 01-15 14:22:07Z]",
        "- demo-api#142 changed src/cache.py [pr_files demo-api#142]",
        "- Runbook found, no earlier incident [vault reviewed/runbook-demo-api-5xx.md]", "",
        "Likely, not proven: #142 broke the cache calls. It rests on the first two lines.", "",
        "Next check: read the cache timeout in #142."))
    card, approved, report = gate_texts()
    run_card, run_approved, _ = investigation()
    findings = hermes_msg.compose(
        "ok", "API errors for about 17 minutes, now OK", ALARM, "No change proposed. Read the diff of demo-api#142 yourself",
        why=("not proven. Error lines say \"cache timeout\" [recent_logs api 01-15 14:22:07Z]; "
             "#142 changed src/cache.py [pr_files demo-api#142]"),
        impact="some requests failed for about 17 minutes [alarm_history demo-api-5xx 2026-01-15 14:41Z]",
        seen="no earlier incident; runbook found [vault reviewed/runbook-demo-api-5xx.md]",
        keep=("Next check: compare the new cache timeout with how long cache calls take.",
              "Could not check: the diff of #142. My GitHub tools list file names only.")).plain()
    digest = hermes_msg.compose(
        "warn", "Dev AWS spend is over budget and 2 pull requests await review", "morning summary",
        "Check the spend, then review the 2 pull requests",
        keep=("Pull requests: 2 awaiting review; demo-api#144 has failing CI.",
              "Infra state: 6 alarms, 0 in ALARM. Budget demo-monthly: $62.00 of $50.00 (124%), forecast $71.00 (142%): OVER.",
              "Infra digest (24.0 hours ago): \"Dev budget forecast is over\".",
              "Deploys in the last 24 h: 0 judged, 0 waiting.")).plain()
    spend = "\n".join((
        "I cannot tell why. I have no cost breakdown, only the total and the forecast [budget demo-monthly].", "",
        "Could not check: cost by service or by resource. I have no Cost Explorer tool.",
        "Lead: demo-dev-app replaced its host 3 times since yesterday [asg_activity demo-dev-app 2026-01-15 06:30Z].",
        "Guess, not priced: the replacements may add to the spend.", "",
        "Next: in the AWS console, open Cost Explorer and group this month by service."))
    found = hermes_msg.compose(
        "act", "example-parser 1.4.0 is KNOWN EXPLOITED", "demo-api, requirements.txt", "Send /scan demo-api to the coder bot for a fix card",
        impact="critical, CVE-DEMO-0001, on a repo marked internet. Fix: upgrade to 1.4.2. [id 5e6f7a8b]").plain()
    attention = "\n".join((
        "One item: example-parser 1.4.0 in demo-api (requirements.txt). KNOWN EXPLOITED means CISA lists it as attacked in the wild.",
        "Next: send /scan demo-api, then tap Approve. I cannot change anything.",
        "[security_findings, id 5e6f7a8b]"))
    return {
        "notice": {"by": "code", "text": notice}, "explained": {"by": "model", "text": explained},
        "answer": {"by": "model", "text": answer}, "card": {"by": "code", "text": card},
        "approved": {"by": "code", "text": approved}, "report": {"by": "code", "text": report}, "found": {"by": "model", "text": found},
        "attention": {"by": "model", "text": attention},
        "lead": {"by": "code", "text": lead_text()}, "runCard": {"by": "code", "text": run_card},
        "runApproved": {"by": "code", "text": run_approved}, "findings": {"by": "model", "text": findings},
        "digest": {"by": "model", "text": digest}, "spend": {"by": "model", "text": spend},
        "askSpend": {"by": "you", "text": "Why is spend so high?"},
        "ask": {"by": "you", "text": "investigate"}, "task": {"by": "you", "text": f"demo-api {TASK}"},
        "askAttention": {"by": "you", "text": "what needs attention?"}}


def main():
    page = PAGE.read_text(encoding="utf-8")
    block = (f"const MESSAGES = {json.dumps(messages(), ensure_ascii=False, indent=2)};\n"
             f"const FACTS = {json.dumps(facts(), ensure_ascii=False, indent=2)};")
    new, n = BLOCK.subn(lambda m: m[1] + block + m[2], page)
    if n != 1:
        raise SystemExit("index.html has no MESSAGES block")
    if "--check" in sys.argv[1:]:
        if new != page:
            raise SystemExit("index.html is stale: run make_messages.py")
        return
    PAGE.write_text(new, encoding="utf-8")


if __name__ == "__main__":
    main()
