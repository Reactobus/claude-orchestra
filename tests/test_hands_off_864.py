"""hands_off.py (the orchestrator does not work by hand) and in_use_guard.py (who uses the object now), 0.10.60.

Run: pytest tests/test_hands_off_864.py
"""
import json
import os
import subprocess
import sys

import pytest

IMPL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'hooks', 'impl')
sys.path.insert(0, IMPL)
import action_classes as ac  # noqa: E402
import in_use_guard as iug  # noqa: E402

LINE = ("IN-USE: db01: enabled by a colleague 10:05; sessions 2 psql logins; connections app and one subscriber; "
        "chat colleague wrote it is in use")


def git(cwd, *args):
    subprocess.run(['git', '-C', str(cwd), *args], capture_output=True, check=True)


@pytest.fixture
def proj(tmp_path):
    p = tmp_path / 'proj'
    (p / '.claude').mkdir(parents=True)
    (p / 'src').mkdir()
    (p / 'src' / 'a.py').write_text('x = 1\n', encoding='utf-8')
    git(p, 'init', '-q')
    git(p, 'add', 'src/a.py')
    git(p, '-c', 'user.email=t@example.invalid', '-c', 'user.name=t', 'commit', '-q', '-m', 'init')
    for d in ('output/orchestrator', 'Tasks/1.x', '.claude/errors'):
        (p / d).mkdir(parents=True)
    (p / '.claude' / 'orchestra.json').write_text('{"hooks": {"hands_off": true, "in_use_guard": true}}', encoding='utf-8')
    return p


def set_config(proj, cfg):
    (proj / '.claude' / 'orchestra.json').write_text(json.dumps(cfg), encoding='utf-8')


def orch_transcript(tmp_path, orchestrator=True, tail_text=None):
    path = tmp_path / 'session.jsonl'
    rows = []
    if orchestrator:
        rows.append({'type': 'assistant', 'isSidechain': False, 'message': {'role': 'assistant', 'content': [
            {'type': 'tool_use', 'name': 'Skill', 'input': {'skill': 'orchestrator'}}]}})
    if tail_text:
        rows.append({'type': 'assistant', 'message': {'role': 'assistant', 'content': [
            {'type': 'text', 'text': tail_text}]}})
    path.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
    return path


def run(script, proj, payload, sid='s1'):
    env = {k: v for k, v in os.environ.items() if not k.startswith('ORCHESTRA_')}
    env['CLAUDE_PROJECT_DIR'] = str(proj)
    payload = dict(payload, session_id=sid, cwd=str(proj), hook_event_name='PreToolUse')
    res = subprocess.run([sys.executable, os.path.join(IMPL, script)], input=json.dumps(payload).encode('utf-8'),
                         capture_output=True, env=env, timeout=60)
    out = res.stdout.decode('utf-8', 'replace').strip()
    return json.loads(out)['hookSpecificOutput'] if out else None


def sh(command, tool='Bash', **extra):
    return {'tool_name': tool, 'tool_input': dict({'command': command}, **extra)}


def edit(path, tool='Edit'):
    return {'tool_name': tool, 'tool_input': {'file_path': str(path)}}


# ---------------- action_classes ----------------

@pytest.mark.parametrize('command,kind', [
    ('git commit -m "x"', 'git_write'),
    ('git -C /r push origin main', 'git_write'),
    ('git tag v1', 'git_write'),
    ('git merge --squash feat', 'git_write'),
    ('Start-VM -Name db01', 'vm_up'),
    ('Get-VM db01 | Stop-VM -Confirm:$false', 'vm_down'),
    ('Get-VM | ForEach-Object { Restart-VM $_ }', 'vm_down'),
    ('govc vm.power -off db01', 'vm_down'),
    ('virsh shutdown db01', 'vm_down'),
    ('VBoxManage controlvm db01 poweroff', 'vm_down'),
    ('ssh root@host "sudo reboot"', 'vm_down'),
    ('ssh host shutdown -h now', 'vm_down'),
    ('shutdown /s /t 0', 'vm_down'),
    ('systemctl stop postgresql', 'svc_down'),
    ('sudo systemctl restart nginx', 'svc_down'),
    ('ssh host "systemctl stop postgresql"', 'svc_down'),
    ('service postgresql stop', 'svc_down'),
    ('Stop-Service -Name MSSQLSERVER -Force', 'svc_down'),
    ('powershell -Command "Restart-Service foo"', 'svc_down'),
    ('sc.exe stop MSSQLSERVER', 'svc_down'),
    ('net stop spooler', 'svc_down'),
    ('docker restart db', 'svc_down'),
    ('docker compose down', 'svc_down'),
    ('pg_ctl -D /data stop', 'svc_down'),
    ('systemctl start nginx', 'svc_up'),
    ('Start-Service foo', 'svc_up'),
    ('gh pr merge 12 --squash', 'tracker'),
    ('gh issue create --title x', 'tracker'),
    ('gh api -X DELETE repos/o/r/issues/1/labels/x', 'tracker'),
    ('gh api repos/o/r/issues -f title=x', 'tracker'),
    ('curl -s -X POST https://api.clickup.com/api/v2/list/1/task -d {}', 'tracker'),
    ('curl -s -d x=1 https://forgejo.example/api/v1/repos/o/r/issues', 'tracker'),
    ('Invoke-RestMethod -Method Post -Uri https://x.atlassian.net/rest/api/3/issue -Body $b', 'tracker'),
    ('userdel bob', 'revoke'),
    ('Remove-LocalUser -Name bob', 'revoke'),
    ('ufw deny from 10.0.0.5', 'revoke'),
    ('gh ssh-key delete 123', 'revoke'),
    ('curl -X DELETE https://forgejo.example/api/v1/user/keys/5', 'revoke'),
])
def test_classify_hits(command, kind):
    assert kind in {k for k, _ in ac.classify(command)}, ac.classify(command)


