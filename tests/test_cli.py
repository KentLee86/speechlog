import json
import subprocess
import sys
from speechlog import Transcript
from speechlog.export import render

def call(*args):
    return subprocess.run([sys.executable, '-m', 'speechlog', *map(str,args)], capture_output=True, text=True)

def sample(tmp_path):
    t = Transcript.from_dict({'source_id': 'fiction', 'duration': 100, 'segments': [
        {'id': 9, 'start': 61.25, 'end': 65, 'speaker': 2, 'text': '가상 확인'},
        {'id': 12, 'start': 70, 'end': 71, 'speaker': None, 'text': '다음'},
    ]})
    path = tmp_path/'sample.json'; t.save(path)
    return t, path

def test_cli_sdk_parity(tmp_path):
    t, path = sample(tmp_path)
    output = call('query', path, '--speaker', 2, '--start', '00:01:00', '--end', 90, '--search', '확인', '--context-turns', 1, '--limit', 1, '--json')
    assert output.returncode == 0 and output.stderr == ''
    assert json.loads(output.stdout) == t.query(speaker=2, start=60, end=90, text='확인', context_turns=1, limit=1).to_dict()
    assert json.loads(call('query',path,'--text','없음','--json').stdout)['total'] == 0

def test_exports_and_inspect(tmp_path):
    t, path = sample(tmp_path)
    for format in ('txt','srt','json','jsonl'):
        result = call('export', path, '--format', format)
        assert result.returncode == 0 and result.stdout == render(t, format)
    assert '00:01:01,250 --> 00:01:05,000' in render(t,'srt')
    out = tmp_path/'output.srt'
    assert call('export',path,'--format','srt','--out',out).stdout == ''
    assert out.read_text() == render(t,'srt')
    assert json.loads(call('inspect',path).stdout)['segments'] == 2
    assert json.loads(call('speakers',path).stdout)['speakers'][0]['id'] == 2

def test_structured_errors(tmp_path):
    _, path = sample(tmp_path)
    result = call('query',path,'--start','-1','--json')
    assert result.returncode == 3 and result.stdout == ''
    assert json.loads(result.stderr)['error']['code'] == 'invalid_input'
    assert call('query').returncode == 2
    assert call('query',tmp_path/'absent').returncode == 3
    assert call('query',path,'--regex','--text','[').returncode == 3


def test_only_query_tool_commands_are_exposed():
    help_output = call('--help')
    assert help_output.returncode == 0
    assert '{query,inspect,speakers,export,stats,words}' in help_output.stdout
    for command in ('transcribe', 'models', 'doctor'):
        assert command not in help_output.stdout
        result = call(command)
        assert result.returncode == 2 and result.stdout == ''
        assert json.loads(result.stderr)['error']['code'] == 'usage_error'
    import speechlog
    assert not hasattr(speechlog, 'transcribe')

def test_malformed_input_errors_do_not_leak_tracebacks(tmp_path):
    path = tmp_path/'malformed.json'
    invalid_records = [
        {'segments': [None]}, {'segments': [1]},
        {'segments': [], 'speakers': [{'id': True}]},
        {'segments': [], 'speakers': [{'id': 1, 'label': []}]},
        {'segments': [], 'metadata': []},
    ]
    for data in invalid_records:
        path.write_text(json.dumps(data))
        result = call('query', path, '--json')
        assert result.returncode == 3 and result.stdout == ''
        assert json.loads(result.stderr)['error']['code'] == 'invalid_input'
        assert 'Traceback' not in result.stderr
    path.write_bytes(b'\xff\xfe')
    result = call('inspect', path)
    assert result.returncode == 3 and result.stdout == ''
    assert json.loads(result.stderr)['error']['code'] == 'read_error'
    assert 'Traceback' not in result.stderr


def test_stats_words_cli_sdk_parity(tmp_path):
    t, path = sample(tmp_path)
    stats = call('stats', path, '--speaker', '2', '--start', '00:01:00', '--end', '90', '--json')
    assert stats.returncode == 0 and stats.stderr == ''
    assert json.loads(stats.stdout) == t.stats(speaker=2, start=60, end=90).to_dict()
    for options, flags in [
        ({'top':1}, ['--top','1']),
        ({'text':'확인'}, ['--text','확인']),
        ({'text':'가상 확인','count_mode':'literal'}, ['--text','가상 확인','--count-mode','literal']),
        ({'text':'.','count_mode':'regex','case_sensitive':True}, ['--text','.','--regex','--case-sensitive']),
        ({'search':'확인'}, ['--filter-text','확인']),
    ]:
        result=call('words',path,*flags,'--json')
        assert result.returncode==0 and not result.stderr
        assert json.loads(result.stdout)==t.words(**options).to_dict()
    result=call('words',path,'--top','0')
    assert result.returncode==3 and json.loads(result.stderr)['error']['code']=='invalid_input'
    assert call('stats',path,'--start','01:-1:00').returncode==3


