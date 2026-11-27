"""Timing must preserve the real operation's values, exceptions and nesting."""

import pytest

from canonical_registry.stage_d.reliability_1000.timing import StageTimings


def test_timing_preserves_return_identity_and_does_not_record_outside_scope():
    clock = StageTimings()
    value = object()
    assert clock._call('operation', lambda: value) is value
    assert clock.current is None and clock.frames == []
    with clock.record() as measured:
        assert clock._call('operation', lambda: value) is value
    assert measured['operation']['calls'] == 1
    assert clock.current is None and clock.frames == []


def test_timing_propagates_original_exception_and_restores_scope():
    clock = StageTimings()
    error = ValueError('original failure')

    def fail():
        raise error

    with pytest.raises(ValueError) as caught:
        with clock.record() as measured:
            clock._call('operation', fail)
    assert caught.value is error
    assert measured['operation']['calls'] == 1
    assert clock.current is None and clock.frames == []


def test_nested_timing_does_not_add_child_time_to_exclusive_parent():
    clock = StageTimings()
    with clock.record() as measured:
        assert clock._call('parent', lambda: clock._call('child', lambda: 42)) == 42
    parent, child = measured['parent'], measured['child']
    assert parent['inclusive'] >= child['inclusive'] >= 0
    assert parent['exclusive'] == pytest.approx(parent['inclusive'] - child['inclusive'])
    assert clock.frames == []


def test_review_packet_preserves_an_unresolved_null_specificity(tmp_path, monkeypatch):
    from canonical_registry.stage_d.reliability_1000 import run
    monkeypatch.setattr(run, 'DATA', tmp_path)
    monkeypatch.setattr(run, 'read', lambda p: {} if p.name=='decisions.json' else {'analysis': None})
    folder = tmp_path/'review'
    folder.mkdir()
    row = {'designation':'Unresolved source', 'status':'UNRESOLVED',
           'qualification':{'specificity':None}}
    packets = run.review_packets(folder, {'test':row},
        {'selection':[{'key':'test','stratum':'unknown'}]})
    assert packets['test']['status']=='UNRESOLVED'
    assert packets['test']['decision']['qualification']['specificity'] is None
    assert packets['test']['risk']==[]
