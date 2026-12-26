import json
import sys
import pytest
from speechlog import Transcript, SpeechlogError

@pytest.fixture
def transcript():
    return Transcript.from_dict({'source_id': 'synthetic-call', 'duration': 100, 'segments': [
        {'id': 'a', 'start': 50, 'end': 65, 'speaker': 1, 'text': '첫 번째 문장'},
        {'id': 'b', 'start': 65, 'end': 70, 'speaker': 2, 'text': '가상 확인 문장', 'overlap': True},
        {'id': 'c', 'start': 89, 'end': 95, 'speaker': 2, 'text': '다음 확인'},
        {'id': 'd', 'start': 95, 'end': 100, 'speaker': None, 'text': '마지막'},
    ]})

def test_query_boundaries_and_context(transcript):
    result = transcript.query(speaker=2, start='00:01:00', end=90, text='확인', limit=1, context_turns=1).to_dict()
    assert result['matched_ids'] == ['b']
    assert [s['id'] for s in result['segments']] == ['a', 'b', 'c']
    assert [s['matched'] for s in result['segments']] == [False, True, False]
    assert result['total'] == 2 and result['truncated'] and result['next_offset'] == 1
    assert transcript.query(speaker=2, start=60, end=90, mode='contained').matched_ids == ('b',)
    assert transcript.query(start=70, end=89).total == 0
    assert transcript.query(speaker=2, limit=1, offset=1).matched_ids == ('c',)
    assert transcript.query(text='^다음', regex=True).matched_ids == ('c',)
    assert transcript.query(text='없는 문장').to_dict()['segments'] == []

def test_roundtrip_and_no_model_import(tmp_path, transcript):
    target = tmp_path/'transcript.json'
    transcript.save(target)
    assert Transcript.load(target).to_dict() == transcript.to_dict()
    assert json.loads(transcript.query().to_json())['total'] == 4
    assert 'speechlog.inference' not in sys.modules

def test_legacy_preserves_ids_and_time():
    imported = Transcript.from_dict({'turns': [{'id': 42, 'start': 5.3, 'end': 6.4, 'speaker': 2, 'text': '가상', 'has_overlap': True}]})
    assert imported.segments[0].id == 42
    assert imported.segments[0].start == 5.3
    assert imported.segments[0].overlap
    words = Transcript.from_dict({'words': [{'start': 1, 'end': 2, 'word': '단어', 'overlap_speakers': [1,2]}]})
    assert words.segments[0].text == '단어' and words.segments[0].speaker is None

@pytest.mark.parametrize('change', [{'end': 101}, {'start': -1}, {'end': float('nan')}, {'text': 1}])
def test_invalid_records_are_rejected(transcript, change):
    data = transcript.to_dict()
    data['segments'][0].update(change)
    with pytest.raises(SpeechlogError):
        Transcript.from_dict(data)

@pytest.mark.parametrize('kwargs', [{'start': -1}, {'start': 90, 'end': 60}, {'start': '00:90:00'}, {'limit': 0}, {'offset': -1}, {'regex': True, 'text': '['}, {'mode': 'bad'}])
def test_invalid_query(transcript, kwargs):
    with pytest.raises(SpeechlogError):
        transcript.query(**kwargs)

def test_duplicate_id_guard(transcript):
    data = transcript.to_dict()
    data['segments'][1]['id'] = 'a'
    with pytest.raises(SpeechlogError):
        Transcript.from_dict(data)

@pytest.mark.parametrize('value', ['01:-1:00', '01:00:-1', '-1:59:59', '01:00:nan', '01:00:inf', '01:1.5:00'])
def test_invalid_time_components(transcript, value):
    with pytest.raises(SpeechlogError) as caught:
        transcript.query(start=value)
    assert caught.value.code == 'invalid_input'

@pytest.mark.parametrize('data', [
    {'segments': [None]}, {'segments': [1]}, {'turns': ['invalid']}, {'words': [[]]},
    {'segments': [], 'speakers': None}, {'segments': [], 'speakers': [None]},
    {'segments': [], 'speakers': [{'id': True}]},
    {'segments': [], 'speakers': [{'id': False}]},
    {'segments': [], 'speakers': [{'id': []}]},
    {'segments': [], 'speakers': [{'id': 2, 'label': None}]},
    {'segments': [], 'speakers': [{'id': 2, 'label': 9}]},
    {'segments': [], 'metadata': []}, {'segments': [], 'metadata': None},
    {'segments': [], 'metadata': {2: 'invalid'}},
    {'segments': [], 'metadata': {'unsupported': object()}},
    {'segments': [], 'schema_version': True}, {'segments': [], 'source_id': []},
    {'segments': [], 'duration': True},
    {'segments': [{'start': True, 'end': 2}]},
    {'segments': [{'start': 1, 'end': 2, 'speaker': True}]},
    {'segments': [{'start': 1, 'end': 2, 'overlap': 'false'}]},
    {'segments': [{'start': 1, 'end': 2, 'uncertain': 0}]},
])
def test_typed_input_errors(data):
    with pytest.raises(SpeechlogError) as caught:
        Transcript.from_dict(data)
    assert caught.value.code == 'invalid_input'