def test_speaker_counts_preserve_types_unknown_and_unused(tmp_path):
    t = Transcript.from_dict({'speakers': [{'id': '1'}, {'id': 1}, {'id': 0}], 'segments': [
        {'start': i, 'end': i + 1, 'speaker': speaker}
        for i, speaker in enumerate([1, None, '1', 1, 'extra'])
    ]})
    path = tmp_path / 'mixed.json'
    t.save(path)
    speakers = json.loads(call('speakers', path).stdout)['speakers']
    assert [(s['id'], s['segments']) for s in speakers] == [('1', 1), (1, 2), (0, 0), ('extra', 1)]
    assert t.query(speaker='1').matched_ids == (1, 3, 4)
    stats = t.stats().to_dict()
    assert [(s['id'], s['turns']) for s in stats['speakers']] == [(1, 2), ('1', 1), ('extra', 1)]
    assert stats['unknown_speaker']['turns'] == 1
    plain = call('query', path, '--speaker', '1', '--limit', 1, '--context-turns', 2)
    assert plain.returncode == 0
    assert plain.stdout == '0.000-1.000 [1] * \n1.000-2.000 [None] ~ \n2.000-3.000 [1] ~ \n'
    assert plain.stderr == '일치 3개; 다음 offset=1\n'


def test_jsonl_reuses_encoder_and_preserves_line_format(monkeypatch):
    from dataclasses import asdict

    t = Transcript.from_dict({'words': [
        {'start': i, 'end': i + 0.25, 'word': '가상 "단어"\n🎵'} for i in range(10)
    ]})
    expected = ''.join(json.dumps(asdict(s), ensure_ascii=False) + '\n' for s in t.segments)
    encoder = json.JSONEncoder
    calls = []

    def measured_encoder(*args, **kwargs):
        calls.append(1)
        return encoder(*args, **kwargs)

    monkeypatch.setattr(json, 'JSONEncoder', measured_encoder)
    assert render(t, 'jsonl') == expected
    assert len(calls) <= 1
    assert render(Transcript.from_dict({'segments': []}), 'jsonl') == ''


def test_cli_reports_input_problem_without_replacing_output(tmp_path):
    path = tmp_path / 'bad.json'
    out = tmp_path / 'existing.txt'
    out.write_text('기존 파일', encoding='utf-8')
    for data, code, hint in [
        (b'{"segments":[\n]} trailing', 'read_error', '2행'),
        (b'\xff', 'read_error', 'UTF-8'),
        ({'words': [{'start': 0, 'end': 1}, {'start': 2, 'text': '노출 금지'}]}, 'invalid_input', 'words[1].end'),
        ({'segments': [{'start': 0, 'end': 1, 'text': '\ud800'}]}, 'invalid_input', 'segments[0].text'),
        ({'segments': [{'start': 0, 'end': 1e308}]}, 'invalid_input', '시간'),
    ]:
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        r = call('export', path, '--format', 'txt', '--out', out)
        assert r.returncode == 3 and not r.stdout
        error = json.loads(r.stderr)['error']
        assert error['code'] == code and hint in error['message']
        assert '노출 금지' not in r.stderr and 'Traceback' not in r.stderr
        assert out.read_text(encoding='utf-8') == '기존 파일'


def test_cli_bad_options_and_regex_keep_exit_codes(tmp_path):
    _, path = sample(tmp_path)
    for command, options, rc, code, hint in [
        ('query', ['--limit', 'abc'], 2, 'usage_error', '정수'),
        ('query', ['--end', '00:79:00'], 3, 'invalid_input', '--end'),
        ('stats', ['--start', 'x'], 3, 'invalid_input', '--start'),
        ('query', ['--text', 'x{9999999999999999}', '--regex'], 3, 'invalid_regex', '정규식'),
        ('words', ['--text', 'x{9999999999999999}', '--regex'], 3, 'invalid_regex', '정규식'),
        ('export', ['--format', 'srt', '--out', tmp_path / 'absent' / 'out'], 4, 'io_error', 'out'),
    ]:
        r = call(command, path, *options)
        assert r.returncode == rc and not r.stdout
        error = json.loads(r.stderr)['error']
        assert error['code'] == code and hint in error['message']
        assert 'Traceback' not in r.stderr


def test_cli_accepts_escaped_emoji_and_rejects_unpaired_surrogate(tmp_path):
    path = tmp_path / 'escaped.json'
    out = tmp_path / 'out.jsonl'
    for value in ['🎵', '\ud800']:
        path.write_text(json.dumps({'turns': [{'start': 0, 'end': 1, 'text': value}]}))
        r = call('export', path, '--format', 'jsonl', '--out', out)
        if value == '🎵':
            assert r.returncode == 0 and not r.stdout and not r.stderr
        else:
            assert r.returncode == 3 and 'turns[0].text' in r.stderr
        assert json.loads(out.read_text(encoding='utf-8'))['text'] == '🎵'


def test_window_help_explains_time_and_pagination():
    for command in ('query', 'stats', 'words'):
        result = call(command, '--help')
        assert result.returncode == 0 and 'HH:MM:SS' in result.stdout
        if command == 'query':
            assert '직접 일치' in result.stdout
    assert '덮어씀' in call('export', '--help').stdout
