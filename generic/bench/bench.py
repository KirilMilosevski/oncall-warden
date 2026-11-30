#!/usr/bin/env python3
"""Replays alarms that already fired through chief's triage and tabulates the answers against what really happened.

  bench.py run <ssh-host> <cases.json> <results.json> [--only c01,c02] [--label name] [--mode approved]
  bench.py report <cases.json> <results.json> [<results.json> ...]

run sends each case's relayed notice and the word "investigate" to the bot as a one-shot `hermes chat` on the host,
exactly as a reply in Telegram would, with the bot's own prompt and only its read-only MCP tools (`-t todo` turns the
shell, file and memory toolsets off). Nothing is posted to Telegram, and nothing in AWS is created or changed: the tools only read. The answer, the wall-clock seconds, the tools the bot
called and whether it cited a runbook are saved. report prints a markdown table; the real cause of each case and its
grade per run ("right", "partly" or "wrong", with the bot's cause in a few words) are written into cases.json by a
person after reading the answer and checking it against evidence that is not the bot's own tool output. A case with no
verified real cause is not graded. Standard library only.

--mode approved replays the investigation the owner starts with a tap (docs/design/auto-investigate.md): the query is the
facts block alarm-investigate.py prints, then the cron job's prompt from chief-setup.sh, in place of the notice and the
word "investigate". It measures time, tool calls and whether each claim cites a tool line. It does not measure accuracy.
"""
import datetime as dt
import importlib.util
import json
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

# -t todo leaves chief only the read-only AWS, vault and GitHub tools (they come from MCP servers, not toolsets); the
# default toolsets also give it a shell, files and memory, which a replay must not use.
REMOTE = 'sudo -u bots -H bash -lc "hermes chat --oneshot --query-file - -t todo --max-turns 25 --run-budget 400"'
ANSWER_START = "☤ Hermes"
FOOTER = "Resume this session with:"
SOURCE_TAG = re.compile(r"\[(?:recent_logs|metric|alarm_history|ecs_services|asg_activity|list_alarms|list_metrics|vault|dashboard|budget)[^\]]*\]")
RUNBOOK = re.compile(r"reviewed/runbook-[a-z0-9_-]+\.md")
GRADES = ("right", "partly", "wrong")


def prompt(case):
    return f"{case['notice']}\n\ninvestigate\n"


def approved_prompt(case):
    """What the cron turn would be given after an Approve: the facts block, then the job's prompt. The alarm's own time
    stands in for "now", and the runbook is taken as present, as it is on the server the replay runs against."""
    here = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location("alarm_investigate", here.parent / "scripts" / "alarm-investigate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    at = case["fired_at"].removesuffix("Z")
    now = module.when(at) + dt.timedelta(minutes=2)
    block = module.facts(case["alarm"], at, at, now, "", runbook=True)
    setup = (here.parent / "bootstrap" / "chief-setup.sh").read_text(encoding="utf-8")
    job = re.search(r"investigate_prompt='(.*?)'\n\nhermes_as", setup, re.S).group(1).replace("'\"'\"'", "'")
    return f"{block}\n\n{job}\n"


def split_output(text):
    """The bot's final answer and the list of tool lines the transcript shows before it."""
    head, _, rest = text.partition(ANSWER_START)
    answer = rest.split(FOOTER)[0].strip("─\n ") if rest else ""
    tools = [line.split("  ")[0].strip() for line in head.splitlines() if line.startswith(("🔌", "🔎"))]
    return answer, tools


def summarize(case, text, seconds, label):
    answer, tools = split_output(text)
    return {"id": case["id"], "label": label, "seconds": round(seconds, 1), "answer": answer, "tools": tools,
            "runbook_cited": bool(RUNBOOK.search(answer)), "source_tags": len(SOURCE_TAG.findall(answer)),
            "ran_to_the_end": bool(answer)}


def run(host, cases_path, out_path, only=None, label="run", mode="notice"):
    ask = {"notice": prompt, "approved": approved_prompt}[mode]
    cases = json.loads(Path(cases_path).read_text())["cases"]
    # A rerun of some cases (--only) keeps the saved answers of the others.
    saved = json.loads(Path(out_path).read_text()) if only and Path(out_path).exists() else []
    results = [r for r in saved if r["id"] not in only] if only else []
    for case in cases:
        if only and case["id"] not in only:
            continue
        start = time.monotonic()
        done = subprocess.run(["ssh", host, REMOTE], input=ask(case), capture_output=True, text=True, timeout=600,
                              check=False)
        results.append(summarize(case, done.stdout, time.monotonic() - start, label))
        print(f"{case['id']} {results[-1]['seconds']}s tools={len(results[-1]['tools'])} answered={results[-1]['ran_to_the_end']}",
              flush=True)
        Path(out_path).write_text(json.dumps(results, indent=1))  # saved after every case, so a stop keeps what ran
    return results


def short(name, prefix):
    return name.removeprefix(prefix)


def graded(case, label):
    """The hand-written grade of one run: {"grade": "right"|"partly"|"wrong", "bot_cause": ...}, or {} if none."""
    entry = case.get("grades", {}).get(label, {})
    return entry if entry.get("grade") in GRADES[:3] and case.get("real_cause") else {}


def score(cases, label):
    marks = [graded(c, label).get("grade") for c in cases]
    return marks.count("right"), marks.count("partly"), marks.count("wrong"), marks.count(None)


def report(cases_path, result_paths):
    data = json.loads(Path(cases_path).read_text())
    cases, prefix = data["cases"], data.get("name_prefix", "")
    by_label = {}
    for path in result_paths:
        for r in json.loads(Path(path).read_text()):
            by_label.setdefault(r["label"], {})[r["id"]] = r
    out = []
    for label in by_label:
        right, partly, wrong, none = score(cases, label)
        out.append(f"{label}: {right} right, {partly} partly right and {wrong} wrong of {right + partly + wrong} graded; "
                   f"{none} of {len(cases)} cases are not graded (no verified real cause).")
    head = ["Case", "Alarm", "Fired (UTC)", "Real cause"]
    for label in by_label:
        head += [f"{label}: the bot's cause", f"{label}: grade", f"{label}: seconds", f"{label}: runbook"]
    out += ["", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for c in cases:
        row = [c["id"], short(c["alarm"], prefix), c["fired_at"], (c.get("real_cause") or "not verified").replace("|", "/")]
        for label, results in by_label.items():
            r, g = results.get(c["id"]), graded(c, label)
            row += [g.get("bot_cause", "not graded").replace("|", "/"), g.get("grade", "-"),
                    str(r["seconds"]) if r else "", ("yes" if r["runbook_cited"] else "no") if r else ""]
        out.append("| " + " | ".join(row) + " |")
    for label, results in by_label.items():
        seconds = sorted(r["seconds"] for r in results.values())
        if seconds:
            out.append(f"\n{label}: {len(seconds)} cases, median {statistics.median(seconds)} s, slowest {seconds[-1]} s.")
    return "\n".join(out)


def main(argv):
    if len(argv) >= 5 and argv[1] == "run":
        opts = dict(zip(argv[5::2], argv[6::2]))
        only = set(opts["--only"].split(",")) if "--only" in opts else None
        run(argv[2], argv[3], argv[4], only, opts.get("--label", "run"), opts.get("--mode", "notice"))
    elif len(argv) >= 4 and argv[1] == "report":
        print(report(argv[2], argv[3:]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