@pytest.mark.parametrize('kwargs', [
    {'text': 1}, {'search': []}, {'text': b'bytes', 'regex': True},
    {'text': 'ok', 'regex': 'yes'}, {'text': 'ok', 'regex': 1},
    {'speaker': True}, {'speaker': []},
])
def test_query_type_errors(transcript, kwargs):
    with pytest.raises(SpeechlogError) as caught:
        transcript.query(**kwargs)
    assert caught.value.code == 'invalid_input'

def test_invalid_utf8_is_read_error(tmp_path):
    path = tmp_path/'invalid.json'
    path.write_bytes(b'\xff\xfe')
    with pytest.raises(SpeechlogError) as caught:
        Transcript.load(path)
    assert caught.value.code == 'read_error'

def test_valid_typed_speakers_metadata_roundtrip():
    data = {'source_id': 'fiction', 'segments': [], 'speakers': [{'id': 'a', 'label': '가상 화자'}], 'metadata': {'nested': {'list': [None, True, 1, 'value']}}}
    imported = Transcript.from_dict(data)
    assert imported.speakers[0].label == '가상 화자'
    assert json.loads(imported.to_json())['metadata'] == data['metadata']


def test_query_serialization_uses_linear_id_lookups():
    class MeasuredId(str):
        comparisons = 0
        __hash__ = str.__hash__

        def __eq__(self, other):
            type(self).comparisons += 1
            return super().__eq__(other)

    n = 128
    t = Transcript.from_dict({'segments': [
        {'id': MeasuredId(str(i)), 'start': i, 'end': i + 1} for i in range(n)
    ]})
    result = t.query(offset=1, limit=n - 2, context_turns=2)
    MeasuredId.comparisons = 0
    rows = result.to_dict()['segments']
    assert MeasuredId.comparisons <= 2 * n
    assert [row['id'] for row in rows if row['context']] == ['0', str(n - 1)]
    assert all(row['matched'] != row['context'] for row in rows)


def test_repeated_narrow_query_skips_unrelated_ordered_segments():
    from dataclasses import replace

    class MeasuredSegments(tuple):
        reads = 0

        def __iter__(self):
            for item in super().__iter__():
                self.reads += 1
                yield item

        def __getitem__(self, key):
            self.reads += 1
            return super().__getitem__(key)

    original = Transcript.from_dict({'segments': [
        {'start': i, 'end': i + 2, 'speaker': i % 2} for i in range(1024)
    ]})
    rows = MeasuredSegments(original.segments)
    t = replace(original, segments=rows)
    assert t.query(start=100, end=101).matched_ids == (100, 101)
    rows.reads = 0
    assert t.query(start=900, end=901, speaker='1').matched_ids == (900,)
    assert rows.reads < len(rows) // 8


@pytest.mark.parametrize('spans,overlap,contained', [
    ([(1, 3), (2, 3), (3, 3), (3, 4), (4, 6)], (4,), (3, 4)),
    ([(0, 8), (2, 3), (3, 3), (3, 4), (4, 6)], (1, 4), (3, 4)),
    ([(4, 6), (3, 4), (0, 8), (3, 3), (2, 3)], (2, 3), (2, 4)),
])
def test_time_order_and_equal_boundaries(spans, overlap, contained):
    t = Transcript.from_dict({'segments': [{'start': a, 'end': b} for a, b in spans]})
    assert t.query(start=3, end=4).matched_ids == overlap
    assert t.query(start=3, end=4, mode='contained').matched_ids == contained
    assert t.query(start=3, end=3, mode='contained').matched_ids == (
        next(i for i, span in enumerate(spans, 1) if span == (3, 3)),
    )
    assert t.query(start=20, end=21).matched_ids == ()


def test_context_ranges_pagination_and_scalar_export_independence():
    t = Transcript.from_dict({'segments': [
        {'id': ident, 'start': i, 'end': i + 1, 'text': 'Straße' if i in (0, 1, 3, 7, 8) else '가상'}
        for i, ident in enumerate([1, '1', 3, 'four', 5, 6, 7, 8, 9])
    ]})
    result = t.query(search='STRASSE', context_turns=1, offset=1, limit=3)
    assert (result.total, result.next_offset) == (5, 4)
    assert result.matched_ids == ('1', 'four', 8)
    expected = [1, '1', 3, 'four', 5, 7, 8, 9]
    data = result.to_dict()
    assert [row['id'] for row in data['segments']] == expected
    assert [row['id'] for row in data['segments'] if row['matched']] == list(result.matched_ids)
    assert t.query(text='Straße', offset=5, context_turns=1).segments == ()
    assert t.query(context_turns=10**30, limit=1).segments == t.segments
    assert t.query(offset=10**30).next_offset is None
    data['segments'][0]['text'] = '변경'
    canonical = t.to_dict()
    canonical['segments'][0]['text'] = '변경'
    assert t.segments[0].text == 'Straße'
    assert list(t.to_dict()['segments'][0]) == ['id', 'start', 'end', 'speaker', 'text', 'overlap', 'uncertain']


