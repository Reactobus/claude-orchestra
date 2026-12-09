"""Tests for allow_guard.py: python tests/test_allow_guard.py (or pytest)"""
import json
import os
import subprocess
import sys

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'hooks', 'impl', 'allow_guard.py')

# (tool, command, expect_deny)
CASES = [
    ('Bash', 'bash /c/x/output/orchestrator/lockq.sh allow 573 "need a run" 30', True),
    ('Bash', 'cd /c/x && bash output/orchestrator/lockq.sh allow 573 "why"', True),
    ('PowerShell', 'bash lockq allow 573 "x"', True),
    ('Bash', 'lockq.sh run 573 take 5 "measure" -- pytest', False),
    ('Bash', 'lockq.sh q 10 "x" -- cargo build', False),
    ('Bash', 'lockq.sh status', False),
    ('Bash', 'echo "lockq.sh allow"', True),
    ('Bash', 'grep -n allow lockq.sh', False),
    ('Bash', 'git status', False),
]


def run(tool, command, agent):
    payload = {'hook_event_name': 'PreToolUse', 'tool_name': tool, 'tool_input': {'command': command}}
    if agent:
        payload['agent_id'] = 'a123'
    out = subprocess.run([sys.executable, HOOK], input=json.dumps(payload), capture_output=True, text=True,
                         encoding='utf-8')
    return out.returncode, out.stdout.strip()


def denied(out):
    return bool(out) and json.loads(out)['hookSpecificOutput']['permissionDecision'] == 'deny'


def main():
    failed = 0
    for tool, command, expect in CASES:
        code, out = run(tool, command, agent=True)
        ok = code == 0 and denied(out) == expect
        failed += not ok
        print('OK  ' if ok else 'FAIL', 'subagent', 'deny' if denied(out) else 'pass', '|', command[:70])
    # main session: the same command passes through unchanged (no output)
    for tool, command, _ in CASES:
        code, out = run(tool, command, agent=False)
        ok = code == 0 and out == ''
        failed += not ok
        print('OK  ' if ok else 'FAIL', 'main', 'silent' if out == '' else 'OUTPUT', '|', command[:70])
    # the deny reason must name the orchestrator
    _, out = run('Bash', 'lockq.sh allow 1 "x"', agent=True)
    reason = json.loads(out)['hookSpecificOutput']['permissionDecisionReason']
    ok = 'orchestrator' in reason and 'lockq.sh allow' in reason
    failed += not ok
    print('OK  ' if ok else 'FAIL', 'reason names the orchestrator')
    total = len(CASES) * 2 + 1
    print(f'{total - failed}/{total} passed')
    return 1 if failed else 0


def test_allow_guard_cases():
    assert main() == 0


if __name__ == '__main__':
    sys.exit(main())