@pytest.mark.parametrize('command', [
    'git status', 'git log --oneline -5', 'git diff', 'git tag', 'git tag -l "v*"', 'git push --dry-run',
    'git merge --abort', 'echo "git commit and git push"', 'grep -r "systemctl stop" docs',
    'systemctl status postgresql', 'systemctl is-active nginx', 'Get-Service foo', 'Get-VM', 'Stop-VM -Name x -WhatIf',
    'docker ps', 'docker logs db', 'curl -f -s https://api.clickup.com/api/v2/task/1',
    'curl -s -X GET https://api.clickup.com/api/v2/task/1', 'curl -s -x http://proxy:3128 https://example.com/',
    'gh pr list', 'gh pr view 3', 'gh api repos/o/r/issues', 'shutdown -c', 'sc query foo', 'net user', 'ls',
    'cat notes.md | head', 'ssh host uptime', 'Write-Host "Stop-VM"', 'echo Stop-VM',
])
def test_classify_passes(command):
    assert ac.classify(command) == [], ac.classify(command)


def test_heredoc_data_is_not_a_command():
    assert ac.classify("cat > notes.md <<'EOF'\nrun systemctl stop db01 then git push\nEOF") == []
    assert ac.classify("cd /r && python - <<'EOF'\nprint('systemctl restart nginx')\nEOF") == []
    assert ac.classify("git commit -F - <<'EOF'\nstop the service: systemctl stop x\nEOF")[0][0] == 'git_write'
    assert ac.classify("Write-Output @'\nStop-VM -Name x\n'@") == []


def test_backticks_in_single_quotes_are_text():
    assert ac.classify("echo '- lesson: do `git commit` after `systemctl stop x`' >> notes.md") == []
    assert ac.classify("printf '%s\\n' 'run $(git push) later' >> notes.md") == []
    # the same text in double quotes is executed by the shell, and a single-quoted ssh argument is a command
    assert 'git_write' in {k for k, _ in ac.classify('echo "done `git commit -m x`"')}
    assert 'svc_down' in {k for k, _ in ac.classify("ssh host 'echo `systemctl stop db01`'")}


def test_remote_commands_behind_variables():
    kinds = lambda c: {k for k, _ in ac.classify(c)}  # noqa: E731
    assert 'svc_down' in kinds("ssh $OPTS root@host 'systemctl stop db01 && echo done'")
    assert 'svc_down' in kinds("$T 'sudo -n systemctl stop db01'")
    assert 'svc_down' in kinds("ssh host 'wsl -d Ubuntu -u root -- systemctl stop db01'")
    assert 'svc_down' in kinds("wsl -d Ubuntu -u root -- systemctl stop db01")
    assert kinds("ssh $OPTS root@host 'systemctl is-active db01'") == set()
    assert kinds("scp -i key 'a file.txt' host:/tmp/") == set()
    # a PowerShell regex with the word `reboot` inside a script block is not a command
    ps = 'powershell -Command \'$l | ? { $_ -match "Total Detected|Repaired|reboot|Reboot|Repair complete" } | select -first 5\''
    assert kinds(ps) == set()


def test_heredoc_fed_to_a_shell_is_a_command():
    assert 'svc_down' in {k for k, _ in ac.classify("ssh host bash -s <<'EOF'\nsystemctl stop db01\nEOF")}
    assert 'svc_down' in {k for k, _ in ac.classify("/tmp/w.sh <<'EOF'\nsystemctl stop db01\nEOF")}