@pytest.mark.parametrize('data,field,rule', [
    ({'words': [{'start': 0, 'end': 1}, {'start': 1}]}, 'words[1].end', '필수'),
    ({'turns': [None]}, 'turns[0]', '객체'),
    ({'segments': [{'start': True, 'end': 1}]}, 'segments[0].start', '숫자'),
    ({'segments': [{'start': 1, 'end': 10**400}]}, 'segments[0].end', '유한'),
    ({'segments': [{'start': 2, 'end': 1}]}, 'segments[0].end', 'start'),
    ({'segments': [{'start': 0, 'end': 2}], 'duration': 1}, 'segments[0].end', 'duration'),
    ({'words': [{'start': 0, 'end': 1, 'word': []}]}, 'words[0].word', '문자열'),
    ({'turns': [{'start': 0, 'end': 1, 'has_overlap': 1}]}, 'turns[0].has_overlap', 'boolean'),
    ({'segments': [{'start': 0, 'end': 1, 'uncertain': 'yes'}]}, 'segments[0].uncertain', 'boolean'),
    ({'segments': [{'start': 0, 'end': 1, 'speaker': True}]}, 'segments[0].speaker', '정수'),
    ({'segments': [{'start': 0, 'end': 1}, {'id': 1, 'start': 1, 'end': 2}]}, 'segments[1].id', '중복'),
    ({'segments': [], 'speakers': [{}]}, 'speakers[0].id', '필수'),
    ({'segments': [], 'speakers': [{'id': 0, 'label': []}]}, 'speakers[0].label', '문자열'),
    ({'segments': [], 'speakers': [{'id': 1}, {'id': 1}]}, 'speakers[1].id', '중복'),
    ({'segments': [], 'declared_speaker_ids': [1]}, 'declared_speaker_ids[0]', '화자'),
    ({'segments': [], 'speakers': [{'id': 1}], 'declared_speaker_ids': [1, 1]}, 'declared_speaker_ids[1]', '중복'),
    ({'segments': [], 'metadata': {'text': float('nan')}}, 'metadata', 'JSON'),
    ({'segments': [{'start': 0, 'end': 1, 'text': '\ud800'}]}, 'segments[0].text', 'UTF-8'),
    ({'segments': [], 'speakers': [{'id': '\udfff'}]}, 'speakers[0].id', 'UTF-8'),
    ({'segments': [], 'metadata': {'nested': ['\ud800']}}, 'metadata', 'UTF-8'),
])
def test_record_error_identifies_field_and_rule(data, field, rule):
    with pytest.raises(SpeechlogError) as error:
        Transcript.from_dict(data)
    assert error.value.code == 'invalid_input'
    assert field in str(error.value) and rule in str(error.value)


@pytest.mark.parametrize('kwargs,option,hint', [
    ({'start': '1:30'}, '--start', '00:01:30'),
    ({'end': '00:60:00'}, '--end', '60'),
    ({'start': 91, 'end': 90}, '--start', '--end'),
    ({'limit': 0}, '--limit', '1'),
    ({'offset': -1}, '--offset', '0'),
    ({'context_turns': False}, '--context-turns', '0'),
    ({'mode': 'other'}, '--mode', 'contained'),
])
def test_query_error_names_option_and_range(transcript, kwargs, option, hint):
    with pytest.raises(SpeechlogError) as error:
        transcript.query(**kwargs)
    assert error.value.code == 'invalid_input'
    assert option in str(error.value) and hint in str(error.value)


@pytest.mark.parametrize('pattern', ['[', 'a{9999999999999999}', '(' * 2000])
def test_invalid_regex_is_structured_for_all_searches(transcript, pattern):
    for operation in (transcript.query, transcript.stats):
        with pytest.raises(SpeechlogError) as error:
            operation(text=pattern, regex=True)
        assert error.value.code == 'invalid_regex' and '정규식' in str(error.value)
    with pytest.raises(SpeechlogError) as error:
        transcript.words(text=pattern, count_mode='regex')
    assert error.value.code == 'invalid_regex' and '정규식' in str(error.value)


@pytest.mark.parametrize('failure', [ValueError, RecursionError])
def test_load_normalizes_json_decoder_limits(tmp_path, monkeypatch, failure):
    path = tmp_path / 'input.json'
    path.write_text('{"segments": []}')

    def reject_input(raw):
        raise failure('decoder limit')

    monkeypatch.setattr(json, 'loads', reject_input)
    with pytest.raises(SpeechlogError) as caught:
        Transcript.load(path)
    assert caught.value.code == 'read_error'
    assert 'JSON' in str(caught.value)


def test_save_checks_utf8_before_opening_existing_file(tmp_path, transcript):
    path = tmp_path / 'saved.json'
    transcript.save(path)
    original = path.read_bytes()
    transcript.metadata['bad'] = '\ud800'
    with pytest.raises(SpeechlogError, match='UTF-8'):
        transcript.save(path)
    assert path.read_bytes() == original
