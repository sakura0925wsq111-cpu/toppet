import threading

import numpy as np
import pytest

from host_service.qwen_streaming import stream_full_prefix


def test_stream_keeps_reference_and_complete_history_across_old_window_boundaries():
    # A history-dependent decoder makes dropping context detectably incorrect.
    reference=np.arange(282,dtype=np.float32)
    chunks=[np.arange(i,i+8,dtype=np.float32) for i in range(0,176,8)]
    seen=[]
    def decode(parts):
        seen.append(sum(len(p) for p in parts))
        full=np.cumsum(np.concatenate([reference,*parts]))
        return np.repeat(full[len(reference):],2)
    source=((piece,{'index':i}) for i,piece in enumerate(chunks))
    outputs=list(stream_full_prefix(source,decode,24000))
    expected=np.repeat(np.cumsum(np.concatenate([reference,*chunks]))[len(reference):],2)
    np.testing.assert_array_equal(np.concatenate([a for a,_,_ in outputs]),expected)
    assert seen==list(range(8,177,8))
    assert all(sr==24000 for _,sr,_ in outputs)


def test_cancel_before_next_chunk_closes_codec_generator_without_decoding_more():
    cancel=threading.Event()
    generated=[];closed=[]
    def source():
        try:
            for i in range(5):
                generated.append(i)
                yield np.ones(8),{}
        finally:
            closed.append(True)
    stream=stream_full_prefix(source(),lambda parts:np.concatenate(parts),24000,cancel)
    next(stream)
    cancel.set()
    assert list(stream)==[] and generated==[0] and closed


def test_shrinking_prefix_is_rejected_instead_of_corrupting_stream_offsets():
    def decode(parts):
        return np.ones(8 if len(parts)==1 else 4)
    with pytest.raises(RuntimeError,match='shrinking'):
        list(stream_full_prefix(iter([(None,{}),(None,{})]),decode,24000))


def test_invalid_waveform_is_rejected():
    with pytest.raises(RuntimeError,match='Invalid'):
        list(stream_full_prefix(iter([(None,{})]),lambda parts:np.array([np.nan]),24000))