# ---------------- mechanism 1: hands_off.py ----------------

@pytest.mark.parametrize('command', [
    'git commit -m "x"', 'git push origin main', 'Start-VM -Name db01', 'Stop-VM -Name db01',
    'ssh h "sudo systemctl restart nginx"', 'docker restart db', 'Restart-Service foo', 'gh pr merge 3',
    'curl -X POST https://api.clickup.com/api/v2/list/1/task -d {}', 'git tag v1', 'userdel bob',
])
@pytest.mark.parametrize('tool', ['Bash', 'PowerShell'])
def test_orchestrator_shell_denied(proj, tmp_path, command, tool):
    out = run('hands_off.py', proj, dict(sh(command, tool), transcript_path=str(orch_transcript(tmp_path))))
    assert out and out['permissionDecision'] == 'deny'
    assert 'executor' in out['permissionDecisionReason']


@pytest.mark.parametrize('command', [
    'git status', 'git log -3', 'git diff --stat', 'Get-VM', 'systemctl status nginx', 'docker ps', 'gh pr list',
    'ls -la', 'echo "git commit"', 'cat output/orchestrator/board.md',
])
def test_orchestrator_reads_pass(proj, tmp_path, command):
    assert run('hands_off.py', proj, dict(sh(command), transcript_path=str(orch_transcript(tmp_path)))) is None


def test_orchestrator_edit_in_repo_denied(proj, tmp_path):
    tp = str(orch_transcript(tmp_path))
    for tool in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
        out = run('hands_off.py', proj, dict(edit(proj / 'src' / 'a.py', tool), transcript_path=tp))
        assert out and out['permissionDecision'] == 'deny', tool


@pytest.mark.parametrize('rel', ['output/orchestrator/board.md', 'Tasks/README.md', 'Tasks/1.x/CHECKLIST.md',
                                 'output/orchestrator/briefs/9.md', '.claude/errors/2026-12-24_x.md'])
def test_orchestrator_journal_edit_passes(proj, tmp_path, rel):
    tp = str(orch_transcript(tmp_path))
    assert run('hands_off.py', proj, dict(edit(proj / rel), transcript_path=tp)) is None


def test_orchestrator_edit_outside_repo_passes(proj, tmp_path):
    tp = str(orch_transcript(tmp_path))
    assert run('hands_off.py', proj, dict(edit(tmp_path / 'loose' / 'note.txt'), transcript_path=tp)) is None


def test_orchestrator_other_repo_output_passes_src_denied(proj, tmp_path):
    other = tmp_path / 'other'
    (other / 'output').mkdir(parents=True)
    (other / 'src').mkdir()
    git(other, 'init', '-q')
    tp = str(orch_transcript(tmp_path))
    assert run('hands_off.py', proj, dict(edit(other / 'output' / 'r.md'), transcript_path=tp)) is None
    assert run('hands_off.py', proj, dict(edit(other / 'src' / 'x.rs'), transcript_path=tp))['permissionDecision'] == 'deny'


def test_orchestrator_shell_write_to_tracked_file_denied(proj, tmp_path):
    tp = str(orch_transcript(tmp_path))
    out = run('hands_off.py', proj, dict(sh('echo y = 2 > src/a.py'), transcript_path=tp))
    assert out and out['permissionDecision'] == 'deny'
    assert run('hands_off.py', proj, dict(sh('echo y = 2 > output/x.txt'), transcript_path=tp)) is None


@pytest.mark.parametrize('tool,denied', [
    ('mcp__clickup__create_task', True), ('mcp__clickup__update_task', True), ('mcp__jira__delete_issue', True),
    ('mcp__github__merge_pull_request', True), ('mcp__clickup__get_task', False),
    ('mcp__jira__search_issues', False), ('mcp__blender__execute_blender_code', False),
    ('mcp__clickup__list_tasks', False),
])
def test_orchestrator_tracker_mcp(proj, tmp_path, tool, denied):
    out = run('hands_off.py', proj, {'tool_name': tool, 'tool_input': {}, 'transcript_path': str(orch_transcript(tmp_path))})
    assert bool(out) is denied


def test_extra_tracker_tool_setting(proj, tmp_path):
    set_config(proj, {'hooks': {'hands_off': True}, 'hands_off': {'tracker_tools': ['mcp__myboard__.*']}})
    out = run('hands_off.py', proj, {'tool_name': 'mcp__myboard__poke', 'tool_input': {},
                                     'transcript_path': str(orch_transcript(tmp_path))})
    assert out and out['permissionDecision'] == 'deny'


