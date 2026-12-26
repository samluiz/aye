from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

from vox2ai import stt


@pytest.mark.parametrize(("rate", "channels"), [(16000, 1), (48000, 2)])
def test_transcription_passes_16khz_mono_samples(tmp_path, monkeypatch, rate, channels):
    path = tmp_path / "voice.wav"
    sf.write(path, np.full((rate, channels), 0.25, dtype="float32"), rate)
    model = Mock()
    model.transcribe.return_value = ([SimpleNamespace(text=" oi ")], SimpleNamespace(language="pt"))
    monkeypatch.setattr(stt, "_load_model", lambda _name: model)
    assert stt.transcribe_audio(path, "small") == stt.TranscriptionResult("oi", "pt")
    samples = model.transcribe.call_args.args[0]
    assert samples.dtype == np.float32
    assert samples.shape == (16000,)