def test_subagent_passes(proj, tmp_path):
    payload = dict(sh('git commit -m x'), transcript_path=str(orch_transcript(tmp_path)), agent_id='agent-1')
    assert run('hands_off.py', proj, payload) is None
    payload = dict(edit(proj / 'src' / 'a.py'), transcript_path=str(orch_transcript(tmp_path)), agent_id='agent-1')
    assert run('hands_off.py', proj, payload) is None


def test_ordinary_session_passes(proj, tmp_path):
    tp = str(orch_transcript(tmp_path, orchestrator=False))
    assert run('hands_off.py', proj, dict(sh('git commit -m x'), transcript_path=tp)) is None
    assert run('hands_off.py', proj, dict(edit(proj / 'src' / 'a.py'), transcript_path=tp)) is None


def test_ladder_prompt_marks_orchestrator(proj, tmp_path):
    path = tmp_path / 'ladder.jsonl'
    row = {'type': 'assistant', 'isSidechain': False, 'message': {'role': 'assistant', 'content': [
        {'type': 'tool_use', 'name': 'Agent', 'input': {'prompt': 'LADDER: task=1 class=x step=1\nwork'}}]}}
    path.write_text(json.dumps(row) + '\n', encoding='utf-8')
    out = run('hands_off.py', proj, dict(sh('git push'), transcript_path=str(path)))
    assert out and out['permissionDecision'] == 'deny'


def test_switch_off_by_default(proj, tmp_path):
    set_config(proj, {})
    assert run('hands_off.py', proj, dict(sh('git commit -m x'), transcript_path=str(orch_transcript(tmp_path)))) is None


def test_allow_list(proj, tmp_path):
    set_config(proj, {'hooks': {'hands_off': True},
                      'hands_off': {'allow': ['^git merge --squash', 'restart_server\\.sh', 'CLAUDE\\.md$']}})
    tp = str(orch_transcript(tmp_path))
    assert run('hands_off.py', proj, dict(sh('git merge --squash feat/1'), transcript_path=tp)) is None
    assert run('hands_off.py', proj, dict(sh('bash ops/restart_server.sh'), transcript_path=tp)) is None
    assert run('hands_off.py', proj, dict(edit(proj / 'src' / 'CLAUDE.md'), transcript_path=tp)) is None
    assert run('hands_off.py', proj, dict(sh('git push origin main'), transcript_path=tp))['permissionDecision'] == 'deny'


def test_exempt_paths_setting(proj, tmp_path):
    (proj / 'docs').mkdir()
    set_config(proj, {'hooks': {'hands_off': True}, 'hands_off': {'exempt_paths': ['docs']}})
    tp = str(orch_transcript(tmp_path))
    git(proj, 'add', '-N', '.')
    assert run('hands_off.py', proj, dict(edit(proj / 'docs' / 'x.md'), transcript_path=tp)) is None


def test_broken_input_is_silent(proj):
    env = {k: v for k, v in os.environ.items() if not k.startswith('ORCHESTRA_')}
    env['CLAUDE_PROJECT_DIR'] = str(proj)
    for script in ('hands_off.py', 'in_use_guard.py'):
        res = subprocess.run([sys.executable, os.path.join(IMPL, script)], input=b'not json', capture_output=True, env=env)
        assert res.returncode == 0 and not res.stdout.strip()


# ---------------- mechanism 2: in_use_guard.py ----------------

DOWN = ['systemctl stop postgresql', 'sudo systemctl restart db01', 'ssh root@db01 "sudo reboot"',
        'shutdown -h now', 'Stop-VM -Name db01', 'Restart-Service db01', 'govc vm.power -off db01',
        'userdel db01', 'docker stop db01']


@pytest.mark.parametrize('command', DOWN)
def test_in_use_denied_without_line(proj, command):
    set_config(proj, {'hooks': {'in_use_guard': True}})
    out = run('in_use_guard.py', proj, sh(command))
    assert out and out['permissionDecision'] == 'deny'
    assert 'IN-USE:' in out['permissionDecisionReason']


@pytest.mark.parametrize('command', DOWN)
def test_in_use_passes_with_description_line(proj, command):
    assert run('in_use_guard.py', proj, sh(command, description=LINE)) is None


def test_in_use_passes_with_line_in_assistant_text(proj, tmp_path):
    tp = orch_transcript(tmp_path, orchestrator=False, tail_text='Checked.\n' + LINE)
    assert run('in_use_guard.py', proj, dict(sh('systemctl stop db01'), transcript_path=str(tp))) is None


def test_in_use_text_line_about_another_object_denied(proj, tmp_path):
    other = 'IN-USE: other-host: enabled by me 10:00; sessions none; connections none; chat none'
    tp = orch_transcript(tmp_path, orchestrator=False, tail_text=other)
    out = run('in_use_guard.py', proj, dict(sh('systemctl stop db01'), transcript_path=str(tp)))
    assert out and out['permissionDecision'] == 'deny'


def test_in_use_old_text_before_owner_prompt_does_not_count(proj, tmp_path):
    path = tmp_path / 'old.jsonl'
    rows = [{'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': LINE}]}},
            {'type': 'user', 'message': {'role': 'user', 'content': 'now stop it'}}]
    path.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
    out = run('in_use_guard.py', proj, dict(sh('systemctl stop db01'), transcript_path=str(path)))
    assert out and out['permissionDecision'] == 'deny'


def test_in_use_line_in_command_comment(proj):
    assert run('in_use_guard.py', proj, sh('systemctl stop db01  # ' + LINE)) is None


def test_in_use_russian_fields(proj):
    line = 'IN-USE: db01: включил коллега 10:05; сессии нет; подключения приложение; чат писал коллега'
    assert run('in_use_guard.py', proj, sh('systemctl stop db01', description=line)) is None


@pytest.mark.parametrize('line', [
    'IN-USE: db01: enabled by ?; sessions none; connections none; chat none',
    'IN-USE: db01: enabled by a colleague; sessions none; connections none',
    'IN-USE: db01: enabled by a colleague; sessions ; connections none; chat none',
    'IN-USE: db01: enabled by unknown; sessions none; connections none; chat none',
    'IN-USE: db01: enabled by TBD; sessions none; connections none; chat none',
])
def test_in_use_incomplete_line_denied(proj, line):
    out = run('in_use_guard.py', proj, sh('systemctl stop db01', description=line))
    assert out and out['permissionDecision'] == 'deny'


@pytest.mark.parametrize('command', ['systemctl status db01', 'systemctl start db01', 'Start-VM -Name db01',
                                     'Stop-VM -Name db01 -WhatIf', 'Get-Service db01', 'docker ps', 'ls',
                                     'echo "systemctl stop db01"', 'git commit -m "stop the service"'])
def test_in_use_other_commands_pass(proj, command):
    assert run('in_use_guard.py', proj, sh(command)) is None


def test_in_use_applies_to_agents(proj):
    out = run('in_use_guard.py', proj, dict(sh('systemctl stop db01'), agent_id='agent-1'))
    assert out and out['permissionDecision'] == 'deny'
    assert run('in_use_guard.py', proj, dict(sh('systemctl stop db01', description=LINE), agent_id='agent-1')) is None


def test_in_use_powershell_form(proj):
    out = run('in_use_guard.py', proj, sh('Stop-VM -Name db01 -Confirm:$false', tool='PowerShell'))
    assert out and out['permissionDecision'] == 'deny'
    assert run('in_use_guard.py', proj, sh('Stop-VM -Name db01 -Confirm:$false', tool='PowerShell',
                                           description=LINE)) is None


def test_in_use_own_probe_unit_passes(proj):
    own = 'systemd-run --unit=tba-probe --collect /bin/sleep 30; sleep 3; systemctl stop tba-probe'
    assert run('in_use_guard.py', proj, sh(own)) is None
    remote = 'ssh host "systemd-run --unit=x /bin/true; systemctl stop db01"'
    assert run('in_use_guard.py', proj, sh(remote)) is not None


def test_powershell_script_from_stdin_is_a_command():
    assert 'vm_down' in {k for k, _ in ac.classify("pwsh -NoProfile - <<'EOF'\nStop-VM -Name db01\nEOF")}


def test_in_use_exempt_and_switch(proj):
    set_config(proj, {'hooks': {'in_use_guard': True}, 'in_use': {'exempt': ['scratch-db']}})
    assert run('in_use_guard.py', proj, sh('docker stop scratch-db')) is None
    assert run('in_use_guard.py', proj, sh('systemctl stop db01'))['permissionDecision'] == 'deny'
    set_config(proj, {'hooks': {'in_use_guard': False}})
    assert run('in_use_guard.py', proj, sh('systemctl stop db01')) is None


def test_in_use_off_by_default(proj):
    set_config(proj, {})
    assert run('in_use_guard.py', proj, sh('systemctl stop db01')) is None


def test_parse_lines_requires_all_fields():
    assert iug.parse_lines(LINE)
    assert not iug.parse_lines('IN-USE: db01: enabled by me; sessions none; connections none')
    assert not iug.parse_lines('no line here')
